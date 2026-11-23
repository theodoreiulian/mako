"""Top-down macro & crash regime analyzer: benchmarks, VIX, US Treasury curve,
11 S&P sector ETFs, credit stress, macro catalysts, and crash phase diagnosis."""

from __future__ import annotations

import asyncio
import csv
import io
from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np

from ..analysis import indicators as ind
from ..net import Fetcher, safe
from ..sources import kraken as kraken_fut
from ..sources import market as market_src

NASDAQ_API = "https://api.nasdaq.com/api"
CBOE_VIX_CSV = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"
TREASURY_CSV = (
    "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
    "daily-treasury-rates.csv/{year}/all?type=daily_treasury_yield_curve"
    "&field_tdr_date_value={year}&page&_format=csv"
)

BENCHMARKS = [
    ("SPY", "S&P 500", "etf"),
    ("QQQ", "Nasdaq 100", "etf"),
    ("DIA", "Dow Jones", "etf"),
    ("IWM", "Russell 2000", "etf"),
    ("SMH", "Semiconductors", "etf"),
    ("GLD", "Gold", "etf"),
    ("TLT", "20Y Treasuries", "etf"),
    ("HYG", "High-Yield Credit", "etf"),
]

SECTORS = [
    ("XLK", "Technology"),
    ("XLC", "Communication Services"),
    ("XLY", "Consumer Discretionary"),
    ("XLP", "Consumer Staples"),
    ("XLV", "Health Care"),
    ("XLF", "Financials"),
    ("XLE", "Energy"),
    ("XLI", "Industrials"),
    ("XLB", "Materials"),
    ("XLU", "Utilities"),
    ("XLRE", "Real Estate"),
]

# Maps Nasdaq sector names -> S&P sector ETF symbol for top-down alignment.
SECTOR_NAME_TO_ETF = {
    "Technology": "XLK",
    "Information Technology": "XLK",
    "Telecommunications": "XLC",
    "Communication Services": "XLC",
    "Consumer Discretionary": "XLY",
    "Consumer Cyclical": "XLY",
    "Consumer Staples": "XLP",
    "Consumer Defensive": "XLP",
    "Health Care": "XLV",
    "Healthcare": "XLV",
    "Finance": "XLF",
    "Financials": "XLF",
    "Energy": "XLE",
    "Industrials": "XLI",
    "Basic Materials": "XLB",
    "Materials": "XLB",
    "Utilities": "XLU",
    "Real Estate": "XLRE",
}


def _num(s: Any) -> float | None:
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return float(s) if np.isfinite(s) else None
    t = str(s).strip().replace("$", "").replace(",", "").replace("%", "")
    if not t or t in ("N/A", "--", "-", "nan", "None"):
        return None
    try:
        return float(t)
    except ValueError:
        return None


async def _fetch_etf_history(f: Fetcher, symbol: str, days: int = 380) -> list[dict]:
    """Fetch chronological (oldest -> newest) daily OHLCV rows from Nasdaq for an ETF."""
    frm = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
    js = await safe(
        f.get_json(
            f"{NASDAQ_API}/quote/{symbol}/historical",
            params={"assetclass": "etf", "fromdate": frm, "limit": 300},
            headers={"Accept": "application/json"},
            ttl=600,
        ),
        {},
        f"nasdaq etf hist {symbol}",
    )
    rows = (((js or {}).get("data") or {}).get("tradesTable") or {}).get("rows") or []
    out = []
    for r in reversed(rows):
        c = _num(r.get("close"))
        if c is None:
            continue
        out.append({
            "date": r.get("date", ""),
            "o": _num(r.get("open")) or c,
            "h": _num(r.get("high")) or c,
            "l": _num(r.get("low")) or c,
            "c": c,
            "v": _num(r.get("volume")) or 0.0,
        })
    return out


