"""Kraken Pro Trade Execution & Risk Impact Engine (Spot + Derivatives).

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

from .. import storage
from ..config import Settings
from ..net import FetchError, Fetcher
from . import kraken as kraken_fut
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


def validate_sl_tp(
    side: str,
    mark_price: float,
    stop_loss: float | None,
    take_profit: float | None,
) -> None:
    """Validate that SL and TP sit on valid sides of current market/mark price."""
    if not mark_price or mark_price <= 0:
        return
    s = (side or "long").lower()
    if s == "long":
        if stop_loss is not None and stop_loss >= mark_price:
            raise KrakenTradeError(
                f"Stop-loss (${stop_loss:g}) for a LONG must be below current price (${mark_price:g})"
            )
        if take_profit is not None and take_profit <= mark_price:
            raise KrakenTradeError(
                f"Take-profit (${take_profit:g}) for a LONG must be above current price (${mark_price:g})"
            )
    else:
        if stop_loss is not None and stop_loss <= mark_price:
            raise KrakenTradeError(
                f"Stop-loss (${stop_loss:g}) for a SHORT must be above current price (${mark_price:g})"
            )
        if take_profit is not None and take_profit >= mark_price:
            raise KrakenTradeError(
                f"Take-profit (${take_profit:g}) for a SHORT must be below current price (${mark_price:g})"
            )


def compute_order_impact(
    *,
    venue: str,
    symbol: str,
    side: str,
    qty: float,
    entry_price: float,
    mark_price: float,
    target_price: float | None,
    stop_price: float | None,
    margin_used_usd: float,
    account_equity_usd: float,
    eurusd: float,
    fee_rate: float = 0.0,
    is_inverse: bool = False,
) -> dict[str, Any]:
    """Calculate capital & percentage gain/loss for Take-Profit and Stop-Loss levels."""
    s = (side or "long").lower()
    sgn = 1.0 if s == "long" else -1.0
    eurusd_v = eurusd if (eurusd and eurusd > 0) else 1.08
    ref_entry = entry_price if (entry_price and entry_price > 0) else mark_price
    denom_usd = margin_used_usd if (margin_used_usd and margin_used_usd > 0) else (
        qty if is_inverse else max(1e-9, ref_entry * qty)
    )
    acct_denom = account_equity_usd if (account_equity_usd and account_equity_usd > 0) else denom_usd

    def _side_calc(px: float | None, kind: str) -> dict[str, Any] | None:
        if px is None or px <= 0 or qty <= 0:
            return None
        if is_inverse:
            raw_entry = qty * (1.0 / ref_entry - 1.0 / px) * px * sgn if ref_entry > 0 else 0.0
            raw_mark = qty * (1.0 / mark_price - 1.0 / px) * px * sgn if mark_price > 0 else 0.0
            exit_notional = qty
        else:
            raw_entry = (px - ref_entry) * qty * sgn
            raw_mark = (px - mark_price) * qty * sgn if mark_price > 0 else 0.0
            exit_notional = px * qty
        fee_usd = exit_notional * max(0.0, fee_rate)
        net_entry_usd = raw_entry - fee_usd
        net_mark_usd = raw_mark - fee_usd
        dist_mark_pct = ((px / mark_price - 1.0) * 100.0 * sgn) if mark_price > 0 else 0.0
        dist_entry_pct = ((px / ref_entry - 1.0) * 100.0 * sgn) if ref_entry > 0 else 0.0
        roe_pct = (net_entry_usd / denom_usd * 100.0) if denom_usd > 0 else 0.0
        acct_pct = (net_entry_usd / acct_denom * 100.0) if acct_denom > 0 else 0.0
        return {
            "price": px,
            "dist_from_mark_pct": round(dist_mark_pct, 2),
            "dist_from_entry_pct": round(dist_entry_pct, 2),
            "pnl_from_entry_usd": round(net_entry_usd, 2),
            "pnl_from_entry_eur": round(net_entry_usd / eurusd_v, 2),
            "pnl_from_mark_usd": round(net_mark_usd, 2),
            "pnl_from_mark_eur": round(net_mark_usd / eurusd_v, 2),
            "roe_pct": round(roe_pct, 2),
            "account_pct": round(acct_pct, 2),
            "est_fee_eur": round(fee_usd / eurusd_v, 2),
            "is_locked_profit": bool(kind == "stop_loss" and net_entry_usd > 0),
        }

    tp_info = _side_calc(target_price, "take_profit")
    sl_info = _side_calc(stop_price, "stop_loss")
    rr = None
    if tp_info and sl_info and tp_info["pnl_from_mark_usd"] > 0 and sl_info["pnl_from_mark_usd"] < 0:
        rr = round(tp_info["pnl_from_mark_usd"] / abs(sl_info["pnl_from_mark_usd"]), 2)

    return {
        "venue": venue,
        "symbol": symbol,
        "side": s,
        "qty": qty,
        "take_profit": tp_info,
        "stop_loss": sl_info,
        "rr_ratio": rr,
    }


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
    ) -> dict[str, Any]:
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
                    if attempt == 0:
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
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """POST /derivatives/api/v3/sendorder."""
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

        js = await self._request_private("POST", "/derivatives/api/v3/sendorder", params)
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


# ---------- Kraken Spot Write Client ----------

class KrakenSpotTradeClient:
    """Order placement & cancellation for Kraken Spot / Pro (including tokenized_asset xStocks)."""

    def __init__(self, fetcher: Fetcher, api_key: str, api_secret: str):
        self.f = fetcher
        self.api_key = (api_key or "").strip()
        self.api_secret = (api_secret or "").strip()

    async def _post_private(self, uri_path: str, params: dict[str, Any]) -> dict[str, Any]:
        if not self.api_key or not self.api_secret:
            raise KrakenTradeError("Kraken Spot API key and secret are required")

        for attempt in range(2):
            async with ka._spot_lock:
                body = {k: str(v) for k, v in params.items() if v is not None}
                body["nonce"] = ka._next_spot_nonce()
                try:
                    sig, postdata = ka.sign_spot(uri_path, body, self.api_secret)
                except ka.KrakenAuthError as exc:
                    raise KrakenTradeError(str(exc), permission_error=True) from exc
                headers = {
                    "API-Key": self.api_key,
                    "API-Sign": sig,
                    "Content-Type": "application/x-www-form-urlencoded",
                    "User-Agent": "Remora Portfolio Trade",
                }
                try:
                    js = await self.f.post_form(
                        f"{ka.SPOT_BASE}{uri_path}",
                        postdata,
                        headers=headers,
                        retries=0,
                        timeout=20.0,
                    )
                except FetchError as exc:
                    msg = str(exc)
                    if "401" in msg or "403" in msg or _is_permission_err(msg):
                        raise KrakenTradeError(f"Kraken Spot auth error: {msg}", permission_error=True) from exc
                    if attempt == 0:
                        await asyncio.sleep(0.35)
                        continue
                    raise KrakenTradeError(f"Kraken Spot order request failed: {msg}") from exc

            errs = (js or {}).get("error") or []
            if errs:
                joined = "; ".join(str(e) for e in errs)
                if "Invalid nonce" in joined and attempt == 0:
                    await asyncio.sleep(0.15)
                    continue
                raise KrakenTradeError(joined, permission_error=_is_permission_err(joined))
            return (js or {}).get("result") or {}

        raise KrakenTradeError("Kraken Spot order request failed after nonce retry")

    async def add_order(
        self,
        *,
        pair: str,
        side: str,
        order_type: str,
        volume: float,
        price: float | None = None,
        price2: float | None = None,
        asset_class: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """POST /0/private/AddOrder."""
        if dry_run:
            return {
                "status": "dry_run",
                "order_id": f"dry-spot-{int(time.time() * 1000)}",
                "pair": pair,
                "side": side,
                "order_type": order_type,
                "volume": volume,
                "price": price,
                "price2": price2,
                "asset_class": asset_class,
            }

        params: dict[str, Any] = {
            "pair": pair,
            "type": side,
            "ordertype": order_type,
            "volume": fmt_num(volume),
        }
        if price is not None:
            params["price"] = fmt_num(price)
        if price2 is not None:
            params["price2"] = fmt_num(price2)
        if asset_class == "tokenized_asset":
            params["asset_class"] = "tokenized_asset"

        res = await self._post_private("/0/private/AddOrder", params)
        txids = res.get("txid") or []
        return {
            "status": "placed",
            "order_id": txids[0] if txids else "",
            "descr": (res.get("descr") or {}).get("order") or "",
            "pair": pair,
            "side": side,
            "order_type": order_type,
            "volume": volume,
            "price": price,
        }

    async def cancel_order(self, txid: str, *, dry_run: bool = False) -> dict[str, Any]:
        """POST /0/private/CancelOrder."""
        if dry_run:
            return {"status": "dry_run_cancelled", "order_id": txid}
        res = await self._post_private("/0/private/CancelOrder", {"txid": txid})
        return {"status": "cancelled", "order_id": txid, "count": res.get("count", 1)}


# ---------- High-Level Action Orchestrators ----------

async def _get_perp_spec(f: Fetcher, symbol: str, region: str) -> tuple[float, float]:
    """Return (tick_size, min_qty) for a Kraken perpetual symbol."""
    try:
        insts, _ = await kraken_fut.get_perpetuals(f, region)
    except Exception:  # noqa: BLE001
        return 0.01, 0.0001
    sym_u = symbol.upper()
    for i in insts:
        if i.symbol.upper() == sym_u:
            return float(i.tick_size or 0.01), float(i.min_qty or 0.0001)
    return 0.01, 0.0001


async def execute_deriv_protect(
    f: Fetcher,
    creds: dict[str, str | None],
    settings: Settings,
    *,
    symbol: str,
    side: str,
    size: float,
    mark_price: float,
    stop_loss: float | None = None,
    take_profit: float | None = None,
    portion_pct: float = 100.0,
    trigger_signal: str = "mark",
    limit_offset_pct: float | None = None,
    replace_existing: bool = True,
    existing_orders: list[dict[str, Any]] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Place reduceOnly SL and/or TP orders on Kraken Futures, cancelling old ones ONLY after success."""
    if stop_loss is None and take_profit is None:
        raise KrakenTradeError("Specify a stop-loss price, a take-profit price, or both")

    tick, min_qty = await _get_perp_spec(f, symbol, settings.region)
    qty = round_qty(size * max(1.0, min(100.0, portion_pct)) / 100.0, min_qty)
    sl_px = round_tick(stop_loss, tick) if stop_loss is not None else None
    tp_px = round_tick(take_profit, tick) if take_profit is not None else None
    validate_sl_tp(side, mark_price, sl_px, tp_px)

    client = KrakenFuturesTradeClient(f, creds.get("futures_key") or "", creds.get("futures_secret") or "")
    close_side = "sell" if (side or "long").lower() == "long" else "buy"
    placed: list[dict[str, Any]] = []

    if sl_px is not None:
        lmt = None
        if limit_offset_pct and limit_offset_pct > 0:
            sgn = -1 if close_side == "sell" else 1
            lmt = round_tick(sl_px * (1.0 + sgn * limit_offset_pct / 100.0), tick)
        res_sl = await client.send_order(
            symbol=symbol,
            side=close_side,
            order_type="stp",
            size=qty,
            stop_price=sl_px,
            limit_price=lmt,
            reduce_only=True,
            trigger_signal=trigger_signal,
            dry_run=dry_run,
        )
        placed.append({"kind": "stop_loss", **res_sl})
        storage.log_order(
            venue="derivatives", symbol=symbol, action="set_stop_loss", side=close_side,
            order_type="stp", size=qty, price=lmt, stop_price=sl_px,
            status=res_sl["status"], order_id=res_sl.get("order_id"), dry_run=dry_run,
            detail=f"SL @ {sl_px} ({trigger_signal})",
        )

    if tp_px is not None:
        res_tp = await client.send_order(
            symbol=symbol,
            side=close_side,
            order_type="take_profit",
            size=qty,
            stop_price=tp_px,
            limit_price=None,
            reduce_only=True,
            trigger_signal=trigger_signal,
            dry_run=dry_run,
        )
        placed.append({"kind": "take_profit", **res_tp})
        storage.log_order(
            venue="derivatives", symbol=symbol, action="set_take_profit", side=close_side,
            order_type="take_profit", size=qty, price=None, stop_price=tp_px,
            status=res_tp["status"], order_id=res_tp.get("order_id"), dry_run=dry_run,
            detail=f"TP @ {tp_px} ({trigger_signal})",
        )

    # Cancel superseded protective orders ONLY after new orders succeeded
    cancelled: list[dict[str, Any]] = []
    if replace_existing and existing_orders and placed:
        want_sl = sl_px is not None
        want_tp = tp_px is not None
        for ord_o in existing_orders:
            oid = ord_o.get("order_id")
            if not oid or ord_o.get("side") != close_side:
                continue
            otype = (ord_o.get("order_type") or "").lower()
            is_sl = otype in ("stp", "stop", "stop_loss", "trailing_stop") or (
                ord_o.get("reduce_only") and ((close_side == "sell" and (ord_o.get("stop_price") or 0) < mark_price) or (close_side == "buy" and (ord_o.get("stop_price") or 0) > mark_price))
            )
            is_tp = otype == "take_profit" or (
                ord_o.get("reduce_only") and not is_sl
            )
            if (want_sl and is_sl) or (want_tp and is_tp):
                try:
                    c_res = await client.cancel_order(str(oid), dry_run=dry_run)
                    cancelled.append(c_res)
                    storage.log_order(
                        venue="derivatives", symbol=symbol, action="cancel_replaced", side=close_side,
                        order_type=otype or "order", size=ord_o.get("unfilled_size") or 0,
                        price=ord_o.get("limit_price"), stop_price=ord_o.get("stop_price"),
                        status=c_res["status"], order_id=str(oid), dry_run=dry_run,
                    )
                except KrakenTradeError:
                    pass

    return {"ok": True, "dry_run": dry_run, "orders": placed, "cancelled": cancelled}


