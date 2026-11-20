"""Market-wide context: CoinGecko, CMC trending, Fear & Greed, DefiLlama TVL,
Polymarket odds, the macro calendar and US earnings dates."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

from ..net import Fetcher, safe

CG = "https://api.coingecko.com/api/v3"

# Kraken base -> CoinGecko symbol where they differ.
CG_SYMBOL_OVERRIDES = {"LUNA2": "luna", "XBT": "btc"}


async def coingecko_markets(f: Fetcher, pages: int = 4) -> dict[str, dict]:
    """symbol (upper) -> highest market-cap coin with that symbol."""
    out: dict[str, dict] = {}
    for page in range(1, pages + 1):
        rows = await safe(
            f.get_json(
                f"{CG}/coins/markets",
                params={
                    "vs_currency": "usd",
                    "order": "market_cap_desc",
                    "per_page": 250,
                    "page": page,
                    "price_change_percentage": "1h,24h,7d,30d",
                },
                ttl=900,
                retries=4,
            ),
            [],
            f"coingecko page {page}",
        )
        for r in rows or []:
            sym = (r.get("symbol") or "").upper()
            if sym and sym not in out:  # first hit = higher market cap
                out[sym] = r
        if page < pages:
            await asyncio.sleep(1.5)  # free tier is ~10-30 calls/min
    return out


def coingecko_for(markets: dict, base: str) -> dict | None:
    sym = CG_SYMBOL_OVERRIDES.get(base.upper(), base).upper()
    r = markets.get(sym)
    if not r:
        return None
    circ, total = r.get("circulating_supply") or 0, r.get("total_supply") or r.get("max_supply") or 0
    return {
        "id": r.get("id"),
        "name": r.get("name"),
        "rank": r.get("market_cap_rank"),
        "market_cap": r.get("market_cap"),
        "fdv": r.get("fully_diluted_valuation"),
        "volume_24h": r.get("total_volume"),
        "chg_1h": r.get("price_change_percentage_1h_in_currency"),
        "chg_24h": r.get("price_change_percentage_24h_in_currency"),
        "chg_7d": r.get("price_change_percentage_7d_in_currency"),
        "chg_30d": r.get("price_change_percentage_30d_in_currency"),
        "ath_change_pct": r.get("ath_change_percentage"),
        "circulating_ratio": (circ / total) if circ and total else None,
    }


async def trending(f: Fetcher) -> dict[str, dict]:
    """symbol -> {source, rank}. CoinGecko trending searches + CMC most visited."""
    out: dict[str, dict] = {}
    cg = await safe(f.get_json(f"{CG}/search/trending", ttl=900), {})
    for i, c in enumerate((cg or {}).get("coins", [])):
        item = c.get("item", {})
        sym = (item.get("symbol") or "").upper()
        if sym:
            out.setdefault(sym, {"sources": [], "best_rank": i + 1})["sources"].append(f"CoinGecko trending #{i + 1}")
    cmc = await safe(f.get_json("https://api.coinmarketcap.com/data-api/v3/topsearch/rank", ttl=900), {})
    data = (cmc or {}).get("data", {}) or {}
    for key in ("cryptoTopSearchRanks", "cryptoMostVisitedList"):
        for i, c in enumerate(data.get(key) or []):
            sym = (c.get("symbol") or "").upper()
            if sym:
                e = out.setdefault(sym, {"sources": [], "best_rank": i + 1})
                e["sources"].append(f"CMC {'top search' if 'Search' in key else 'most visited'} #{i + 1}")
                e["best_rank"] = min(e["best_rank"], i + 1)
    return out


async def global_stats(f: Fetcher) -> dict:
    g = await safe(f.get_json(f"{CG}/global", ttl=900), {})
    d = (g or {}).get("data", {})
    pct = d.get("market_cap_percentage", {}) or {}
    return {
        "btc_dominance": pct.get("btc"),
        "eth_dominance": pct.get("eth"),
        "total_mcap_change_24h": d.get("market_cap_change_percentage_24h_usd"),
    }


async def fear_greed(f: Fetcher) -> dict:
    d = await safe(f.get_json("https://api.alternative.me/fng/", params={"limit": 30}, ttl=1800), {})
    rows = (d or {}).get("data", [])
    if not rows:
        return {}
    vals = [int(r["value"]) for r in rows]
    return {
        "value": vals[0],
        "label": rows[0].get("value_classification"),
        "avg_7d": sum(vals[:7]) / min(7, len(vals)),
        "avg_30d": sum(vals) / len(vals),
    }


async def defillama(f: Fetcher) -> dict[str, dict]:
    rows = await safe(f.get_json("https://api.llama.fi/protocols", ttl=3600, timeout=40), [])
    out: dict[str, dict] = {}
    for r in rows or []:
        sym = (r.get("symbol") or "").upper()
        tvl = r.get("tvl") or 0
        if not sym or sym == "-" or tvl < 5_000_000:
            continue
        if sym not in out or tvl > out[sym]["tvl"]:
            out[sym] = {
                "protocol": r.get("name"),
                "category": r.get("category"),
                "tvl": tvl,
                "tvl_change_1d": r.get("change_1d"),
                "tvl_change_7d": r.get("change_7d"),
            }
    return out


async def polymarket(f: Fetcher) -> list[dict]:
    """Active crypto + macro prediction markets with implied probabilities."""
    out = []
    for tag in ("crypto", "economy"):
        events = await safe(
            f.get_json(
                "https://gamma-api.polymarket.com/events",
                params={"limit": 60, "active": "true", "closed": "false", "tag_slug": tag,
                        "order": "volume24hr", "ascending": "false"},
                ttl=900,
                timeout=30,
            ),
            [],
        )
        for e in events or []:
            mkts = []
            for m in e.get("markets", []):
                if m.get("closed") or not m.get("active"):
                    continue
                try:
                    prices = json.loads(m.get("outcomePrices") or "[]")
                    outcomes = json.loads(m.get("outcomes") or "[]")
                except (TypeError, ValueError):
                    continue
                if outcomes[:1] == ["Yes"] and prices:
                    p = float(prices[0])
                    if 0.03 <= p <= 0.97:  # skip already-decided strikes
                        mkts.append({"q": m.get("question"), "p_yes": round(p, 3)})
            if mkts:
                out.append({
                    "title": e.get("title"),
                    "tag": tag,
                    "end": e.get("endDate"),
                    "volume_24h": e.get("volume24hr") or 0,
                    "markets": mkts[:8],
                })
    return out


async def macro_calendar(f: Fetcher) -> list[dict]:
    rows = await safe(f.get_json("https://nfs.faireconomy.media/ff_calendar_thisweek.json", ttl=3600), [])
    now = datetime.now(timezone.utc)
    out = []
    for r in rows or []:
        if r.get("impact") != "High" or r.get("country") not in ("USD", "EUR", "CNY", "JPY", "GBP"):
            continue
        try:
            when = datetime.fromisoformat(r["date"]).astimezone(timezone.utc)
        except (KeyError, ValueError):
            continue
        if when < now - timedelta(hours=6):
            continue
        out.append({
            "title": r.get("title"),
            "country": r.get("country"),
            "time": when.isoformat(),
            "hours_from_now": round((when - now).total_seconds() / 3600, 1),
            "forecast": r.get("forecast"),
            "previous": r.get("previous"),
        })
    return sorted(out, key=lambda x: x["time"])


async def earnings(f: Fetcher, tickers: set[str], days: int = 14) -> dict[str, dict]:
    """Next earnings date for the equity underlyings we track."""
    if not tickers:
        return {}
    today = datetime.now(timezone.utc).date()
    dates = [today + timedelta(days=i) for i in range(days)]
    dates = [d for d in dates if d.weekday() < 5]

    async def one(d):
        js = await safe(
            f.get_json("https://api.nasdaq.com/api/calendar/earnings", params={"date": d.isoformat()},
                       headers={"Accept": "application/json"}, ttl=21600),
            {},
        )
        return d, (((js or {}).get("data") or {}).get("rows") or [])

    out: dict[str, dict] = {}
    for d, rows in await asyncio.gather(*(one(d) for d in dates)):
        for r in rows:
            sym = r.get("symbol")
            if sym in tickers and sym not in out:
                out[sym] = {
                    "date": d.isoformat(),
                    "days_away": (d - today).days,
                    "time": (r.get("time") or "").replace("time-", ""),
                    "eps_forecast": r.get("epsForecast"),
                }
    return out