def _summarize_series(symbol: str, label: str, rows: list[dict]) -> dict | None:
    if len(rows) < 10:
        return None
    closes = np.array([r["c"] for r in rows], dtype=float)
    highs = np.array([r["h"] for r in rows], dtype=float)
    price = float(closes[-1])
    ret = lambda n: round((price / closes[-n - 1] - 1.0) * 100.0, 2) if len(closes) > n else None
    peak = float(np.max(highs))
    dd_peak = round((price / peak - 1.0) * 100.0, 2) if peak > 0 else 0.0
    sma50 = float(np.mean(closes[-50:])) if len(closes) >= 50 else None
    sma200 = float(np.mean(closes[-200:])) if len(closes) >= 200 else None
    rsi14 = ind.last(ind.rsi(closes, 14))
    # MTD return (since last close in previous month)
    mtd = None
    last_date = rows[-1]["date"]
    if "/" in last_date:
        cur_m = last_date.split("/")[0]
        for idx in range(len(rows) - 2, -1, -1):
            if rows[idx]["date"].split("/")[0] != cur_m:
                mtd = round((price / rows[idx]["c"] - 1.0) * 100.0, 2)
                break
    return {
        "symbol": symbol,
        "label": label,
        "date": last_date,
        "price": round(price, 2),
        "ret_1d": ret(1),
        "ret_1w": ret(5),
        "ret_1m": ret(21),
        "ret_mtd": mtd,
        "peak_52w": round(peak, 2),
        "dd_from_peak": dd_peak,
        "vs_sma50": round((price / sma50 - 1.0) * 100.0, 2) if sma50 else None,
        "vs_sma200": round((price / sma200 - 1.0) * 100.0, 2) if sma200 else None,
        "rsi14": round(rsi14, 1) if rsi14 is not None else None,
    }


async def _fetch_vix(f: Fetcher) -> dict:
    txt = await safe(f.get_text(CBOE_VIX_CSV, ttl=600, timeout=20), "", "cboe vix")
    if not txt:
        return {}
    rows = []
    for row in csv.DictReader(io.StringIO(txt)):
        c = _num(row.get("CLOSE"))
        if c is not None:
            rows.append({
                "date": row.get("DATE", ""),
                "o": _num(row.get("OPEN")) or c,
                "h": _num(row.get("HIGH")) or c,
                "l": _num(row.get("LOW")) or c,
                "c": c,
            })
    if not rows:
        return {}
    last = rows[-1]
    prev = rows[-2] if len(rows) >= 2 else last
    tail = np.array([r["c"] for r in rows[-252:]], dtype=float)
    pctile = float(np.mean(tail <= last["c"]) * 100.0) if len(tail) else 50.0
    level = last["c"]
    regime = (
        "capitulation" if level >= 35
        else "stress" if level >= 25
        else "elevated" if level >= 18
        else "calm"
    )
    return {
        "date": last["date"],
        "close": round(level, 2),
        "high": round(last["h"], 2),
        "chg_1d_pct": round((level / prev["c"] - 1.0) * 100.0, 1) if prev["c"] else 0.0,
        "avg_20d": round(float(np.mean(tail[-20:])), 2) if len(tail) >= 20 else round(level, 2),
        "pctile_1y": round(pctile, 0),
        "regime": regime,
    }


async def _fetch_treasury(f: Fetcher) -> dict:
    year = datetime.now(timezone.utc).year
    txt = await safe(f.get_text(TREASURY_CSV.format(year=year), ttl=1800, timeout=20), "", "us treasury")
    if not txt:
        return {}
    rows = list(csv.DictReader(io.StringIO(txt)))
    if not rows:
        return {}
    # Treasury CSV is newest-first.
    cur = rows[0]
    w1 = rows[min(5, len(rows) - 1)]
    m1 = rows[min(21, len(rows) - 1)]
    y2 = _num(cur.get("2 Yr"))
    y10 = _num(cur.get("10 Yr"))
    y30 = _num(cur.get("30 Yr"))
    y10_1w = _num(w1.get("10 Yr"))
    y10_1m = _num(m1.get("10 Yr"))
    return {
        "date": cur.get("Date", ""),
        "y2": y2,
        "y10": y10,
        "y30": y30,
        "spread_2s10s_bps": round((y10 - y2) * 100.0, 0) if (y10 is not None and y2 is not None) else None,
        "y10_chg_1w_bps": round((y10 - y10_1w) * 100.0, 0) if (y10 is not None and y10_1w is not None) else None,
        "y10_chg_1m_bps": round((y10 - y10_1m) * 100.0, 0) if (y10 is not None and y10_1m is not None) else None,
    }