async def execute_deriv_close(
    f: Fetcher,
    creds: dict[str, str | None],
    settings: Settings,
    *,
    symbol: str,
    side: str,
    size: float,
    portion_pct: float = 100.0,
    order_type: str = "mkt",
    limit_price: float | None = None,
    flip: bool = False,
    flip_size: float | None = None,
    flip_stop: float | None = None,
    flip_target: float | None = None,
    flip_leverage: float | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Close or partially reduce an open Kraken Futures position (and optionally flip)."""
    tick, min_qty = await _get_perp_spec(f, symbol, settings.region)
    qty = round_qty(size * max(1.0, min(100.0, portion_pct)) / 100.0, min_qty)
    close_side = "sell" if (side or "long").lower() == "long" else "buy"
    lmt = round_tick(limit_price, tick) if (order_type == "lmt" and limit_price) else None
    if order_type == "lmt" and not lmt:
        raise KrakenTradeError("Limit price is required for a limit close order")

    client = KrakenFuturesTradeClient(f, creds.get("futures_key") or "", creds.get("futures_secret") or "")
    res = await client.send_order(
        symbol=symbol,
        side=close_side,
        order_type=order_type,
        size=qty,
        limit_price=lmt,
        reduce_only=True,
        dry_run=dry_run,
    )
    storage.log_order(
        venue="derivatives", symbol=symbol, action="close_partial" if portion_pct < 99.9 else "close",
        side=close_side, order_type=order_type, size=qty, price=lmt, stop_price=None,
        status=res["status"], order_id=res.get("order_id"), dry_run=dry_run,
        detail=f"Close {portion_pct:.0f}% ({qty} qty)",
    )
    orders = [{"kind": "close", **res}]

    if flip and portion_pct >= 99.9:
        opp_side = "short" if (side or "long").lower() == "long" else "long"
        f_qty = flip_size or qty
        open_res = await execute_deriv_open(
            f, creds, settings,
            symbol=symbol,
            side=opp_side,
            size=f_qty,
            order_type="mkt",
            leverage=flip_leverage,
            stop_loss=flip_stop,
            take_profit=flip_target,
            dry_run=dry_run,
        )
        orders.extend(open_res["orders"])

    return {"ok": True, "dry_run": dry_run, "orders": orders}


async def execute_deriv_open(
    f: Fetcher,
    creds: dict[str, str | None],
    settings: Settings,
    *,
    symbol: str,
    side: str,
    size: float,
    order_type: str = "mkt",
    limit_price: float | None = None,
    leverage: float | None = None,
    margin_mode: str = "isolated",
    stop_loss: float | None = None,
    take_profit: float | None = None,
    trigger_signal: str = "mark",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Open a new Kraken Futures position with optional leverage cap + SL/TP protection."""
    tick, min_qty = await _get_perp_spec(f, symbol, settings.region)
    qty = round_qty(size, min_qty)
    ord_side = "buy" if (side or "long").lower() == "long" else "sell"
    lmt = round_tick(limit_price, tick) if (order_type == "lmt" and limit_price) else None
    if order_type == "lmt" and not lmt:
        raise KrakenTradeError("Limit price is required for limit entry")

    client = KrakenFuturesTradeClient(f, creds.get("futures_key") or "", creds.get("futures_secret") or "")
    if leverage is not None and leverage >= 1.0:
        try:
            await client.set_leverage_preference(symbol, leverage, margin_mode=margin_mode, dry_run=dry_run)
        except KrakenTradeError:
            pass  # best-effort; some accounts enforce contract-level margin

    orders: list[dict[str, Any]] = []
    entry_res = await client.send_order(
        symbol=symbol,
        side=ord_side,
        order_type=order_type,
        size=qty,
        limit_price=lmt,
        reduce_only=False,
        dry_run=dry_run,
    )
    orders.append({"kind": "entry", **entry_res})
    storage.log_order(
        venue="derivatives", symbol=symbol, action="open_position", side=ord_side,
        order_type=order_type, size=qty, price=lmt, stop_price=None,
        status=entry_res["status"], order_id=entry_res.get("order_id"), dry_run=dry_run,
        detail=f"{side.upper()} {qty} @ {lmt or 'MKT'}",
    )

    if stop_loss is not None or take_profit is not None:
        ref_px = lmt or 0.0
        if ref_px <= 0:
            tks = await kraken_fut.get_tickers(f)
            tk = tks.get(symbol.upper()) or {}
            ref_px = float(tk.get("markPrice") or tk.get("last") or 0.0)
        prot = await execute_deriv_protect(
            f, creds, settings,
            symbol=symbol,
            side=side,
            size=qty,
            mark_price=ref_px,
            stop_loss=stop_loss,
            take_profit=take_profit,
            trigger_signal=trigger_signal,
            replace_existing=False,
            dry_run=dry_run,
        )
        orders.extend(prot["orders"])

    return {"ok": True, "dry_run": dry_run, "orders": orders}


async def execute_spot_protect(
    f: Fetcher,
    creds: dict[str, str | None],
    settings: Settings,
    *,
    pair: str,
    asset_class: str | None,
    qty: float,
    live_price: float,
    stop_loss: float | None = None,
    take_profit: float | None = None,
    sl_pct_split: float = 100.0,
    tp_pct_split: float = 100.0,
    replace_existing: bool = True,
    existing_orders: list[dict[str, Any]] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Place Spot stop-loss and/or take-profit sell order(s)."""
    if not pair:
        raise KrakenTradeError(
            "This xStock is Convert-only on Kraken (no public Spot order book pair); manage via Kraken Convert."
        )
    if stop_loss is None and take_profit is None:
        raise KrakenTradeError("Specify a stop-loss price, a take-profit price, or both")

    validate_sl_tp("long", live_price, stop_loss, take_profit)
    if stop_loss is not None and take_profit is not None and (sl_pct_split + tp_pct_split) > 100.01:
        raise KrakenTradeError(
            f"Kraken Spot locks funds per order: SL split ({sl_pct_split:.0f}%) + TP split ({tp_pct_split:.0f}%) cannot exceed 100%"
        )

    client = KrakenSpotTradeClient(f, creds.get("spot_key") or "", creds.get("spot_secret") or "")
    cancelled: list[dict[str, Any]] = []
    if replace_existing and existing_orders:
        for ord_o in existing_orders:
            oid = ord_o.get("order_id")
            if oid and ord_o.get("side") == "sell":
                try:
                    c_res = await client.cancel_order(str(oid), dry_run=dry_run)
                    cancelled.append(c_res)
                    storage.log_order(
                        venue="spot", symbol=pair, action="cancel_replaced", side="sell",
                        order_type=str(ord_o.get("order_type") or "order"), size=ord_o.get("vol") or 0,
                        price=ord_o.get("price"), stop_price=None, status=c_res["status"],
                        order_id=str(oid), dry_run=dry_run,
                    )
                except KrakenTradeError:
                    pass

    placed: list[dict[str, Any]] = []
    if stop_loss is not None:
        sl_vol = round(qty * max(1.0, min(100.0, sl_pct_split)) / 100.0, 6)
        sl_px = round(float(stop_loss), 4)
        res_sl = await client.add_order(
            pair=pair, side="sell", order_type="stop-loss", volume=sl_vol,
            price=sl_px, asset_class=asset_class, dry_run=dry_run,
        )
        placed.append({"kind": "stop_loss", **res_sl})
        storage.log_order(
            venue="spot", symbol=pair, action="set_stop_loss", side="sell",
            order_type="stop-loss", size=sl_vol, price=sl_px, stop_price=sl_px,
            status=res_sl["status"], order_id=res_sl.get("order_id"), dry_run=dry_run,
            detail=f"Spot SL @ {sl_px}",
        )

    if take_profit is not None:
        tp_vol = round(qty * max(1.0, min(100.0, tp_pct_split)) / 100.0, 6)
        tp_px = round(float(take_profit), 4)
        res_tp = await client.add_order(
            pair=pair, side="sell", order_type="limit", volume=tp_vol,
            price=tp_px, asset_class=asset_class, dry_run=dry_run,
        )
        placed.append({"kind": "take_profit", **res_tp})
        storage.log_order(
            venue="spot", symbol=pair, action="set_take_profit", side="sell",
            order_type="limit", size=tp_vol, price=tp_px, stop_price=None,
            status=res_tp["status"], order_id=res_tp.get("order_id"), dry_run=dry_run,
            detail=f"Spot TP limit @ {tp_px}",
        )

    return {"ok": True, "dry_run": dry_run, "orders": placed, "cancelled": cancelled}


async def execute_spot_order(
    f: Fetcher,
    creds: dict[str, str | None],
    settings: Settings,
    *,
    pair: str,
    asset_class: str | None,
    side: str,
    order_type: str = "limit",
    volume: float | None = None,
    price: float | None = None,
    tranches: list[dict[str, Any]] | None = None,
    eurusd: float = 1.08,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Place a single Spot order (buy/sell market/limit) or multi-tranche staggered DCA buy limits."""
    if not pair:
        raise KrakenTradeError(
            "No Spot order-book pair available (Convert-only xStock); purchase directly via Kraken Convert."
        )
    client = KrakenSpotTradeClient(f, creds.get("spot_key") or "", creds.get("spot_secret") or "")
    placed: list[dict[str, Any]] = []

    if tranches:
        for tr in tranches:
            t_px = round(float(tr["price"]), 4)
            t_eur = float(tr.get("eur") or 0.0)
            t_vol = float(tr["volume"]) if tr.get("volume") else round((t_eur * eurusd) / max(1e-9, t_px), 6)
            if t_vol <= 0 or t_px <= 0:
                continue
            res = await client.add_order(
                pair=pair, side="buy", order_type="limit", volume=t_vol,
                price=t_px, asset_class=asset_class, dry_run=dry_run,
            )
            placed.append({"kind": tr.get("label") or "tranche", **res})
            storage.log_order(
                venue="spot", symbol=pair, action="buy_tranche", side="buy",
                order_type="limit", size=t_vol, price=t_px, stop_price=None,
                status=res["status"], order_id=res.get("order_id"), dry_run=dry_run,
                detail=str(tr.get("label") or f"Buy @ {t_px}"),
            )
        if not placed:
            raise KrakenTradeError("No valid tranches with positive size/price provided")
        return {"ok": True, "dry_run": dry_run, "orders": placed}

    vol = float(volume or 0.0)
    if vol <= 0:
        raise KrakenTradeError("Spot volume must be positive")
    px = round(float(price), 4) if (order_type == "limit" and price) else None
    if order_type == "limit" and not px:
        raise KrakenTradeError("Limit price is required for a limit order")

    res = await client.add_order(
        pair=pair, side=side, order_type=order_type, volume=round(vol, 6),
        price=px, asset_class=asset_class, dry_run=dry_run,
    )
    placed.append({"kind": side, **res})
    storage.log_order(
        venue="spot", symbol=pair, action=f"spot_{side}", side=side,
        order_type=order_type, size=vol, price=px, stop_price=None,
        status=res["status"], order_id=res.get("order_id"), dry_run=dry_run,
        detail=f"Spot {side.upper()} {vol:.4f} @ {px or 'MKT'}",
    )
    return {"ok": True, "dry_run": dry_run, "orders": placed}


async def execute_swap(
    f: Fetcher,
    creds: dict[str, str | None],
    settings: Settings,
    *,
    venue: str,
    close_spec: dict[str, Any],
    open_spec: dict[str, Any],
    dry_run: bool = False,
) -> dict[str, Any]:
    """Close/sell weak holding and immediately open/buy its Crash Dips replacement."""
    if venue == "derivatives":
        c_res = await execute_deriv_close(
            f, creds, settings,
            symbol=close_spec["symbol"],
            side=close_spec["side"],
            size=float(close_spec["size"]),
            portion_pct=float(close_spec.get("portion_pct", 100.0)),
            order_type=close_spec.get("order_type", "mkt"),
            limit_price=close_spec.get("limit_price"),
            dry_run=dry_run,
        )
        o_res = await execute_deriv_open(
            f, creds, settings,
            symbol=open_spec["symbol"],
            side=open_spec["side"],
            size=float(open_spec["size"]),
            order_type=open_spec.get("order_type", "mkt"),
            limit_price=open_spec.get("limit_price"),
            leverage=open_spec.get("leverage"),
            margin_mode=open_spec.get("margin_mode", "isolated"),
            stop_loss=open_spec.get("stop_loss"),
            take_profit=open_spec.get("take_profit"),
            dry_run=dry_run,
        )
        return {"ok": True, "dry_run": dry_run, "close": c_res, "open": o_res}

    # Spot swap: sell existing asset -> buy replacement (single or tranches)
    c_res = await execute_spot_order(
        f, creds, settings,
        pair=close_spec["pair"],
        asset_class=close_spec.get("asset_class"),
        side="sell",
        order_type=close_spec.get("order_type", "market"),
        volume=float(close_spec["volume"]),
        price=close_spec.get("price"),
        dry_run=dry_run,
    )
    o_res = await execute_spot_order(
        f, creds, settings,
        pair=open_spec["pair"],
        asset_class=open_spec.get("asset_class"),
        side="buy",
        order_type=open_spec.get("order_type", "limit"),
        volume=open_spec.get("volume"),
        price=open_spec.get("price"),
        tranches=open_spec.get("tranches"),
        eurusd=float(open_spec.get("eurusd") or 1.08),
        dry_run=dry_run,
    )
    return {"ok": True, "dry_run": dry_run, "close": c_res, "open": o_res}
