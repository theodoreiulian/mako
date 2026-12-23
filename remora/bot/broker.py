"""The bot's connection to the Kraken Futures account. The engine only uses these calls:

  sync()                 -> State (equity, positions, resting orders)
  market_data()          -> tickers + EUR/USD
  open_ioc(...)          entry: immediate-or-cancel limit, isolated margin (never a naked market order)
  place_trigger(...)     reduce-only stop / take-profit, triggered on the mark price, resting at Kraken
  cancel(order_id), close_market(...)
  log_since(id)          -> account log entries (fills, fees, funding, transfers) with id > `id`

No withdrawal or transfer endpoint exists in this file or in the client it uses.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

from ..net import FetchError, Fetcher
from ..sources import kraken as kraken_fut
from ..sources import kraken_account as ka
from ..sources import kraken_trade as kt
from . import market

TAKER = 0.0005
STOP_TYPES = ("stp", "stop", "stop_loss", "trailing_stop")


class BrokerError(RuntimeError):
    """The account could not be read, or an order was refused."""


class OrderUnknown(BrokerError):
    """The request died on the network: the order may or may not exist at Kraken."""


@dataclass
class State:
    ts: float
    equity_usd: float
    margin_used_usd: float
    available_usd: float
    eurusd: float
    positions: dict[str, dict] = field(default_factory=dict)  # symbol -> {side, size, entry, leverage, upnl_usd}
    orders: dict[str, list[dict]] = field(default_factory=dict)  # symbol -> [{id, side, kind, stop_px, size, reduce_only}]
    tickers: dict[str, dict] = field(default_factory=dict)

    @property
    def equity_eur(self) -> float:
        return self.equity_usd / self.eurusd

    def mark(self, symbol: str) -> float | None:
        t = self.tickers.get(symbol) or {}
        v = t.get("markPrice") or t.get("last")
        return float(v) if v else None


class LiveBroker:
    mode = "live"

    def __init__(self, f: Fetcher, key: str, secret: str):
        if not key or not secret:
            raise BrokerError("the bot needs Kraken Futures API keys")
        self.f = f
        self.read = ka.KrakenFuturesReadClient(f, key, secret)
        self.trade = kt.KrakenFuturesTradeClient(f, key, secret)
        self.key, self.secret = key, secret
        self._insts: tuple[float, dict[str, kraken_fut.Instrument]] = (0.0, {})
        self._fx: tuple[float, float] = (0.0, 0.0)

    async def market_data(self) -> tuple[dict[str, dict], float]:
        data = await self.f.get_json(f"{kraken_fut.FUT}/derivatives/api/v3/tickers", ttl=4, retries=1)
        tickers = {t["symbol"]: t for t in data.get("tickers", []) if "symbol" in t}
        if not tickers:
            raise BrokerError("Kraken returned no tickers")
        if time.time() - self._fx[0] > 300:
            try:
                self._fx = (time.time(), await kraken_fut.get_eurusd(self.f))
            except Exception:  # noqa: BLE001 - keep the last rate; EUR/USD moves slowly
                if not self._fx[1]:
                    raise
        return tickers, self._fx[1]

    async def instruments(self) -> dict[str, kraken_fut.Instrument]:
        if time.time() - self._insts[0] > 900:
            insts, _ = await kraken_fut.get_perpetuals(self.f, "eu")
            if insts:
                self._insts = (time.time(), {i.symbol: i for i in insts})
        return self._insts[1]

    async def order_book(self, symbol: str) -> dict[str, list[list[float]]]:
        return await market.order_book(self.f, symbol)

    async def sync(self) -> State:
        try:
            tickers, eurusd = await self.market_data()
            accounts = await self.read.get_accounts()
            raw_pos = await self.read.get_open_positions()
            raw_ord = await self.read.get_open_orders()
        except (FetchError, ka.KrakenAuthError) as exc:
            raise BrokerError(str(exc)) from exc
        flex = accounts.get("flex")
        if not isinstance(flex, dict) or flex.get("marginEquity") is None:
            raise BrokerError("Kraken returned no multi-collateral (flex) account")
        st = State(ts=time.time(), equity_usd=float(flex["marginEquity"]),
                   margin_used_usd=float(flex.get("initialMarginWithOrders") or flex.get("initialMargin") or 0.0),
                   available_usd=float(flex.get("availableMargin") or 0.0), eurusd=eurusd, tickers=tickers)
        insts = await self.instruments()
        for p in raw_pos:
            sym = str(p.get("symbol") or "").upper()
            size = abs(float(p.get("size") or 0))
            if not sym.startswith("PF_") or size <= 0:
                continue  # the bot only knows multi-collateral perpetuals
            side, entry = p["side"].lower(), float(p.get("price") or 0)
            inst = insts.get(sym)
            lev = float(p.get("maxFixedLeverage") or 0) or (inst.max_leverage if inst else 2.0)
            mark = st.mark(sym) or entry
            st.positions[sym] = {"side": side, "size": size, "entry": entry, "leverage": lev,
                                 "upnl_usd": (mark - entry) * size * (1 if side == "long" else -1),
                                 "isolated": bool(p.get("maxFixedLeverage"))}
        for o in raw_ord:
            sym = str(o.get("symbol") or "").upper()
            typ = str(o.get("orderType") or "").lower()
            st.orders.setdefault(sym, []).append({
                "id": o.get("order_id"), "side": str(o.get("side") or "").lower(),
                "kind": "stop" if typ in STOP_TYPES else "target" if typ == "take_profit" else "other",
                "stop_px": float(o.get("stopPrice") or 0) or None, "size": float(o.get("unfilledSize") or 0),
                "reduce_only": bool(o.get("reduceOnly")),
            })
        return st

    async def _send(self, coro):
        try:
            return await coro
        except kt.KrakenTradeError as exc:
            if "request failed" in str(exc):
                raise OrderUnknown(str(exc)) from exc
            raise BrokerError(str(exc)) from exc

    async def set_leverage(self, symbol: str, leverage: float) -> None:
        # Not best-effort: without this the position would open on cross margin at the contract's
        # maximum leverage, so a refusal must abort the entry.
        await self._send(self.trade.set_leverage_preference(symbol, leverage, margin_mode="isolated"))

    async def open_ioc(self, symbol: str, side: str, qty: float, limit_px: float, cli_id: str) -> None:
        await self._send(self.trade.send_order(symbol=symbol, side="buy" if side == "long" else "sell", order_type="ioc",
                                               size=qty, limit_price=limit_px, cli_ord_id=cli_id))

    async def place_trigger(self, symbol: str, side: str, qty: float, px: float, kind: str) -> str:
        res = await self._send(self.trade.send_order(
            symbol=symbol, side="sell" if side == "long" else "buy", order_type="stp" if kind == "stop" else "take_profit",
            size=qty, stop_price=px, reduce_only=True, trigger_signal="mark"))
        return str(res.get("order_id") or "")

    async def cancel(self, order_id: str) -> None:
        await self._send(self.trade.cancel_order(order_id))

    async def close_market(self, symbol: str, side: str, qty: float) -> None:
        await self._send(self.trade.send_order(symbol=symbol, side="sell" if side == "long" else "buy", order_type="mkt",
                                               size=qty, reduce_only=True))

    async def log_since(self, last_id: int, count: int = 500) -> list[dict]:
        """Kraken's own account log, oldest first: every fill, fee, funding payment and transfer."""
        ep = "/api/history/v3/account-log"
        params = {"from": str(last_id + 1), "sort": "asc", "count": str(count)} if last_id else {"count": str(count)}
        async with ka._fut_lock:
            nonce = ka._next_fut_nonce()
            headers = {"APIKey": self.key, "Nonce": nonce, "Authent": ka.sign_futures(ep, params, nonce, self.secret)}
            try:
                js = await self.f.get_json(ka.FUT_BASE + ep, params=params, headers=headers, retries=0)
            except FetchError as exc:
                raise BrokerError(f"account log unavailable: {exc}") from exc
        out = [e for e in (parse_log(x) for x in js.get("logs") or []) if e["id"] > last_id]
        return sorted(out, key=lambda e: e["id"])


def parse_log(x: dict) -> dict:
    return {
        "id": int(x["id"]), "ts": ka._parse_iso_ts(x.get("date")), "info": x.get("info") or "", "asset": (x.get("asset") or "").lower(),
        "contract": (x.get("contract") or "").upper(), "delta": float(x.get("new_balance") or 0) - float(x.get("old_balance") or 0),
        "new_balance": float(x.get("new_balance") or 0), "realized_pnl": float(x.get("realized_pnl") or 0),
        "fee": float(x.get("fee") or 0) + float(x.get("liquidation_fee") or 0),
        "funding": float(x.get("realized_funding") or 0), "trade_px": float(x.get("trade_price") or 0) or None,
    }


async def pause(seconds: float) -> None:
    await asyncio.sleep(seconds)