async def _fetch_nasdaq_index(f: Fetcher, sym: str) -> dict | None:
    js = await safe(
        f.get_json(f"{NASDAQ_API}/quote/{sym}/info", params={"assetclass": "index"}, headers={"Accept": "application/json"}, ttl=300),
        {},
        f"nasdaq idx {sym}",
    )
    pd = ((js or {}).get("data") or {}).get("primaryData") or {}
    px = _num(pd.get("lastSalePrice"))
    if px is None:
        return None
    return {
        "symbol": sym,
        "price": px,
        "chg_1d_pct": _num(pd.get("percentageChange")),
    }


def _classify_sector_role(sec: dict, spy_1w: float) -> str:
    w1 = sec.get("ret_1w") or 0.0
    dd = sec.get("dd_from_peak") or 0.0
    rel = w1 - spy_1w
    if w1 <= -9.0 or dd <= -15.0:
        return "Epicenter / Forced Liquidation"
    if rel >= 3.5 or (sec.get("ret_mtd") or -99) > 0:
        return "Defensive Safe Haven"
    if w1 <= -5.5:
        return "Collateral / Sympathy Selloff"
    return "Relative Resilience"


def _diagnose_crash(benchmarks: dict, sectors: list[dict], vix: dict, treasury: dict, credit: dict) -> dict:
    spy = benchmarks.get("SPY") or {}
    qqq = benchmarks.get("QQQ") or {}
    smh = benchmarks.get("SMH") or {}
    spy_1w = spy.get("ret_1w") or 0.0
    spy_dd = spy.get("dd_from_peak") or 0.0
    qqq_dd = qqq.get("dd_from_peak") or 0.0
    smh_dd = smh.get("dd_from_peak") or 0.0
    vix_c = vix.get("close") or 20.0
    y10 = treasury.get("y10") or 4.5
    credit_1w = credit.get("hyg_vs_tlt_1w_pct") or 0.0

    # Composite crash severity 0-100
    sev = 0.0
    sev += np.clip(-spy_1w * 4.5, 0, 30)
    sev += np.clip(-spy_dd * 1.5, 0, 20)
    sev += np.clip((vix_c - 15.0) * 1.3, 0, 28)
    sev += np.clip(-smh_dd * 0.45, 0, 14)
    sev += np.clip(-credit_1w * 2.0, 0, 8)
    severity = int(round(float(np.clip(sev, 0, 100))))

    if vix_c >= 34 and spy_1w <= -6.0:
        phase = "Phase 2: Active Capitulation & Forced Systematic Selling"
        stance = "Staggered Spot Entry (3-Tranche DCA, Keep 20-25% Cash Reserve)"
        cash_reserve_pct = 0.25
        tranche_weights = [0.35, 0.35, 0.30]
    elif vix_c >= 25 or spy_dd <= -10.0:
        phase = "Phase 2: High-Volatility Correction / Valuation Reset"
        stance = "Selective Phased Accumulation in Quality Balance Sheets (Keep 15-20% Cash)"
        cash_reserve_pct = 0.20
        tranche_weights = [0.40, 0.35, 0.25]
    elif spy_dd <= -5.0:
        phase = "Phase 1: Pullback / Consolidation"
        stance = "Measured Dip Accumulation in Dislocated Leaders (Keep 10% Cash)"
        cash_reserve_pct = 0.10
        tranche_weights = [0.50, 0.30, 0.20]
    else:
        phase = "Normal / Post-Bounce Stabilization"
        stance = "Standard Spot Selection"
        cash_reserve_pct = 0.05
        tranche_weights = [0.50, 0.30, 0.20]

    # Credit check: is this a valuation reset or systemic credit crisis?
    hyg_dd = (benchmarks.get("HYG") or {}).get("dd_from_peak") or 0.0
    credit_verdict = (
        "Systemic credit stress — widen cash reserve"
        if hyg_dd <= -7.0
        else "Contained credit spreads — consistent with equity valuation reset, not systemic credit crisis"
    )

    drivers = [
        {
            "title": "Nvidia Governance & SEC Accounting Probe",
            "severity": "critical",
            "impact": "Idiosyncratic epicenter (~-47% from Oct peak). CEO Jensen Huang resigned Nov 12; Reuters reported SEC accounting review Nov 20 despite $115.8B Q3 revenue beat. Separate clean semi/AI sympathy dips from NVDA-specific legal risk.",
        },
        {
            "title": "Anthropic $81.3B IPO & Hyperscaler AI CapEx ROI Squeeze",
            "severity": "high",
            "impact": "Record IPO drained tech liquidity and put $720B+ annual AI capex & debt-funded neocloud losses under the microscope. Favors fortress-balance-sheet hyperscalers & supply-chain bottlenecks over leveraged AI infra.",
        },
        {
            "title": "Hawkish Fed (Chair Kevin Warsh) & Dec 8-9 FOMC",
            "severity": "high",
            "impact": f"10Y Treasury at {y10:.2f}% (near 5% ceiling) with ~91% market odds of a +25 bps Dec hike after sticky CPI. Hold Tranche 3 dry powder for FOMC/CPI volatility.",
        },
        {
            "title": "CTA Systematic Forced Selling Overhang",
            "severity": "high",
            "impact": f"VIX closed {vix_c:.2f} (intraday {vix.get('high', vix_c):.2f}); Goldman Panic Index at 9/10. CTAs already sold ~$57B and models project $28.6B-$80.6B more next week — creating staggered dip-buying air pockets.",
        },
        {
            "title": "Data-Center Permitting Moratoria & Overseas Tax Threat",
            "severity": "medium",
            "impact": "Post-Nov 3 midterm sweep saw 40/41 local data-center ballot curbs plus Trump's Nov 20 threat of a tax on overseas U.S. data centers. Slows greenfield builders while raising scarcity value of existing hyperscaler capacity.",
        },
    ]

    down_sectors = sum(1 for s in sectors if (s.get("ret_1w") or 0) < 0)
    return {
        "severity_score": severity,
        "phase": phase,
        "stance": stance,
        "cash_reserve_pct": cash_reserve_pct,
        "tranche_weights": tranche_weights,
        "credit_verdict": credit_verdict,
        "sectors_down_1w": f"{down_sectors}/{len(sectors)}",
        "drivers": drivers,
        "headline": (
            f"S&P 500 {spy_1w:+.1f}% 1w ({spy_dd:.1f}% off high) · Nasdaq 100 {qqq.get('ret_1w', 0) or 0:+.1f}% 1w "
            f"({qqq_dd:.1f}% off high) · Semis {smh_dd:.1f}% off high · VIX {vix_c:.1f} · 10Y {y10:.2f}%"
        ),
    }


