"""Cross-exchange derivatives positioning (all public, keyless).

Binance USD-M: funding, open-interest history, retail and top-trader long/short
ratios, taker buy/sell ratio. Bybit and Hyperliquid fill gaps for coins Binance
doesn't list.
"""

from __future__ import annotations

import asyncio
import re

from ..net import Fetcher, safe

BINANCE = "https://fapi.binance.com"
BYBIT = "https://api.bybit.com"
HL = "https://api.hyperliquid.xyz/info"

_PREFIX = re.compile(r"^(1000000|100000|10000|1000|1M)(?=[A-Z])")


def _norm(base: str) -> str:
    b = re.sub(r"^k(?=[A-Z])", "", base)  # Hyperliquid quotes kPEPE = 1000 PEPE
    return _PREFIX.sub("", b.upper())


def _alias(base: str) -> str:
    b = base.upper()
    return {"XBT": "BTC", "LUNA2": "LUNA2"}.get(b, b)


def _build_map(symbols: list[str], quote: str) -> dict[str, str]:
    """normalized base -> exchange symbol, preferring an exact (unprefixed) match."""
    out: dict[str, str] = {}
    for s in symbols:
        if not s.endswith(quote):
            continue
        b = s[: -len(quote)]
        n = _norm(b)
        if n not in out or b == n:
            out[n] = s
    return out


async def binance_bulk(f: Fetcher) -> dict:
    prem, intervals, t24 = await asyncio.gather(
        safe(f.get_json(f"{BINANCE}/fapi/v1/premiumIndex", ttl=60), [], "binance premium"),
        safe(f.get_json(f"{BINANCE}/fapi/v1/fundingInfo", ttl=3600), [], "binance fundingInfo"),
        safe(f.get_json(f"{BINANCE}/fapi/v1/ticker/24hr", ttl=60), [], "binance 24hr"),
    )
    iv = {x["symbol"]: float(x.get("fundingIntervalHours") or 8) for x in intervals or []}
    vol = {x["symbol"]: float(x.get("quoteVolume") or 0) for x in t24 or []}
    by_sym = {}
    for p in prem or []:
        s = p.get("symbol", "")
        if not s.endswith("USDT"):
            continue
        hours = iv.get(s, 8.0)
        rate = float(p.get("lastFundingRate") or 0)
        by_sym[s] = {
            "symbol": s,
            "funding_rate": rate,
            "funding_interval_h": hours,
            "funding_hourly": rate / hours if hours else 0.0,
            "mark": float(p.get("markPrice") or 0),
            "index": float(p.get("indexPrice") or 0),
            "quote_volume_24h": vol.get(s, 0.0),
        }
    return {"by_symbol": by_sym, "map": _build_map(list(by_sym), "USDT")}


async def binance_symbol(f: Fetcher, symbol: str) -> dict:
    p = {"symbol": symbol, "period": "1h", "limit": 25}
    oi, gls, tls, taker = await asyncio.gather(
        safe(f.get_json(f"{BINANCE}/futures/data/openInterestHist", params=p, ttl=300), []),
        safe(f.get_json(f"{BINANCE}/futures/data/globalLongShortAccountRatio", params=p, ttl=300), []),
        safe(f.get_json(f"{BINANCE}/futures/data/topLongShortPositionRatio", params=p, ttl=300), []),
        safe(f.get_json(f"{BINANCE}/futures/data/takerlongshortRatio", params=p, ttl=300), []),
    )
    out: dict = {}
    if oi and len(oi) >= 2:
        vals = [float(x["sumOpenInterestValue"]) for x in oi]
        out["oi_usd"] = vals[-1]
        out["oi_change_24h_pct"] = (vals[-1] / vals[0] - 1) * 100 if vals[0] else None
        out["oi_change_4h_pct"] = (vals[-1] / vals[-5] - 1) * 100 if len(vals) >= 5 and vals[-5] else None
    if gls:
        out["ls_ratio_accounts"] = float(gls[-1]["longShortRatio"])
        out["long_accounts_pct"] = float(gls[-1]["longAccount"]) * 100
        out["ls_ratio_accounts_24h_ago"] = float(gls[0]["longShortRatio"])
    if tls:
        out["ls_ratio_top_positions"] = float(tls[-1]["longShortRatio"])
        out["ls_ratio_top_positions_24h_ago"] = float(tls[0]["longShortRatio"])
    if taker:
        r = [float(x["buySellRatio"]) for x in taker]
        out["taker_buy_sell_1h"] = r[-1]
        out["taker_buy_sell_6h"] = sum(r[-6:]) / len(r[-6:])
        out["taker_buy_sell_24h"] = sum(r) / len(r)
    return out


