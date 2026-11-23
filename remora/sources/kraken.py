"""Kraken Futures public API: instruments, tickers, candles, EUR/USD."""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field

import numpy as np

from ..net import Fetcher

FUT = "https://futures.kraken.com"

CATEGORY_CLASS = {
    "xStocks": "stock",
    "Equities": "stock",
    "Commodities": "commodity",
    "Forex": "forex",
    "Indices": "index",
    "Pre-IPO": "pre_ipo",
    "Stablecoin": "stablecoin",
}

# Plain-English names for non-crypto bases, used for news search. Anything missing
# falls back to the instrument description or the ticker itself.
TRADFI_NAMES = {
    "AAPLX": "Apple",
    "AMZNX": "Amazon",
    "COINX": "Coinbase",
    "CRCLX": "Circle Internet",
    "GLDX": "gold price",
    "GOOGLX": "Alphabet Google",
    "HOODX": "Robinhood",
    "METAX": "Meta Platforms",
    "MSTRX": "Strategy MicroStrategy",
    "NVDAX": "Nvidia",
    "QQQX": "Nasdaq 100",
    "SPYX": "S&P 500",
    "TSLAX": "Tesla",
    "SPCXX": "SpaceX",
    "OPENAIX": "OpenAI",
    "ANTX": "Anthropic",
    "OURAX": "Oura",
    "MOONSHOTX": "Moonshot AI",
    "AMD": "AMD",
    "INTC": "Intel",
    "MRVL": "Marvell",
    "MU": "Micron",
    "NBIS": "Nebius",
    "PLTR": "Palantir",
    "SAMSUNG": "Samsung Electronics",
    "SKHY": "SK Hynix",
    "SNDK": "Sandisk",
    "SOXL": "semiconductor stocks",
    "SOXS": "semiconductor stocks",
    "EWY": "South Korea stocks KOSPI",
    "EWZ": "Brazil stocks Bovespa",
    "US100": "Nasdaq 100",
    "XAU": "gold price",
    "XAG": "silver price",
    "XCU": "copper price",
    "WTIOIL": "WTI crude oil",
    "BRENTOIL": "Brent crude oil",
    "NATGAS": "natural gas price",
    "EUR": "EUR/USD euro dollar",
    "GBP": "GBP/USD pound",
    "CHF": "Swiss franc USD/CHF",
    "PAXG": "gold price",
    "XAUT": "gold price",
}

# Equity tickers for the underlying (used for the earnings calendar & Nasdaq lookups).
EQUITY_TICKERS = {
    "AAPLX": "AAPL", "AMZNX": "AMZN", "ANTX": "ANT", "COINX": "COIN", "CRCLX": "CRCL",
    "EWY": "EWY", "EWZ": "EWZ", "GLDX": "GLD", "GOOGLX": "GOOGL", "HOODX": "HOOD",
    "METAX": "META", "MSTRX": "MSTR", "NVDAX": "NVDA", "QQQX": "QQQ", "SPYX": "SPY",
    "TSLAX": "TSLA", "AMD": "AMD", "INTC": "INTC", "MRVL": "MRVL", "MU": "MU",
    "NBIS": "NBIS", "PLTR": "PLTR", "SNDK": "SNDK", "SOXL": "SOXL", "SOXS": "SOXS",
}

FIAT_STABLECOIN_BASES = {"USDC", "USDT", "DAI", "USDE", "PYUSD", "USDG", "RLUSD", "EURC"}
GOLD_TOKEN_BASES = {"PAXG", "XAUT"}
INVERSE_ETF_BASES = {"SOXS", "SQQQ"}
LEVERAGED_PERP_BASES = {"SOXL", "SOXS"}


@dataclass
class Instrument:
    symbol: str
    base: str
    category: str
    asset_class: str
    description: str
    name_hint: str
    max_leverage: float
    initial_margin: float
    maint_margin: float
    min_qty: float
    tick_size: float
    region_ok: bool
    platforms: list[str] = field(default_factory=list)
    opening_date: str = ""
    max_position: float | None = None
    equity_ticker: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def _margin_tier(raw: dict, region: str) -> tuple[float, float]:
    tiers = None
    if region == "eu":
        tiers = (raw.get("marginSchedules") or {}).get("europa", {}).get("retail")
    if not tiers:
        tiers = raw.get("retailMarginLevels") or raw.get("marginLevels") or []
    if not tiers:
        return 0.1, 0.05
    t0 = sorted(tiers, key=lambda t: t.get("numNonContractUnits", 0))[0]
    return float(t0.get("initialMargin", 0.1)), float(t0.get("maintenanceMargin", 0.05))