async def analyze_macro(f: Fetcher) -> dict:
    """Gather all top-down crash & macro telemetry in parallel."""
    bm_coros = [_fetch_etf_history(f, sym) for sym, _, _ in BENCHMARKS]
    sec_coros = [_fetch_etf_history(f, sym) for sym, _ in SECTORS]

    res = await asyncio.gather(
        *bm_coros,
        *sec_coros,
        _fetch_vix(f),
        _fetch_treasury(f),
        _fetch_nasdaq_index(f, "SOX"),
        _fetch_nasdaq_index(f, "COMP"),
        safe(asyncio.wait_for(market_src.macro_calendar(f), timeout=4.0), [], "macro cal"),
        safe(asyncio.wait_for(market_src.polymarket(f), timeout=5.0), [], "polymarket"),
    )

    n_bm = len(BENCHMARKS)
    n_sec = len(SECTORS)
    bm_rows = res[:n_bm]
    sec_rows = res[n_bm : n_bm + n_sec]
    vix, treasury, sox, comp, macro_cal, poly = res[n_bm + n_sec :]

    benchmarks: dict[str, dict] = {}
    spy_series: list[dict] = []
    for (sym, lbl, _), rows in zip(BENCHMARKS, bm_rows):
        if sym == "SPY":
            spy_series = rows
        s = _summarize_series(sym, lbl, rows)
        if s:
            benchmarks[sym] = s

    spy_1w = (benchmarks.get("SPY") or {}).get("ret_1w") or 0.0
    sectors: list[dict] = []
    sector_map: dict[str, dict] = {}
    for (sym, lbl), rows in zip(SECTORS, sec_rows):
        s = _summarize_series(sym, lbl, rows)
        if s:
            s["rel_vs_spy_1w"] = round((s["ret_1w"] or 0.0) - spy_1w, 2)
            s["role"] = _classify_sector_role(s, spy_1w)
            sectors.append(s)
            sector_map[sym] = s
    sectors.sort(key=lambda x: x.get("ret_1w") if x.get("ret_1w") is not None else 0.0)

    # Credit pulse (HYG vs TLT)
    hyg = benchmarks.get("HYG") or {}
    tlt = benchmarks.get("TLT") or {}
    credit = {
        "hyg_1w": hyg.get("ret_1w"),
        "tlt_1w": tlt.get("ret_1w"),
        "hyg_dd": hyg.get("dd_from_peak"),
        "hyg_vs_tlt_1w_pct": round((hyg.get("ret_1w") or 0.0) - (tlt.get("ret_1w") or 0.0), 2),
    }

    diagnosis = _diagnose_crash(benchmarks, sectors, vix, treasury, credit)
    econ_poly = [e for e in (poly or []) if e.get("tag") == "economy"][:5]

    return {
        "benchmarks": benchmarks,
        "indices": {"SOX": sox, "COMP": comp},
        "sectors": sectors,
        "sector_map": sector_map,
        "vix": vix,
        "treasury": treasury,
        "credit": credit,
        "diagnosis": diagnosis,
        "macro_events": (macro_cal or [])[:8],
        "polymarket_economy": econ_poly,
        "_spy_closes": np.array([r["c"] for r in spy_series], dtype=float) if spy_series else np.array([], dtype=float),
        "_spy_dates": [r["date"] for r in spy_series],
    }