async def bybit_bulk(f: Fetcher) -> dict:
    data = await safe(f.get_json(f"{BYBIT}/v5/market/tickers", params={"category": "linear"}, ttl=60), {})
    rows = ((data or {}).get("result") or {}).get("list") or []
    by_sym = {}
    for r in rows:
        s = r.get("symbol", "")
        if not s.endswith("USDT"):
            continue
        try:
            hours = float(r.get("fundingIntervalHour") or 8)
            rate = float(r.get("fundingRate") or 0)
            by_sym[s] = {
                "symbol": s,
                "funding_rate": rate,
                "funding_interval_h": hours,
                "funding_hourly": rate / hours if hours else 0.0,
                "oi_usd": float(r.get("openInterestValue") or 0),
                "turnover_24h": float(r.get("turnover24h") or 0),
                "change_24h_pct": float(r.get("price24hPcnt") or 0) * 100,
            }
        except (TypeError, ValueError):
            continue
    return {"by_symbol": by_sym, "map": _build_map(list(by_sym), "USDT")}


async def bybit_symbol(f: Fetcher, symbol: str) -> dict:
    data = await safe(
        f.get_json(
            f"{BYBIT}/v5/market/account-ratio",
            params={"category": "linear", "symbol": symbol, "period": "1h", "limit": 24},
            ttl=300,
        ),
        {},
    )
    rows = ((data or {}).get("result") or {}).get("list") or []
    if not rows:
        return {}
    last, first = rows[0], rows[-1]  # Bybit returns newest first
    buy = float(last["buyRatio"])
    return {
        "long_accounts_pct": buy * 100,
        "ls_ratio_accounts": buy / max(1e-9, float(last["sellRatio"])),
        "ls_ratio_accounts_24h_ago": float(first["buyRatio"]) / max(1e-9, float(first["sellRatio"])),
    }


async def hyperliquid_bulk(f: Fetcher) -> dict:
    data = await safe(f.post_json(HL, {"type": "metaAndAssetCtxs"}, ttl=60), None)
    if not data or len(data) < 2:
        return {"by_base": {}}
    universe = data[0].get("universe", [])
    ctxs = data[1]
    by_base = {}
    for meta, ctx in zip(universe, ctxs):
        name = meta.get("name", "")
        try:
            mark = float(ctx.get("markPx") or 0)
            by_base[_norm(name)] = {
                "name": name,
                "funding_hourly": float(ctx.get("funding") or 0),
                "oi_usd": float(ctx.get("openInterest") or 0) * mark,
                "premium": float(ctx.get("premium") or 0),
                "volume_24h": float(ctx.get("dayNtlVlm") or 0),
            }
        except (TypeError, ValueError):
            continue
    return {"by_base": by_base}


class Derivs:
    """Holds bulk snapshots and fetches per-symbol detail on demand."""

    def __init__(self, f: Fetcher):
        self.f = f
        self.binance: dict = {"by_symbol": {}, "map": {}}
        self.bybit: dict = {"by_symbol": {}, "map": {}}
        self.hl: dict = {"by_base": {}}

    async def load(self) -> None:
        self.binance, self.bybit, self.hl = await asyncio.gather(
            safe(binance_bulk(self.f), {"by_symbol": {}, "map": {}}, "binance bulk"),
            safe(bybit_bulk(self.f), {"by_symbol": {}, "map": {}}, "bybit bulk"),
            safe(hyperliquid_bulk(self.f), {"by_base": {}}, "hl bulk"),
        )

    def bulk_for_base(self, base: str) -> dict:
        """Instant in-memory lookup of cross-exchange funding, OI & volume (zero HTTP)."""
        b = _alias(_norm(base))
        out: dict = {"venues": []}
        bsym = self.binance["map"].get(b)
        ysym = self.bybit["map"].get(b)
        if bsym:
            out["binance"] = dict(self.binance["by_symbol"].get(bsym, {}))
            out["venues"].append("binance")
        if ysym:
            out["bybit"] = dict(self.bybit["by_symbol"].get(ysym, {}))
            out["venues"].append("bybit")
        hl = self.hl["by_base"].get(b)
        if hl:
            out["hyperliquid"] = dict(hl)
            out["venues"].append("hyperliquid")
        return out

    async def for_base(self, base: str, *, fetch_detail: bool = True) -> dict:
        b = _alias(_norm(base))
        out = self.bulk_for_base(base)
        if not fetch_detail:
            return out
        bsym = self.binance["map"].get(b)
        ysym = self.bybit["map"].get(b)
        if bsym:
            out["binance"].update(await binance_symbol(self.f, bsym))
        elif ysym:
            out["bybit"].update(await bybit_symbol(self.f, ysym))
        return out
