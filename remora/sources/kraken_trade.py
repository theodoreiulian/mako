"""Kraken Futures order client, used only by the trading bot (remora/bot/broker.py).

Strictly order-execution only (send/edit/cancel orders + contract leverage preferences).
NEVER implements withdrawal, deposit, or transfer endpoints.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from typing import Any
from urllib.parse import urlencode

from ..net import FetchError, Fetcher
from . import kraken_account as ka

log = logging.getLogger("remora.kraken_trade")


class KrakenTradeError(Exception):
    """Raised when an order fails validation, signing, Kraken rejection, or lacks permissions."""

    def __init__(self, message: str, *, permission_error: bool = False):
        super().__init__(message)
        self.permission_error = permission_error


def _is_permission_err(msg: str) -> bool:
    low = (msg or "").lower()
    return any(
        tok in low
        for tok in (
            "permission denied",
            "authenticationerror",
            "notauthorized",
            "insufficient privilege",
            "readonly",
            "api:invalid key",
            "egeneral:permission",
        )
    )


def round_tick(price: float, tick: float) -> float:
    if not tick or tick <= 0:
        return round(float(price), 8)
    return round(round(float(price) / tick) * tick, 10)


def round_qty(qty: float, min_qty: float) -> float:
    q = float(qty)
    if min_qty and min_qty > 0:
        steps = math.floor(q / min_qty + 1e-12)
        q = round(steps * min_qty, 10)
        if q < min_qty * 0.999:
            raise KrakenTradeError(f"Order size {qty:.8f} is below minimum {min_qty}")
    if q <= 0:
        raise KrakenTradeError("Order size must be positive")
    return q


def fmt_num(val: float) -> str:
    s = f"{float(val):.10f}".rstrip("0").rstrip(".")
    return s or "0"


def encode_futures_params(params: dict[str, Any] | None) -> dict[str, str]:
    """Encode Kraken Futures form parameters (explicit lowercase booleans, deterministic key order)."""
    out: dict[str, str] = {}
    for k in sorted((params or {}).keys()):
        v = params[k]
        if v is None:
            continue
        if isinstance(v, bool):
            out[k] = "true" if v else "false"
        elif isinstance(v, float):
            out[k] = fmt_num(v)
        else:
            out[k] = str(v)
    return out


# ---------- Kraken Futures Write Client ----------

class KrakenFuturesTradeClient:
    """Order placement, edit, cancel & leverage preferences for Kraken Futures."""

    def __init__(self, fetcher: Fetcher, api_key: str, api_secret: str):
        self.f = fetcher
        self.api_key = (api_key or "").strip()
        self.api_secret = (api_secret or "").strip()

    async def _request_private(
        self,
        method: str,
        endpoint_path: str,
        params: dict[str, Any] | None = None,
        retry_network: bool = True,
    ) -> dict[str, Any]:
        """retry_network=False for order placement: after a timeout the order may already be live,
        and sending it again would double the position."""
        if not self.api_key or not self.api_secret:
            raise KrakenTradeError("Kraken Futures API key and secret are required")

        clean = encode_futures_params(params)
        body_str = urlencode(clean)
        for attempt in range(2):
            async with ka._fut_lock:
                nonce = ka._next_fut_nonce()
                try:
                    authent = ka.sign_futures(endpoint_path, clean, nonce, self.api_secret)
                except ka.KrakenAuthError as exc:
                    raise KrakenTradeError(str(exc), permission_error=True) from exc
                headers = {
                    "APIKey": self.api_key,
                    "Authent": authent,
                    "Nonce": nonce,
                    "Content-Type": "application/x-www-form-urlencoded",
                    "User-Agent": "Remora Portfolio Trade",
                }
                url = f"{ka.FUT_BASE}{endpoint_path}"
                try:
                    if method == "PUT":
                        js = await self.f.put_form(url, body_str, headers=headers, retries=0, timeout=20.0)
                    else:
                        js = await self.f.post_form(url, body_str, headers=headers, retries=0, timeout=20.0)
                except FetchError as exc:
                    msg = str(exc)
                    if "401" in msg or "403" in msg or _is_permission_err(msg):
                        raise KrakenTradeError(
                            f"Kraken Futures write permission error: {msg}",
                            permission_error=True,
                        ) from exc
                    if attempt == 0 and retry_network:
                        await asyncio.sleep(0.35)
                        continue
                    raise KrakenTradeError(f"Kraken Futures order request failed: {msg}") from exc

            if not isinstance(js, dict) or js.get("result") != "success":
                err = str((js or {}).get("error") or (js or {}).get("errors") or "Kraken Futures API error")
                if "nonce" in err.lower() and attempt == 0:
                    await asyncio.sleep(0.15)
                    continue
                raise KrakenTradeError(err, permission_error=_is_permission_err(err))
            return js

        raise KrakenTradeError("Kraken Futures order request failed after retry")

    async def send_order(
        self,
        *,
        symbol: str,
        side: str,
        order_type: str,
        size: float,
        limit_price: float | None = None,
        stop_price: float | None = None,
        reduce_only: bool = False,
        trigger_signal: str = "mark",
        cli_ord_id: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """POST /derivatives/api/v3/sendorder. Never re-sent after a network error."""
        if dry_run:
            return {
                "status": "dry_run",
                "order_id": f"dry-fut-{int(time.time() * 1000)}",
                "symbol": symbol,
                "side": side,
                "order_type": order_type,
                "size": size,
                "limit_price": limit_price,
                "stop_price": stop_price,
                "reduce_only": reduce_only,
            }

        params: dict[str, Any] = {
            "symbol": symbol,
            "side": side,
            "orderType": order_type,
            "size": size,
            "reduceOnly": reduce_only,
        }
        if limit_price is not None:
            params["limitPrice"] = limit_price
        if stop_price is not None:
            params["stopPrice"] = stop_price
            params["triggerSignal"] = trigger_signal or "mark"

        if cli_ord_id:
            params["cliOrdId"] = cli_ord_id

        js = await self._request_private("POST", "/derivatives/api/v3/sendorder", params, retry_network=False)
        st = js.get("sendStatus") or {}
        ord_status = str(st.get("status") or "")
        if ord_status not in ("placed", "partiallyFilled", "filled", "untouched"):
            raise KrakenTradeError(
                f"Kraken Futures rejected order ({symbol} {order_type}): {ord_status or js}",
                permission_error=_is_permission_err(ord_status),
            )
        return {
            "status": ord_status,
            "order_id": st.get("order_id") or "",
            "symbol": symbol,
            "side": side,
            "order_type": order_type,
            "size": size,
            "limit_price": limit_price,
            "stop_price": stop_price,
            "reduce_only": reduce_only,
        }

    async def edit_order(
        self,
        order_id: str,
        *,
        size: float | None = None,
        limit_price: float | None = None,
        stop_price: float | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """POST /derivatives/api/v3/editorder."""
        if dry_run:
            return {"status": "dry_run_edited", "order_id": order_id}
        params: dict[str, Any] = {"orderId": order_id}
        if size is not None:
            params["size"] = size
        if limit_price is not None:
            params["limitPrice"] = limit_price
        if stop_price is not None:
            params["stopPrice"] = stop_price
        js = await self._request_private("POST", "/derivatives/api/v3/editorder", params)
        st = js.get("editStatus") or {}
        if st.get("status") not in ("edited", "placed"):
            raise KrakenTradeError(f"Edit order rejected: {st.get('status') or js}")
        return {"status": st.get("status"), "order_id": st.get("orderId") or order_id}

    async def cancel_order(self, order_id: str, *, dry_run: bool = False) -> dict[str, Any]:
        """POST /derivatives/api/v3/cancelorder."""
        if dry_run:
            return {"status": "dry_run_cancelled", "order_id": order_id}
        js = await self._request_private("POST", "/derivatives/api/v3/cancelorder", {"order_id": order_id})
        st = js.get("cancelStatus") or {}
        if st.get("status") not in ("cancelled", "filled"):
            raise KrakenTradeError(f"Cancel order failed: {st.get('status') or js}")
        return {"status": st.get("status"), "order_id": order_id}

    async def set_leverage_preference(
        self,
        symbol: str,
        max_leverage: float,
        margin_mode: str = "isolated",
        *,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """PUT /derivatives/api/v3/leveragepreferences."""
        if dry_run:
            return {"status": "dry_run", "symbol": symbol, "maxLeverage": max_leverage, "marginMode": margin_mode}
        params = {"symbol": symbol, "maxLeverage": round(float(max_leverage), 2), "marginMode": margin_mode}
        return await self._request_private("PUT", "/derivatives/api/v3/leveragepreferences", params)