_PULSE_SYMBOLS = [
    ("PF_XBTUSD", "BTC", "Bitcoin"),
    ("PF_ETHUSD", "ETH", "Ethereum"),
    ("PF_SOLUSD", "SOL", "Solana"),
    ("PF_SPYXUSD", "SPYx", "S&P 500 Perp"),
    ("PF_QQQXUSD", "QQQx", "Nasdaq 100 Perp"),
    ("PF_NVDAXUSD", "NVDAx", "Nvidia Perp"),
    ("PF_XAUUSD", "XAU", "Gold Perp"),
    ("PF_WTIOILUSD", "WTIOIL", "WTI Crude Perp"),
]


def _summarize_perp_pulse(tickers: dict[str, dict]) -> dict:
    """Summarize live Kraken perpetual breadth, funding skew, and key benchmark marks."""
    contracts: dict[str, dict] = {}
    for sym, disp, lbl in _PULSE_SYMBOLS:
        tk = tickers.get(sym)
        if not tk:
            continue
        mark = _num(tk.get("markPrice") or tk.get("last"))
        chg24 = _num(tk.get("change24h"))
        fund_h = _num(tk.get("relativeFundingRate"))
        vol_usd = _num(tk.get("volumeQuote")) or 0.0
        contracts[sym] = {
            "symbol": sym,
            "display": disp,
            "label": lbl,
            "price": round(mark, 4) if mark is not None else None,
            "chg_24h_pct": round(chg24, 2) if chg24 is not None else None,
            "funding_8h_pct": round(fund_h * 8 * 100, 4) if fund_h is not None else None,
            "volume_usd": round(vol_usd, 0),
        }

    chgs: list[float] = []
    funds_8h: list[float] = []
    total_vol = 0.0
    total_oi = 0.0
    total_perps = 0
    for sym, tk in tickers.items():
        if not sym.startswith(("PF_", "PI_")):
            continue
        if any(st in sym for st in ("USDC", "USDT", "DAI", "USDE", "PYUSD", "USDG")):
            continue
        total_perps += 1
        vol = _num(tk.get("volumeQuote")) or 0.0
        mark = _num(tk.get("markPrice") or tk.get("last")) or 0.0
        oi_usd = (_num(tk.get("openInterest")) or 0.0) * mark
        total_vol += vol
        total_oi += oi_usd
        if vol >= 50_000:
            c24 = _num(tk.get("change24h"))
            fh = _num(tk.get("relativeFundingRate"))
            if c24 is not None:
                chgs.append(c24)
            if fh is not None:
                funds_8h.append(fh * 8 * 100)

    n_liq = len(chgs)
    pct_green = round(sum(1 for x in chgs if x > 0) / n_liq * 100.0, 1) if n_liq else 50.0
    pct_neg_fund = round(sum(1 for x in funds_8h if x < 0) / len(funds_8h) * 100.0, 1) if funds_8h else 50.0
    return {
        "contracts": contracts,
        "total_perps": total_perps,
        "liquid_perps": n_liq,
        "pct_green_24h": pct_green,
        "pct_red_24h": round(100.0 - pct_green, 1),
        "median_chg_24h_pct": round(float(np.median(chgs)), 2) if chgs else 0.0,
        "median_funding_8h_pct": round(float(np.median(funds_8h)), 4) if funds_8h else 0.0,
        "pct_negative_funding": pct_neg_fund,
        "total_volume_24h_usd": round(total_vol, 0),
        "total_oi_usd": round(total_oi, 0),
    }


