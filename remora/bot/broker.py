"""The two accounts the bot can trade: the real Kraken Futures account and a simulated one.

Both expose the same calls, so the engine cannot tell them apart:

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
import math
import time
from dataclasses import dataclass, field
from typing import Any

from ..net import FetchError, Fetcher
from ..paper import market
from ..paper.engine import liq_price, walk_book
from ..sources import kraken as kraken_fut
from ..sources import kraken_account as ka
from ..sources import kraken_trade as kt
from . import ledger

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


class _Public:
    """Market data shared by both brokers."""

    def __init__(self, f: Fetcher):
        self.f = f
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


class LiveBroker(_Public):
    mode = "live"

    def __init__(self, f: Fetcher, key: str, secret: str):
        super().__init__(f)
        if not key or not secret:
            raise BrokerError("live mode needs Kraken Futures API keys")
        self.read = ka.KrakenFuturesReadClient(f, key, secret)
        self.trade = kt.KrakenFuturesTradeClient(f, key, secret)
        self.key, self.secret = key, secret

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


class PaperBroker(_Public):
    """Simulated account on live prices: entries walk the real order book, triggers fire on the
    real mark price, funding uses Kraken's live hourly rate. State is kept in the ledger's meta."""

    mode = "paper"
    KEY = "paper_account"

    def __init__(self, f: Fetcher, start_eur: float = 200.0):
        super().__init__(f)
        self.a: dict[str, Any] = ledger.get_meta(self.KEY) or {
            "eur": float(start_eur), "usd": 0.0, "positions": {}, "orders": {}, "seq": 0, "log": [], "funded_h": None}

    def _save(self) -> None:
        self.a["log"] = self.a["log"][-3000:]
        ledger.set_meta(self.KEY, self.a)

    def _next(self) -> int:
        self.a["seq"] += 1
        return self.a["seq"]

    def _log(self, info: str, symbol: str, cash: float, *, pnl=0.0, fee=0.0, funding=0.0, px=None) -> None:
        self.a["usd"] += cash
        base = {"ts": time.time(), "info": info, "contract": symbol, "realized_pnl": 0.0, "fee": 0.0, "funding": 0.0, "trade_px": px}
        if info != "funding rate change":
            p = self.a["positions"].get(symbol) or {}
            size = p.get("size", 0.0) * (1 if p.get("side") == "long" else -1)  # signed, like Kraken's log
            self.a["log"].append({**base, "id": self._next(), "asset": symbol.lower(), "delta": 0.0, "new_balance": size})
        self.a["log"].append({**base, "id": self._next(), "asset": "usd", "delta": cash, "new_balance": self.a["usd"],
                              "realized_pnl": pnl, "fee": fee, "funding": funding})

    def _exit(self, symbol: str, px: float, info: str = "futures trade") -> None:
        p = self.a["positions"].pop(symbol)
        sgn = 1 if p["side"] == "long" else -1
        if info == "futures liquidation":
            pnl, fee = -p["size"] * p["entry"] / p["leverage"], 0.0
        else:
            pnl, fee = sgn * p["size"] * (px - p["entry"]), TAKER * p["size"] * px
        self._log(info, symbol, pnl - fee, pnl=pnl, fee=fee, px=px)

    async def _triggers(self, tickers: dict) -> None:
        for sym, p in list(self.a["positions"].items()):
            tk = tickers.get(sym) or {}
            mark = float(tk.get("markPrice") or tk.get("last") or 0)
            if not mark:
                continue
            long = p["side"] == "long"
            out_px = float((tk.get("bid") if long else tk.get("ask")) or mark)
            liq = liq_price(p["side"], p["entry"], p["size"], p["size"] * p["entry"] / p["leverage"], p.get("mm", 0.05))
            if (mark <= liq) if long else (mark >= liq):
                self._exit(sym, liq, "futures liquidation")
                continue
            for o in self.a["orders"].get(sym) or []:
                hit = (mark <= o["stop_px"]) if (o["kind"] == "stop") == long else (mark >= o["stop_px"])
                if hit:
                    self._exit(sym, out_px)
                    self.a["orders"].pop(sym, None)
                    break

    def _funding(self, tickers: dict) -> None:
        hour = int(time.time() // 3600)
        prev = self.a["funded_h"]
        self.a["funded_h"] = hour
        if prev is None or hour <= prev:
            return
        for sym, p in self.a["positions"].items():
            rate = float((tickers.get(sym) or {}).get("fundingRate") or 0)
            amt = -(1 if p["side"] == "long" else -1) * p["size"] * rate * min(hour - prev, 24)
            self._log("funding rate change", sym, amt, funding=amt)

    async def sync(self) -> State:
        try:
            tickers, eurusd = await self.market_data()
        except FetchError as exc:
            raise BrokerError(str(exc)) from exc
        self._funding(tickers)
        await self._triggers(tickers)
        self._save()
        st = State(ts=time.time(), equity_usd=0, margin_used_usd=0, available_usd=0, eurusd=eurusd, tickers=tickers)
        unreal = 0.0
        for sym, p in self.a["positions"].items():
            mark = st.mark(sym) or p["entry"]
            up = (mark - p["entry"]) * p["size"] * (1 if p["side"] == "long" else -1)
            unreal += up
            st.margin_used_usd += p["size"] * mark / p["leverage"]
            st.positions[sym] = {k: p[k] for k in ("side", "size", "entry", "leverage")} | {"upnl_usd": up, "isolated": True}
        st.orders = {s: [dict(o) for o in v] for s, v in self.a["orders"].items() if v}
        st.equity_usd = self.a["eur"] * eurusd + self.a["usd"] + unreal
        st.available_usd = st.equity_usd - st.margin_used_usd
        return st

    async def set_leverage(self, symbol: str, leverage: float) -> None:
        self.a.setdefault("lev", {})[symbol] = float(leverage)

    async def open_ioc(self, symbol: str, side: str, qty: float, limit_px: float, cli_id: str) -> None:
        ob = await self.order_book(symbol)
        levels = [lv for lv in (ob["asks"] if side == "long" else ob["bids"])
                  if (lv[0] <= limit_px if side == "long" else lv[0] >= limit_px)]
        px, filled = walk_book(levels, qty)
        if not px or filled <= 0:
            raise BrokerError("iocWouldNotExecute")
        inst = (await self.instruments()).get(symbol)
        self.a["positions"][symbol] = {"side": side, "size": round(filled, 10), "entry": px, "mm": inst.maint_margin if inst else 0.05,
                                       "leverage": self.a.get("lev", {}).get(symbol, 2.0)}
        fee = TAKER * filled * px
        self._log("futures trade", symbol, -fee, fee=fee, px=px)
        self._save()

    async def place_trigger(self, symbol: str, side: str, qty: float, px: float, kind: str) -> str:
        oid = f"paper-{self._next()}"
        self.a["orders"].setdefault(symbol, []).append({"id": oid, "side": "sell" if side == "long" else "buy", "kind": kind,
                                                        "stop_px": px, "size": qty, "reduce_only": True})
        self._save()
        return oid

    async def cancel(self, order_id: str) -> None:
        self.a["orders"] = {s: [o for o in v if o["id"] != order_id] for s, v in self.a["orders"].items()}
        self._save()

    async def close_market(self, symbol: str, side: str, qty: float) -> None:
        if symbol not in self.a["positions"]:
            raise BrokerError("no position to close")
        ob = await self.order_book(symbol)
        px, _ = walk_book(ob["bids"] if side == "long" else ob["asks"], self.a["positions"][symbol]["size"])
        if not px:
            raise BrokerError("empty order book")
        self._exit(symbol, px)
        self._save()

    async def log_since(self, last_id: int, count: int = 500) -> list[dict]:
        return [e for e in self.a["log"] if e["id"] > last_id][:count]


def round_down(qty: float, step: float) -> float:
    return round(math.floor(qty / step + 1e-9) * step, 10) if step > 0 else qty


async def pause(seconds: float) -> None:
    await asyncio.sleep(seconds)
