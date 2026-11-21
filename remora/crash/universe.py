"""Kraken Spot xStocks universe discovery, ticker mapping, and spot OHLC/quote fetching."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

import numpy as np

from ..net import Fetcher, safe

KRAKEN_SPOT = "https://api.kraken.com/0/public"

# Known ETF tickers on Kraken xStocks (so we query Nasdaq with assetclass=etf cleanly).
KNOWN_ETFS = {
    "SPY", "QQQ", "VOO", "VTI", "VT", "VUG", "VXUS", "VGK", "IWM", "IJR", "IEMG",
    "SMH", "SOXX", "SOXL", "TQQQ", "XLE", "XOP", "ITA", "GDX", "GLD", "SLV", "PALL",
    "PPLT", "COPX", "URA", "MOO", "DAX", "EWG", "EWQ", "EWU", "EWY", "FEZ", "SCHF",
    "SGOV", "TBLL", "JPST", "JAAA", "FAAA", "FLBL", "FLQM", "FSML", "FGDL", "FDXF",
    "JMKE", "BITX", "BOT", "YLD", "YLDE", "USPX", "KRAQ", "IQM", "STRC",
}

# Leveraged / inverse ETFs carry volatility decay and should be flagged for spot dip-buying.
LEVERAGED_ETFS = {"TQQQ", "SOXL", "BITX", "SOXS", "SQQQ", "SPXL", "UPRO"}

# Bond / cash / money-market / commodity ETFs (defensive ballast, not equity dip-buys).
DEFENSIVE_BALLAST_ETFS = {"SGOV", "TBLL", "JPST", "JAAA", "FAAA", "GLD", "SLV", "PALL", "PPLT", "FGDL"}

# Pre-IPO / non-US-listed tokenized assets (no US Nasdaq fundamentals; use Kraken OHLC + news).
PRE_IPO_OR_FOREIGN = {"SPCX", "SPCE", "SKHY", "OPENAI", "OURA", "MOONSHOT"}

# High-beta structural cohorts specifically relevant to the November 2026 crash dynamics.
HYPERSCALERS = {"MSFT", "AAPL", "GOOGL", "GOOG", "AMZN", "META", "ORCL"}
SEMIS_CORE = {"NVDA", "TSM", "AVGO", "AMD", "MU", "ASML", "AMAT", "LRCX", "KLAC", "ARM", "MRVL", "INTC", "TER", "SMH", "SOXX"}
AI_INFRA_NEOCLOUDS = {"CRWV", "NBIS", "BE", "SMCI", "APLD", "IREN", "OKLO", "SMR", "VRT", "CEG", "ETN", "ANET", "PWR", "GEV", "AAOI", "LITE", "DELL", "PLTR", "ANT"}
CYBERSECURITY = {"CRWD", "PANW", "NET", "ZS", "OKTA", "CSCO"}
CRYPTO_PROXIES = {"MSTR", "COIN", "CRCL", "HOOD", "MARA", "RIOT", "CLSK", "HUT", "CORZ", "WULF", "GLXY", "BTBT", "BTGO", "BMNR", "BITX", "SBET", "DFDV", "TONX"}
DEFENSIVE_LEADERS = {"WMT", "COST", "PG", "KO", "PEP", "MCD", "UNH", "JNJ", "LLY", "ABBV", "MRK", "PFE", "ABT", "TMO", "DHR", "MDT", "AZN", "NVO", "PM", "BRK.B", "BRK/B", "LIN", "TMUS"}

# Curated core liquid universe (~85 flagship stocks & key ETFs) for fast ~40-60s scans.
CORE_UNDERLYINGS = (
    HYPERSCALERS
    | SEMIS_CORE
    | AI_INFRA_NEOCLOUDS
    | CYBERSECURITY
    | DEFENSIVE_LEADERS
    | {
        "SPY", "QQQ", "IWM", "VOO", "VUG", "XLE", "GLD", "SLV", "GDX", "ITA", "URA", "COPX", "EWY",
        "TSLA", "NFLX", "CRM", "ADBE", "IBM", "ACN", "UBER", "APP", "RBLX", "PYPL", "CMCSA", "WBD",
        "JPM", "GS", "BAC", "V", "XOM", "CVX", "BKR", "LNG", "HON", "HIMS", "ASTS", "PL", "GME",
        "MSTR", "COIN", "CRCL", "HOOD", "MARA", "RIOT", "TQQQ", "SOXL",
    }
)


def xstock_to_underlying(base: str) -> str:
    """Convert Kraken xStock base like 'NVDAx', 'BRK.Bx', 'AIR.FRx' to underlying equity ticker."""
    b = (base or "").strip()
    if b.endswith("x") and len(b) > 1:
        b = b[:-1]
    return b.upper()


def underlying_to_nasdaq(ticker: str) -> str:
    """Convert standard ticker like 'BRK.B' to Nasdaq API format 'BRK/B'."""
    t = ticker.strip().upper()
    if t.endswith("X") and len(t) > 2 and t[:-1] in CORE_UNDERLYINGS:
        # Only strip trailing X if explicitly passed as xstock with uppercase X
        pass
    return t.replace(".", "/")


def normalize_user_ticker(raw: str) -> tuple[str, str | None]:
    """Parse user input like 'NVDA', 'NVDAx', 'NVDAx/USD', '$MSFT', 'brk.b', 'brk-b'.

    Returns (underlying_upper, kraken_base_hint_or_None).
    """
    s = (raw or "").strip().lstrip("$")
    if "/" in s:
        s = s.split("/", 1)[0]
    has_x = s.endswith("x") and len(s) > 1
    core = s[:-1] if has_x else s
    if "-" in core and len(core.rsplit("-", 1)[1]) == 1:
        core = core.replace("-", ".")
    if has_x:
        return core.upper(), core.upper() + "x"
    up = core.upper()
    # Handle if user typed NVDAX all-caps for known xStocks
    if up.endswith("X") and len(up) > 2 and up not in KNOWN_ETFS and up[:-1] in (CORE_UNDERLYINGS | KNOWN_ETFS):
        return up[:-1], up[:-1] + "x"
    return up, None


def classify_cohort(underlying: str, is_etf: bool) -> list[str]:
    u = underlying.upper()
    tags: list[str] = []
    if u in HYPERSCALERS:
        tags.append("Hyperscaler")
    if u in SEMIS_CORE:
        tags.append("Semiconductors")
    if u in AI_INFRA_NEOCLOUDS:
        tags.append("AI Infra / Power")
    if u in CYBERSECURITY:
        tags.append("Cybersecurity")
    if u in CRYPTO_PROXIES:
        tags.append("Crypto Proxy")
    if u in DEFENSIVE_LEADERS:
        tags.append("Defensive Blue Chip")
    if u in LEVERAGED_ETFS:
        tags.append("Leveraged ETF")
    elif u in DEFENSIVE_BALLAST_ETFS:
        tags.append("Safe-Haven / Cash ETF")
    elif is_etf:
        tags.append("Index / Sector ETF")
    if u in PRE_IPO_OR_FOREIGN:
        tags.append("Pre-IPO / Non-US")
    return tags


@dataclass
class XStockInstrument:
    pair: str                  # e.g. "NVDAx/USD"
    altname: str               # e.g. "NVDAxUSD"
    base: str                  # e.g. "NVDAx"
    underlying: str            # e.g. "NVDA"
    nasdaq_symbol: str         # e.g. "NVDA" or "BRK/B"
    quote: str = "USD"
    status: str = "unknown"    # online | post_only | cancel_only | convert_only | not_on_kraken
    tradability: str = "spot"  # online_24_7 | spot_market_hours | convert_only | not_on_kraken
    is_etf: bool = False
    is_leveraged: bool = False
    is_pre_ipo: bool = False
    cohorts: list[str] = field(default_factory=list)
    ordermin: float = 0.0
    costmin: float = 0.5
    tick_size: float = 0.01
    # Live Kraken Spot quote
    kraken_last: float | None = None
    kraken_bid: float | None = None
    kraken_ask: float | None = None
    kraken_mid: float | None = None
    kraken_spread_pct: float | None = None
    kraken_vol_24h_usd: float = 0.0
    kraken_trades_24h: int = 0
    kraken_vwap_24h: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _float(x: Any) -> float | None:
    try:
        v = float(x)
        return v if np.isfinite(v) else None
    except (TypeError, ValueError):
        return None


async def fetch_kraken_xstocks(f: Fetcher) -> tuple[list[XStockInstrument], dict[str, dict]]:
    """Fetch all Kraken Spot order-book xStocks pairs + live tickers + full Convert catalog.

    Returns (spot_instruments, convert_catalog_by_underlying).
    """
    ap_res = await safe(
        f.get_json(f"{KRAKEN_SPOT}/AssetPairs", params={"aclass_base": "tokenized_asset", "assetVersion": "1"}, ttl=300),
        {},
        "kraken xstocks pairs",
    )
    tk_res = await safe(
        f.get_json(f"{KRAKEN_SPOT}/Ticker", params={"asset_class": "tokenized_asset"}, ttl=30),
        {},
        "kraken xstocks tickers",
    )
    as_res = await safe(
        f.get_json(f"{KRAKEN_SPOT}/Assets", params={"aclass": "tokenized_asset", "assetVersion": "1"}, ttl=600),
        {},
        "kraken xstocks assets",
    )

    pairs_raw = (ap_res or {}).get("result") or {}
    tickers_raw = (tk_res or {}).get("result") or {}
    assets_raw = (as_res or {}).get("result") or {}

    # Build full Convert-eligible xStocks catalog (deduplicating SPV entries).
    convert_catalog: dict[str, dict] = {}
    for asset_key, meta in assets_raw.items():
        if "SPV" in asset_key or not asset_key.endswith("x"):
            continue
        underlying = xstock_to_underlying(asset_key)
        convert_catalog[underlying] = {
            "base": asset_key,
            "underlying": underlying,
            "status": meta.get("status", "enabled"),
            "tradability": "convert_only",
            "pair": None,
        }

    # Build Spot order-book xStocks instruments.
    seen_bases: set[str] = set()
    spot_insts: list[XStockInstrument] = []
    for pair_key, raw in pairs_raw.items():
        if "SPV" in pair_key:
            continue
        base = raw.get("base") or ""
        if not base.endswith("x") or base in seen_bases:
            continue
        seen_bases.add(base)
        altname = raw.get("altname") or pair_key.replace("/", "")
        underlying = xstock_to_underlying(base)
        status = raw.get("status") or "unknown"
        tradability = "online_24_7" if status == "online" else "spot_market_hours"
        is_etf = underlying in KNOWN_ETFS
        is_lev = underlying in LEVERAGED_ETFS
        is_pre = underlying in PRE_IPO_OR_FOREIGN

        tk = tickers_raw.get(altname) or tickers_raw.get(pair_key) or {}
        ask = _float((tk.get("a") or [None])[0])
        bid = _float((tk.get("b") or [None])[0])
        last = _float((tk.get("c") or [None])[0])
        vol_24h = _float((tk.get("v") or [None, None])[1]) or 0.0
        vwap_24h = _float((tk.get("p") or [None, None])[1])
        trades_24h = int((tk.get("t") or [0, 0])[1] or 0)
        mid = (bid + ask) / 2.0 if (bid and ask and bid > 0 and ask > 0) else (last or vwap_24h)
        spread_pct = ((ask - bid) / mid * 100.0) if (bid and ask and mid and mid > 0) else None
        vol_usd = vol_24h * (vwap_24h or mid or 0.0)

        inst = XStockInstrument(
            pair=pair_key,
            altname=altname,
            base=base,
            underlying=underlying,
            nasdaq_symbol=underlying_to_nasdaq(underlying),
            quote=raw.get("quote") or "USD",
            status=status,
            tradability=tradability,
            is_etf=is_etf,
            is_leveraged=is_lev,
            is_pre_ipo=is_pre,
            cohorts=classify_cohort(underlying, is_etf),
            ordermin=_float(raw.get("ordermin")) or 0.0,
            costmin=_float(raw.get("costmin")) or 0.5,
            tick_size=_float(raw.get("tick_size")) or 0.01,
            kraken_last=last,
            kraken_bid=bid,
            kraken_ask=ask,
            kraken_mid=round(mid, 4) if mid else None,
            kraken_spread_pct=round(spread_pct, 3) if spread_pct is not None else None,
            kraken_vol_24h_usd=round(vol_usd, 2),
            kraken_trades_24h=trades_24h,
            kraken_vwap_24h=vwap_24h,
        )
        spot_insts.append(inst)
        convert_catalog[underlying] = {
            "base": base,
            "underlying": underlying,
            "status": status,
            "tradability": tradability,
            "pair": pair_key,
            "kraken_mid": inst.kraken_mid,
            "kraken_vol_24h_usd": inst.kraken_vol_24h_usd,
        }

    spot_insts.sort(key=lambda x: (0 if x.tradability == "online_24_7" else 1, -x.kraken_vol_24h_usd, x.underlying))
    return spot_insts, convert_catalog


def select_scope(insts: list[XStockInstrument], scope: str) -> list[XStockInstrument]:
    """Select either 'core' (~85 flagship liquid names) or 'all' (every Kraken Spot xStock)."""
    if scope == "all":
        return list(insts)
    chosen = [
        i for i in insts
        if i.underlying in CORE_UNDERLYINGS or i.tradability == "online_24_7" or i.kraken_vol_24h_usd >= 25_000
    ]
    return chosen if len(chosen) >= 20 else list(insts)


async def fetch_kraken_spot_ohlc(f: Fetcher, pair: str, interval: int = 1440) -> dict[str, np.ndarray]:
    """Fetch OHLC bars directly from Kraken Spot for a tokenized asset pair."""
    js = await safe(
        f.get_json(
            f"{KRAKEN_SPOT}/OHLC",
            params={"pair": pair, "interval": interval, "asset_class": "tokenized_asset"},
            ttl=180,
        ),
        {},
        f"kraken spot ohlc {pair}",
    )
    res = (js or {}).get("result") or {}
    rows = None
    for k, v in res.items():
        if k != "last" and isinstance(v, list):
            rows = v
            break
    if not rows:
        return {k: np.array([], dtype=float) for k in ("t", "o", "h", "l", "c", "v")}
    arr = np.array(
        [[float(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[6])] for r in rows],
        dtype=float,
    )
    return {"t": arr[:, 0], "o": arr[:, 1], "h": arr[:, 2], "l": arr[:, 3], "c": arr[:, 4], "v": arr[:, 5]}