def classify_perp_sub_regime(macro_data: dict, fng: dict, perp_pulse: dict, btc_7d_pct: float | None = None) -> dict:
    """Classify the live crash sub-regime for leveraged perpetual positioning & sizing."""
    diag = macro_data.get("diagnosis") or {}
    bm = macro_data.get("benchmarks") or {}
    vix_c = (macro_data.get("vix") or {}).get("close") or 20.0
    sev = diag.get("severity_score") or 0
    qqq_dd = (bm.get("QQQ") or {}).get("dd_from_peak") or 0.0
    fng_val = fng.get("value") if isinstance(fng, dict) else None

    cts = (perp_pulse or {}).get("contracts") or {}
    spy_24h = (cts.get("PF_SPYXUSD") or {}).get("chg_24h_pct")
    qqq_24h = (cts.get("PF_QQQXUSD") or {}).get("chg_24h_pct")
    btc_24h = (cts.get("PF_XBTUSD") or {}).get("chg_24h_pct")
    spy_24h_v = spy_24h if spy_24h is not None else ((bm.get("SPY") or {}).get("ret_1d") or 0.0)
    qqq_24h_v = qqq_24h if qqq_24h is not None else ((bm.get("QQQ") or {}).get("ret_1d") or 0.0)
    btc_24h_v = btc_24h if btc_24h is not None else 0.0
    btc_7d_v = btc_7d_pct if btc_7d_pct is not None else 0.0

    is_high_crash = sev >= 60 or vix_c >= 28.0 or qqq_dd <= -15.0
    is_live_rebound = qqq_24h_v >= 2.5 or spy_24h_v >= 1.8 or btc_24h_v >= 4.0

    if is_high_crash and is_live_rebound:
        sub = "relief_snapback"
        label = "Phase 2b: Crash Relief Snapback & Short-Squeeze Volatility"
        stance = (
            "Avoid chasing extended +15-30% intraday rips into resistance; favor lagging oversold longs with "
            "negative funding and fade overextended weak/crowded-long dead-cat bounces."
        )
        liq_buffer = 2.0
        vol_lev_factor = 1.0
        short_fade_bonus = True
    elif vix_c >= 32.0 or sev >= 70:
        sub = "active_capitulation"
        label = "Phase 2a: Active Capitulation & Forced De-risking"
        stance = (
            "Respect trend breakdowns on weak/leveraged contracts; scale selectively into capitulated longs "
            "at structural support with negative funding and wide volatility stops."
        )
        liq_buffer = 2.1
        vol_lev_factor = 0.85
        short_fade_bonus = False
    elif (fng_val is not None and fng_val <= 25) or btc_7d_v <= -10.0:
        sub = "crypto_washout"
        label = "Crypto Extreme-Fear Washout"
        stance = (
            "Crypto sentiment washed out while TradFi VIX stays contained; favor BTC/major squeeze longs "
            "on negative funding and fade weak high-FDV altcoin dead-cat bounces."
        )
        liq_buffer = 1.9
        vol_lev_factor = 0.90
        short_fade_bonus = False
    elif vix_c >= 22.0 or sev >= 45:
        sub = "high_vol_correction"
        label = "High-Volatility Correction"
        stance = "Selective long/short perpetual positioning with volatility-scaled leverage and strict stops."
        liq_buffer = 1.8
        vol_lev_factor = 0.95
        short_fade_bonus = False
    else:
        sub = "normal"
        label = "Normal / Post-Bounce Stabilization"
        stance = "Standard two-sided perpetual selection driven by funding carry, technical trend, and catalysts."
        liq_buffer = 1.6
        vol_lev_factor = 1.0
        short_fade_bonus = False

    return {
        "sub_regime": sub,
        "label": label,
        "stance": stance,
        "liq_buffer": liq_buffer,
        "vol_lev_factor": vol_lev_factor,
        "short_fade_bonus": short_fade_bonus,
        "live_spy_24h_pct": round(spy_24h_v, 2),
        "live_qqq_24h_pct": round(qqq_24h_v, 2),
        "live_btc_24h_pct": round(btc_24h_v, 2),
    }


async def analyze_perp_macro(f: Fetcher, kraken_tickers: dict[str, dict] | None = None) -> dict:
    """Gather top-down TradFi crash telemetry + live crypto/perp regime for Kraken Perpetuals."""
    tasks = [
        analyze_macro(f),
        safe(market_src.fear_greed(f), {}, "fear_greed"),
        safe(market_src.global_stats(f), {}, "global_stats"),
    ]
    if kraken_tickers is None:
        tasks.append(safe(kraken_fut.get_tickers(f), {}, "kraken_tickers"))

    res = await asyncio.gather(*tasks)
    base_macro = res[0]
    fng = res[1] or {}
    gstats = res[2] or {}
    tks = kraken_tickers if kraken_tickers is not None else (res[3] or {})

    pulse = _summarize_perp_pulse(tks)
    regime = classify_perp_sub_regime(base_macro, fng, pulse)

    out = dict(base_macro)
    out["fng"] = fng
    out["global_crypto"] = gstats
    out["perp_pulse"] = pulse
    out["perp_regime"] = regime
    return out