def parse_instrument(raw: dict, region: str) -> Instrument:
    base = raw.get("base") or raw["symbol"][3:].replace("USD", "")
    category = raw.get("category") or "Other"
    asset_class = CATEGORY_CLASS.get(category, "crypto")
    if raw.get("tradfi") and asset_class == "crypto":
        asset_class = "forex"
    im, mm = _margin_tier(raw, region)
    prec = raw.get("contractValueTradePrecision", 0) or 0
    desc = (raw.get("description") or "").replace("24/7 Pyth Index", "").replace("Perpetual", "").strip()
    up = base.upper()
    name_hint = TRADFI_NAMES.get(up) or desc or base
    platforms = raw.get("platformsPermitted") or []
    if region == "eu":
        region_ok = "europa" in platforms
    else:
        region_ok = True
    return Instrument(
        symbol=raw["symbol"],
        base=base,
        category=category,
        asset_class=asset_class,
        description=desc,
        name_hint=name_hint,
        max_leverage=round(1 / im, 2) if im > 0 else 10.0,
        initial_margin=im,
        maint_margin=mm,
        min_qty=10 ** (-prec),
        tick_size=float(raw.get("tickSize") or 0.0001),
        region_ok=region_ok and not raw.get("suspended") and not raw.get("postOnly"),
        platforms=platforms,
        opening_date=raw.get("openingDate") or "",
        max_position=raw.get("maxPositionSize"),
        equity_ticker=EQUITY_TICKERS.get(up),
    )


async def get_perpetuals(f: Fetcher, region: str) -> tuple[list[Instrument], list[dict]]:
    """Every tradeable perpetual. Returns (instruments, skipped) so coverage is auditable."""
    data = await f.get_json(f"{FUT}/derivatives/api/v3/instruments", ttl=300)
    out, skipped = [], []
    for raw in data.get("instruments", []):
        sym = raw.get("symbol", "")
        # PF_ = multi-collateral perps, PI_ = inverse perps. FF_/FI_ have an expiry: not perps.
        if not sym.startswith(("PF_", "PI_")):
            continue
        if raw.get("lastTradingTime") or raw.get("isExpired"):
            skipped.append({"symbol": sym, "reason": "has expiry"})
            continue
        if not raw.get("tradeable", True):
            skipped.append({"symbol": sym, "reason": "not tradeable"})
            continue
        out.append(parse_instrument(raw, region))
    out.sort(key=lambda i: i.symbol)
    return out, skipped


async def get_tickers(f: Fetcher) -> dict[str, dict]:
    data = await f.get_json(f"{FUT}/derivatives/api/v3/tickers", ttl=20)
    return {t["symbol"]: t for t in data.get("tickers", []) if "symbol" in t}


RES_SECONDS = {"15m": 900, "1h": 3600, "4h": 14400, "1d": 86400}


async def get_candles(f: Fetcher, symbol: str, res: str, bars: int) -> dict[str, np.ndarray]:
    """Up to `bars` most recent candles (Kraken caps one request at 2000)."""
    now = int(time.time())
    bars = min(bars, 2000)
    frm = now - RES_SECONDS[res] * bars
    data = await f.get_json(
        f"{FUT}/api/charts/v1/trade/{symbol}/{res}", params={"from": frm, "to": now}, ttl=120
    )
    rows = data.get("candles", [])
    if not rows:
        return {k: np.array([]) for k in ("t", "o", "h", "l", "c", "v")}
    arr = np.array(
        [[r["time"] / 1000, r["open"], r["high"], r["low"], r["close"], r["volume"]] for r in rows],
        dtype=float,
    )
    return {"t": arr[:, 0], "o": arr[:, 1], "h": arr[:, 2], "l": arr[:, 3], "c": arr[:, 4], "v": arr[:, 5]}


def closed_bars(candles: dict[str, dict], now: float) -> dict[str, dict]:
    """Drop the candle that is still forming, so live signals use the same closed bars
    the setup statistics (and the historical replay) were computed on."""
    out = {}
    for tf, k in candles.items():
        n = len(k.get("t", []))
        if n and k["t"][-1] + RES_SECONDS.get(tf, 0) > now:
            k = {f: v[:-1] for f, v in k.items()}
        out[tf] = k
    return out


async def get_eurusd(f: Fetcher) -> float:
    data = await f.get_json("https://api.kraken.com/0/public/Ticker", params={"pair": "EURUSD"}, ttl=300)
    res = data.get("result", {})
    for v in res.values():
        return float(v["c"][0])
    raise ValueError("no EURUSD")
