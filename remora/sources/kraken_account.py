"""Strictly READ-ONLY Kraken Futures (Derivatives) private REST client & portfolio builder.

Safety guarantee: this module implements ONLY read-only account, balance, position, order,
trade-history, and ledger endpoints. No order-creation, cancellation, transfer, or withdrawal
endpoint exists anywhere in this file.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import logging
import time
from datetime import datetime
from typing import Any
from urllib.parse import urlencode

from ..net import FetchError, Fetcher, safe
from . import kraken as kraken_fut

log = logging.getLogger("remora.kraken_account")

FUT_BASE = "https://futures.kraken.com"

# Module-level lock serializes private requests so nonces never race.
_fut_lock = asyncio.Lock()
_last_fut_nonce = 0

class KrakenAuthError(Exception):
    """Raised on invalid Kraken API credentials, bad signatures, or permission errors."""


def _f(val: Any, default: float = 0.0) -> float:
    try:
        v = float(val)
        return v if v == v else default
    except (TypeError, ValueError):
        return default


def _parse_iso_ts(val: str | None) -> float | None:
    if not val:
        return None
    try:
        return datetime.fromisoformat(val.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def sign_futures(endpoint_path: str, params: dict[str, Any] | None, nonce: str, api_secret: str) -> str:
    """Compute Kraken Futures Authent header.

    CRITICAL: Kraken Futures strips leading '/derivatives' before signing
    (e.g. '/derivatives/api/v3/accounts' signs as '/api/v3/accounts').
    Algorithm:
        message = postData + nonce + endpointPath
        Authent = Base64(HMAC-SHA512(SHA256(message), Base64Decode(secret)))
    """
    if not api_secret or not api_secret.strip():
        raise KrakenAuthError("Missing Kraken Futures API secret")
    try:
        secret_bytes = base64.b64decode(api_secret.strip(), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise KrakenAuthError("Invalid Kraken Futures API secret (must be valid base64)") from exc

    sign_path = endpoint_path[len("/derivatives") :] if endpoint_path.startswith("/derivatives") else endpoint_path
    post_data = urlencode(params) if params else ""
    message = (post_data + str(nonce) + sign_path).encode("utf-8")
    sha256_hash = hashlib.sha256(message).digest()
    sig = hmac.new(secret_bytes, sha256_hash, hashlib.sha512).digest()
    return base64.b64encode(sig).decode("utf-8")


def _next_fut_nonce() -> str:
    global _last_fut_nonce
    now_ms = int(time.time() * 1000)
    _last_fut_nonce = max(now_ms, _last_fut_nonce + 1)
    return str(_last_fut_nonce)


class KrakenFuturesReadClient:
    """Read-only REST client for Kraken Derivatives / Futures (https://futures.kraken.com)."""

    def __init__(self, fetcher: Fetcher, api_key: str, api_secret: str):
        self.f = fetcher
        self.api_key = (api_key or "").strip()
        self.api_secret = (api_secret or "").strip()

    async def _get_private(self, endpoint_path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.api_key or not self.api_secret:
            raise KrakenAuthError("Kraken Futures API key and secret are required")

        for attempt in range(2):
            async with _fut_lock:
                nonce = _next_fut_nonce()
                authent = sign_futures(endpoint_path, params, nonce, self.api_secret)
                headers = {
                    "APIKey": self.api_key,
                    "Authent": authent,
                    "Nonce": nonce,
                    "User-Agent": "Remora Portfolio ReadOnly",
                }
                try:
                    js = await self.f.get_json(
                        f"{FUT_BASE}{endpoint_path}",
                        params=params,
                        headers=headers,
                        retries=0,
                        timeout=20.0,
                    )
                except FetchError as exc:
                    msg = str(exc)
                    if "401" in msg or "403" in msg:
                        raise KrakenAuthError(f"Kraken Futures auth error: {msg}") from exc
                    if attempt == 0:
                        await asyncio.sleep(0.4)
                        continue
                    raise KrakenAuthError(f"Kraken Futures request failed: {msg}") from exc

            if not isinstance(js, dict) or js.get("result") != "success":
                err = (js or {}).get("error") or (js or {}).get("errors") or "Kraken Futures API error"
                if "nonce" in str(err).lower() and attempt == 0:
                    await asyncio.sleep(0.15)
                    continue
                raise KrakenAuthError(str(err))
            return js

        raise KrakenAuthError("Kraken Futures request failed")

    async def get_accounts(self) -> dict[str, Any]:
        """GET /derivatives/api/v3/accounts."""
        res = await self._get_private("/derivatives/api/v3/accounts")
        return res.get("accounts") or {}

    async def get_open_positions(self) -> list[dict[str, Any]]:
        """GET /derivatives/api/v3/openpositions."""
        res = await self._get_private("/derivatives/api/v3/openpositions")
        return res.get("openPositions") or []

    async def get_open_orders(self) -> list[dict[str, Any]]:
        """GET /derivatives/api/v3/openorders."""
        res = await self._get_private("/derivatives/api/v3/openorders")
        return res.get("openOrders") or []

    async def get_fills(self) -> list[dict[str, Any]]:
        """GET /derivatives/api/v3/fills."""
        res = await self._get_private("/derivatives/api/v3/fills")
        return res.get("fills") or []

    async def test_connection(self) -> dict[str, Any]:
        """Verify read-only Kraken Futures connectivity."""
        try:
            accounts = await self.get_accounts()
            positions = await self.get_open_positions()
            return {
                "ok": True,
                "account_types": sorted(accounts.keys()),
                "open_positions_count": len(positions),
                "error": None,
            }
        except KrakenAuthError as exc:
            return {"ok": False, "account_types": [], "open_positions_count": 0, "error": str(exc)}


# ---------- Asset Normalization & Classification ----------

def build_derivatives_portfolio_payload(
    *,
    accounts: dict[str, Any],
    open_positions: list[dict[str, Any]],
    open_orders: list[dict[str, Any]],
    fills: list[dict[str, Any]],
    instruments: list[kraken_fut.Instrument],
    tickers: dict[str, dict],
    eurusd: float,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    """Normalize and enrich Kraken Futures account margin & open positions (pure function)."""
    now = time.time()
    inst_map = {i.symbol.upper(): i for i in instruments}
    tk_map = {k.upper(): v for k, v in (tickers or {}).items()}

    # Parse flex (Multi-Collateral) or aggregate legacy margin/cash accounts
    flex = (accounts or {}).get("flex")
    collateral_currencies: list[dict[str, Any]] = []
    if isinstance(flex, dict):
        portfolio_val_usd = _f(flex.get("portfolioValue") or flex.get("balanceValue"))
        margin_eq_usd = _f(flex.get("marginEquity") or portfolio_val_usd)
        init_margin_usd = _f(flex.get("initialMarginWithOrders") or flex.get("initialMargin"))
        maint_margin_usd = _f(flex.get("maintenanceMargin"))
        avail_margin_usd = _f(flex.get("availableMargin"))
        acct_pnl_usd = _f(flex.get("pnl"))
        acct_ufund_usd = _f(flex.get("unrealizedFunding"))
        for cur, cd in (flex.get("currencies") or {}).items():
            if not isinstance(cd, dict):
                continue
            q = _f(cd.get("quantity"))
            v = _f(cd.get("value") or cd.get("collateral"))
            if q > 0 or v > 0:
                collateral_currencies.append({
                    "currency": cur,
                    "quantity": round(q, 6),
                    "value_usd": round(v, 2),
                    "value_eur": round(v / eurusd, 2),
                    "collateral_usd": round(_f(cd.get("collateral") or v), 2),
                    "available": round(_f(cd.get("available")), 6),
                })
    else:
        portfolio_val_usd = margin_eq_usd = init_margin_usd = maint_margin_usd = avail_margin_usd = acct_pnl_usd = acct_ufund_usd = 0.0
        for acc_name, acc in (accounts or {}).items():
            if not isinstance(acc, dict):
                continue
            aux = acc.get("auxiliary") or {}
            balances = acc.get("balances") or {}
            pv = _f(aux.get("pv") or acc.get("portfolioValue"))
            if pv <= 0 and "usd" in balances:
                pv = _f(balances.get("usd"))
            portfolio_val_usd += pv
            margin_eq_usd += _f(acc.get("marginEquity") or pv)
            init_margin_usd += _f(acc.get("initialMargin") or aux.get("im"))
            maint_margin_usd += _f(acc.get("maintenanceMargin") or aux.get("mm"))
            avail_margin_usd += _f(acc.get("availableMargin") or aux.get("af"))
            acct_pnl_usd += _f(aux.get("pnl") or acc.get("pnl"))

    # Group open orders by symbol
    orders_by_sym: dict[str, list[dict[str, Any]]] = {}
    for o in open_orders or []:
        if not isinstance(o, dict):
            continue
        sym = str(o.get("symbol") or "").upper()
        if not sym:
            continue
        orders_by_sym.setdefault(sym, []).append({
            "order_id": o.get("order_id"),
            "symbol": sym,
            "side": (o.get("side") or "").lower(),
            "order_type": (o.get("orderType") or "").lower(),
            "limit_price": _f(o.get("limitPrice")) or None,
            "stop_price": _f(o.get("stopPrice")) or None,
            "unfilled_size": _f(o.get("unfilledSize") or o.get("qty")),
            "reduce_only": bool(o.get("reduceOnly")),
        })

    positions: list[dict[str, Any]] = []
    long_notional_usd = 0.0
    short_notional_usd = 0.0
    total_pos_pnl_usd = 0.0
    total_daily_funding_usd = 0.0
    unprotected_count = 0

    for raw_pos in open_positions or []:
        if not isinstance(raw_pos, dict):
            continue
        sym = str(raw_pos.get("symbol") or "").upper()
        side = str(raw_pos.get("side") or "long").lower()
        sgn = 1 if side == "long" else -1
        size = abs(_f(raw_pos.get("size")))
        entry = _f(raw_pos.get("price"))
        if not sym or size <= 0:
            continue

        inst = inst_map.get(sym)
        tk = tk_map.get(sym) or {}
        bid, ask = _f(tk.get("bid")), _f(tk.get("ask"))
        mid = (bid + ask) / 2.0 if (bid > 0 and ask > 0) else 0.0
        mark = _f(tk.get("markPrice") or tk.get("last")) or mid or entry
        index_px = _f(tk.get("indexPrice")) or mark

        is_inverse = sym.startswith(("PI_", "FI_"))
        if is_inverse:
            notional_usd = size
            entry_notional_usd = size
            raw_pnl = raw_pos.get("unrealizedPnl")
            pnl_cur = (raw_pos.get("pnlCurrency") or "").upper()
            if raw_pnl is not None:
                u_pnl_usd = _f(raw_pnl) * (mark if pnl_cur not in ("", "USD") else 1.0)
            elif entry > 0 and mark > 0:
                u_pnl_usd = size * (1.0 / entry - 1.0 / mark) * mark * sgn
            else:
                u_pnl_usd = 0.0
            raw_uf = raw_pos.get("unrealizedFunding")
            u_fund_usd = _f(raw_uf) * (mark if pnl_cur not in ("", "USD") else 1.0) if raw_uf is not None else 0.0
        else:
            notional_usd = size * mark
            entry_notional_usd = size * entry
            if raw_pos.get("unrealizedPnl") is not None:
                u_pnl_usd = _f(raw_pos.get("unrealizedPnl"))
            elif entry > 0 and mark > 0:
                u_pnl_usd = (mark - entry) * size * sgn
            else:
                u_pnl_usd = 0.0
            u_fund_usd = _f(raw_pos.get("unrealizedFunding"))

        max_fixed = raw_pos.get("maxFixedLeverage")
        if max_fixed is not None and _f(max_fixed) > 0:
            margin_mode = "isolated"
            leverage = round(_f(max_fixed), 2)
            margin_used_usd = notional_usd / leverage if leverage > 0 else notional_usd
            mm = inst.maint_margin if inst else 0.05
            liq_dist = max(0.005, 1.0 / leverage - mm)
            est_liq = entry * (1.0 - sgn * liq_dist) if entry > 0 else mark * (1.0 - sgn * liq_dist)
            dist_to_liq_pct = max(0.0, sgn * (mark - est_liq) / mark * 100.0) if mark > 0 else 0.0
        else:
            margin_mode = "cross"
            im_rate = inst.initial_margin if inst else 0.1
            margin_used_usd = notional_usd * im_rate
            leverage = round(notional_usd / max(1.0, margin_eq_usd), 2) if margin_eq_usd > 0 else round(1.0 / im_rate, 2)
            cushion_usd = max(0.0, margin_eq_usd - maint_margin_usd)
            dist_to_liq_pct = min(95.0, cushion_usd / max(1.0, notional_usd) * 100.0) if notional_usd > 0 else 95.0
            est_liq = mark * (1.0 - sgn * dist_to_liq_pct / 100.0) if mark > 0 else 0.0

        price_chg_pct = ((mark / entry - 1.0) * 100.0 * sgn) if (entry > 0 and mark > 0) else 0.0
        roe_pct = (u_pnl_usd / margin_used_usd * 100.0) if margin_used_usd > 0 else 0.0

        funding_hourly = _f(tk.get("relativeFundingRate")) if tk.get("relativeFundingRate") is not None else None
        funding_8h_pct = round(funding_hourly * 8 * 100, 4) if funding_hourly is not None else None
        funding_apr_pct = round(funding_hourly * 24 * 365 * 100, 1) if funding_hourly is not None else None
        daily_fund_usd = (-sgn * funding_hourly * 24 * notional_usd) if funding_hourly is not None else 0.0

        fill_ts = _parse_iso_ts(raw_pos.get("fillTime"))
        hold_hours = round((now - fill_ts) / 3600.0, 1) if fill_ts else None

        # Match protective stop-loss & take-profit orders
        sym_orders = orders_by_sym.get(sym) or []
        stop_loss_price = None
        take_profit_price = None
        opp_side = "sell" if side == "long" else "buy"
        for ord_o in sym_orders:
            if ord_o["side"] != opp_side:
                continue
            otype = ord_o["order_type"]
            sp = ord_o["stop_price"]
            lp = ord_o["limit_price"]
            trig = sp or lp
            if not trig:
                continue
            if otype in ("stp", "stop", "stop_loss", "trailing_stop") or (ord_o["reduce_only"] and sgn * (trig - mark) < 0):
                if stop_loss_price is None:
                    stop_loss_price = trig
            elif otype in ("take_profit",) or (ord_o["reduce_only"] and sgn * (trig - mark) > 0):
                if take_profit_price is None:
                    take_profit_price = trig

        has_stop = stop_loss_price is not None
        if not has_stop:
            unprotected_count += 1
        dist_to_stop_pct = round(abs(mark - stop_loss_price) / mark * 100.0, 2) if (has_stop and mark > 0) else None
        loss_at_stop_usd = None
        if has_stop and entry > 0:
            if is_inverse:
                loss_at_stop_usd = round(max(0.0, size * abs(1.0 / entry - 1.0 / stop_loss_price) * stop_loss_price), 2)
            else:
                adverse = sgn * (entry - stop_loss_price)
                loss_at_stop_usd = round(max(0.0, adverse * size), 2)

        disp = (
            (inst.base[:-1].upper() + "x" if (inst.asset_class == "stock" and inst.base.upper().endswith("X")) else inst.base.upper())
            if inst
            else sym.replace("PF_", "").replace("PI_", "").replace("USD", "")
        )

        if side == "long":
            long_notional_usd += notional_usd
        else:
            short_notional_usd += notional_usd
        total_pos_pnl_usd += u_pnl_usd
        total_daily_funding_usd += daily_fund_usd

        positions.append({
            "venue": "derivatives",
            "symbol": sym,
            "display": disp,
            "name": inst.name_hint if inst else disp,
            "asset_class": inst.asset_class if inst else "crypto",
            "category": inst.category if inst else "Other",
            "equity_ticker": inst.equity_ticker if inst else None,
            "side": side,
            "size": size,
            "entry_price": round(entry, 6),
            "mark_price": round(mark, 6),
            "index_price": round(index_px, 6),
            "notional_usd": round(notional_usd, 2),
            "notional_eur": round(notional_usd / eurusd, 2),
            "entry_notional_usd": round(entry_notional_usd, 2),
            "margin_mode": margin_mode,
            "leverage": leverage,
            "contract_max_leverage": inst.max_leverage if inst else 10.0,
            "margin_used_usd": round(margin_used_usd, 2),
            "margin_used_eur": round(margin_used_usd / eurusd, 2),
            "unrealized_pnl_usd": round(u_pnl_usd, 2),
            "unrealized_pnl_eur": round(u_pnl_usd / eurusd, 2),
            "unrealized_funding_usd": round(u_fund_usd, 2),
            "price_change_pct": round(price_chg_pct, 2),
            "roe_pct": round(roe_pct, 2),
            "est_liquidation": round(est_liq, 6) if est_liq > 0 else None,
            "dist_to_liq_pct": round(dist_to_liq_pct, 2),
            "funding_8h_pct": funding_8h_pct,
            "funding_apr_pct": funding_apr_pct,
            "est_daily_funding_usd": round(daily_fund_usd, 4),
            "est_daily_funding_eur": round(daily_fund_usd / eurusd, 4),
            "chg_24h_pct": round(_f(tk.get("change24h")), 2) if tk.get("change24h") is not None else None,
            "hold_hours": hold_hours,
            "has_stop_loss": has_stop,
            "stop_loss_price": stop_loss_price,
            "take_profit_price": take_profit_price,
            "dist_to_stop_pct": dist_to_stop_pct,
            "loss_at_stop_eur": round(loss_at_stop_usd / eurusd, 2) if loss_at_stop_usd is not None else None,
            "open_orders": sym_orders,
        })

    positions.sort(key=lambda x: -x["notional_usd"])
    net_exp_usd = long_notional_usd - short_notional_usd
    gross_exp_usd = long_notional_usd + short_notional_usd
    margin_util_pct = round(init_margin_usd / margin_eq_usd * 100.0, 1) if margin_eq_usd > 0 else 0.0
    maint_ratio_pct = round(maint_margin_usd / margin_eq_usd * 100.0, 1) if margin_eq_usd > 0 else 0.0
    total_pnl_usd = acct_pnl_usd if (acct_pnl_usd != 0 or not positions) else total_pos_pnl_usd

    return {
        "connected": True,
        "account": {
            "portfolio_value_usd": round(portfolio_val_usd, 2),
            "portfolio_value_eur": round(portfolio_val_usd / eurusd, 2),
            "margin_equity_usd": round(margin_eq_usd, 2),
            "margin_equity_eur": round(margin_eq_usd / eurusd, 2),
            "initial_margin_usd": round(init_margin_usd, 2),
            "initial_margin_eur": round(init_margin_usd / eurusd, 2),
            "maintenance_margin_usd": round(maint_margin_usd, 2),
            "maintenance_margin_eur": round(maint_margin_usd / eurusd, 2),
            "available_margin_usd": round(avail_margin_usd, 2),
            "available_margin_eur": round(avail_margin_usd / eurusd, 2),
            "unrealized_pnl_usd": round(total_pnl_usd, 2),
            "unrealized_pnl_eur": round(total_pnl_usd / eurusd, 2),
            "unrealized_funding_usd": round(acct_ufund_usd, 2),
            "margin_utilization_pct": margin_util_pct,
            "maint_ratio_pct": maint_ratio_pct,
            "long_notional_usd": round(long_notional_usd, 2),
            "long_notional_eur": round(long_notional_usd / eurusd, 2),
            "short_notional_usd": round(short_notional_usd, 2),
            "short_notional_eur": round(short_notional_usd / eurusd, 2),
            "net_exposure_usd": round(net_exp_usd, 2),
            "net_exposure_eur": round(net_exp_usd / eurusd, 2),
            "gross_exposure_usd": round(gross_exp_usd, 2),
            "gross_exposure_eur": round(gross_exp_usd / eurusd, 2),
            "account_leverage": round(gross_exp_usd / margin_eq_usd, 2) if margin_eq_usd > 0 else 0.0,
            "est_daily_funding_usd": round(total_daily_funding_usd, 2),
            "est_daily_funding_eur": round(total_daily_funding_usd / eurusd, 2),
            "position_count": len(positions),
            "long_count": sum(1 for p in positions if p["side"] == "long"),
            "short_count": sum(1 for p in positions if p["side"] == "short"),
            "unprotected_count": unprotected_count,
            "open_orders_count": len(open_orders or []),
            "collateral_currencies": collateral_currencies,
        },
        "positions": positions,
        "recent_fills_count": len(fills or []),
        "warnings": warnings or [],
    }


# ---------- High-Level Live Fetchers ----------

async def fetch_derivatives_portfolio(
    f: Fetcher,
    api_key: str,
    api_secret: str,
    region: str = "eu",
    eurusd: float | None = None,
) -> dict[str, Any]:
    """Fetch complete read-only Kraken Futures / Derivatives account, positions & open orders."""
    client = KrakenFuturesReadClient(f, api_key, api_secret)
    warnings: list[str] = []

    (insts, _), tickers, eurusd_res, accounts, open_positions, open_orders = await asyncio.gather(
        kraken_fut.get_perpetuals(f, region),
        safe(kraken_fut.get_tickers(f), {}, "fut tickers"),
        safe(kraken_fut.get_eurusd(f), 1.08, "eurusd") if eurusd is None else asyncio.sleep(0, result=eurusd),
        client.get_accounts(),
        client.get_open_positions(),
        client.get_open_orders(),
    )
    fills = await safe(client.get_fills(), [], "fut fills") or []

    return build_derivatives_portfolio_payload(
        accounts=accounts,
        open_positions=open_positions,
        open_orders=open_orders,
        fills=fills,
        instruments=insts,
        tickers=tickers or {},
        eurusd=eurusd_res or 1.08,
        warnings=warnings,
    )
