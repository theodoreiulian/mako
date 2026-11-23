"""Crash-tailored 7-pillar quantitative, positioning, technical, fundamental, and
empirical scoring + dual-side (LONG & SHORT) bracket sizing and correlation-guarded
portfolio construction for every Kraken perpetual contract.
"""

from __future__ import annotations

import math
import re
from types import SimpleNamespace
from typing import Any

import numpy as np

from .. import model
from ..analysis import calibration as cal_mod
from ..analysis import edge as edge_mod
from ..analysis import indicators as ind
from ..analysis import risk, sentiment, setups, technical
from ..config import Settings
from ..sources import kraken as kraken_fut
from . import scoring as spot_scoring

PERP_PILLAR_WEIGHTS = {
    "dislocation": 0.18,
    "positioning": 0.18,
    "technical": 0.18,
    "fundamentals": 0.16,
    "empirical": 0.12,
    "catalysts": 0.10,
    "execution": 0.08,
}

PERP_TIER_ORDER = {"strong_trade": 0, "tactical_trade": 1, "watch": 2, "no_edge": 3}

_CEO_RETURN_RE = re.compile(r"\b(return\w*\s+as\s+ceo|reinstat\w*.*ceo|back\s+as\s+ceo|resumes?\s+ceo)\b", re.I)

_CRYPTO_BEAR_PATTERNS: list[tuple[str, re.Pattern, float]] = [
    ("Hack / Exploit", re.compile(r"\b(hack(ed)?|exploit(ed)?|drain(ed)?|breach|stolen|attacker)\b", re.I), 28.0),
    ("Delisting / Trading Halt", re.compile(r"\b(delist(ing|s|ed)?|halt(s|ed)?\s+trading|suspend(s|ed)?\s+trading)\b", re.I), 26.0),
    ("Token Unlock / Supply Shock", re.compile(r"\b(token\s+unlock|cliff\s+unlock|massive\s+unlock|vesting\s+unlock)\b", re.I), 12.0),
    ("Regulatory / Legal Action", re.compile(r"\b(sec\s+(lawsuit|su|charge|probe|investigat)|doj\s+probe|cftc|sanction|indict)\b", re.I), 14.0),
    ("Insolvency / Bankruptcy", re.compile(r"\b(bankrupt|insolven|chapter\s+11|defaulted)\b", re.I), 28.0),
]

_CRYPTO_BULL_PATTERNS: list[tuple[str, re.Pattern, float]] = [
    ("ETF / Institutional Flow", re.compile(r"\b(etf\s+(approv|filing|inflow|launch)|spot\s+etf|institutional\s+inflow)\b", re.I), 10.0),
    ("Major Listing / Upgrade", re.compile(r"\b(mainnet\s+launch|major\s+upgrade|will\s+list|new\s+listing|buyback|token\s+burn)\b", re.I), 7.0),
    ("Strategic Partnership / Adoption", re.compile(r"\b(strategic\s+partner|partners?\s+with|treasury\s+adoption)\b", re.I), 6.0),
]


def effective_asset_class(inst: dict | Any) -> str:
    """Resolve asset class cleanly, separating gold tokens (PAXG/XAUT) from fiat stablecoins."""
    base = (inst.get("base") if isinstance(inst, dict) else getattr(inst, "base", "")) or ""
    ac = (inst.get("asset_class") if isinstance(inst, dict) else getattr(inst, "asset_class", "")) or "crypto"
    up = base.upper()
    if up in kraken_fut.GOLD_TOKEN_BASES:
        return "commodity"
    if up in kraken_fut.FIAT_STABLECOIN_BASES or (ac == "stablecoin" and up not in kraken_fut.GOLD_TOKEN_BASES):
        return "fiat_stablecoin"
    return ac


def perp_group_name(inst: dict | Any) -> str:
    """Human-readable market group for UI dispersion tiles and filtering."""
    eac = effective_asset_class(inst)
    cat = (inst.get("category") if isinstance(inst, dict) else getattr(inst, "category", "")) or ""
    if eac in ("stock", "index"):
        return "Stocks & Index"
    if eac == "commodity":
        return "Commodities"
    if eac in ("forex", "pre_ipo", "fiat_stablecoin"):
        return "FX & Pre-IPO"
    if cat in ("Layer 1", "Layer 2"):
        return "Crypto L1 / L2"
    if cat in ("DeFi", "DEX", "Real-world assets"):
        return "DeFi & RWA"
    if cat in ("AI", "DePIN", "Infrastructure"):
        return "AI & Infra"
    if cat in ("Meme", "Community", "Gaming"):
        return "Meme & Gaming"
    return "Other Crypto"


def _inst_ns(inst: dict | Any) -> Any:
    if isinstance(inst, dict):
        return SimpleNamespace(**inst)
    return inst


def _float(x: Any) -> float | None:
    try:
        v = float(x)
        return v if np.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _clip(x: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return float(np.clip(x, lo, hi))


def compute_perp_crash_metrics(
    candles: dict[str, dict],
    tk: dict,
    inst: dict,
    bench_1d_closes: np.ndarray | None = None,
) -> dict:
    """Compute crash-focused multi-timeframe metrics, rebound stretch, volatility shock, and S/R levels."""
    k1d = candles.get("1d") or {}
    k4h = candles.get("4h") or {}
    k1h = candles.get("1h") or {}
    c1d = k1d.get("c") if len(k1d.get("c", [])) else np.array([], dtype=float)
    h1d = k1d.get("h") if len(k1d.get("h", [])) else np.array([], dtype=float)
    l1d = k1d.get("l") if len(k1d.get("l", [])) else np.array([], dtype=float)
    v1d = k1d.get("v") if len(k1d.get("v", [])) else np.array([], dtype=float)

    c4h = k4h.get("c") if len(k4h.get("c", [])) else np.array([], dtype=float)
    h4h = k4h.get("h") if len(k4h.get("h", [])) else np.array([], dtype=float)
    l4h = k4h.get("l") if len(k4h.get("l", [])) else np.array([], dtype=float)
    v4h = k4h.get("v") if len(k4h.get("v", [])) else np.array([], dtype=float)

    c1h = k1h.get("c") if len(k1h.get("c", [])) else np.array([], dtype=float)

    live_px = _float(tk.get("price"))
    if not live_px:
        live_px = float(c4h[-1]) if len(c4h) else (float(c1d[-1]) if len(c1d) else None)
    if not live_px or live_px <= 0:
        return {"ok": False}

    # Returns over multiple crash/rebound horizons
    ret_24h = _float(tk.get("change24h"))
    if ret_24h is None:
        if len(c1h) > 24:
            ret_24h = round((live_px / float(c1h[-25]) - 1.0) * 100.0, 2)
        elif len(c4h) > 6:
            ret_24h = round((live_px / float(c4h[-7]) - 1.0) * 100.0, 2)
        elif len(c1d) > 1:
            ret_24h = round((live_px / float(c1d[-2]) - 1.0) * 100.0, 2)

    ret_4h = round((live_px / float(c4h[-2]) - 1.0) * 100.0, 2) if len(c4h) >= 2 else None

    def d_ret(days: int) -> float | None:
        if len(c1d) > days and c1d[-days - 1] > 0:
            return round((live_px / float(c1d[-days - 1]) - 1.0) * 100.0, 2)
        bars_4h = days * 6
        if len(c4h) > bars_4h and c4h[-bars_4h - 1] > 0:
            return round((live_px / float(c4h[-bars_4h - 1]) - 1.0) * 100.0, 2)
        return None

    ret_3d = d_ret(3)
    ret_7d = d_ret(7)
    ret_14d = d_ret(14)
    ret_30d = d_ret(30)
    ret_90d = d_ret(90)

    # Peak drawdowns & bounce-from-lows
    peak_high = float(np.max(h1d[-200:])) if len(h1d) >= 5 else (float(np.max(h4h)) if len(h4h) else live_px)
    low_range = float(np.min(l1d[-200:])) if len(l1d) >= 5 else (float(np.min(l4h)) if len(l4h) else live_px)
    peak_30d = float(np.max(h1d[-min(30, len(h1d)):])) if len(h1d) >= 3 else peak_high
    low_7d = float(np.min(l4h[-min(42, len(l4h)):])) if len(l4h) >= 6 else (
        float(np.min(l1d[-min(7, len(l1d)):])) if len(l1d) >= 2 else live_px
    )
    high_14d = float(np.max(h4h[-min(84, len(h4h)):])) if len(h4h) >= 6 else (
        float(np.max(h1d[-min(14, len(h1d)):])) if len(h1d) >= 3 else peak_high
    )
    low_14d = float(np.min(l4h[-min(84, len(h4h)):])) if len(h4h) >= 6 else (
        float(np.min(l1d[-min(14, len(l1d)):])) if len(l1d) >= 3 else low_range
    )

    dd_from_peak = round((live_px / peak_high - 1.0) * 100.0, 2) if peak_high > 0 else 0.0
    dd_30d = round((live_px / peak_30d - 1.0) * 100.0, 2) if peak_30d > 0 else 0.0
    rebound_from_low_7d = round((live_px / low_7d - 1.0) * 100.0, 2) if low_7d > 0 else 0.0
    pos_in_range = round((live_px - low_range) / (peak_high - low_range) * 100.0, 1) if peak_high > low_range else 50.0
    crash_retrace_pct = (
        round((live_px - low_14d) / (high_14d - low_14d) * 100.0, 1)
        if high_14d > low_14d
        else 50.0
    )

    # Volatility & Z-scores
    rets_1d = np.diff(np.log(c1d[-min(65, len(c1d)):])) if len(c1d) >= 15 else np.array([])
    daily_vol = float(np.std(rets_1d)) if len(rets_1d) >= 10 else None
    if daily_vol is None and len(c4h) >= 36:
        r4 = np.diff(np.log(c4h[-min(180, len(c4h)):]))
        daily_vol = float(np.std(r4)) * math.sqrt(6.0)
    daily_vol = daily_vol if (daily_vol and daily_vol > 1e-5) else 0.03

    ann_vol_30d = round(daily_vol * math.sqrt(365.0) * 100.0, 1)
    ann_vol_14d = ann_vol_30d
    if len(c1d) >= 15:
        r14 = np.diff(np.log(c1d[-15:]))
        ann_vol_14d = round(float(np.std(r14)) * math.sqrt(365.0) * 100.0, 1)
    elif len(c4h) >= 48:
        r14 = np.diff(np.log(c4h[-48:]))
        ann_vol_14d = round(float(np.std(r14)) * math.sqrt(6.0 * 365.0) * 100.0, 1)
    vol_expansion_ratio = round(ann_vol_14d / max(5.0, ann_vol_30d), 2)

    ret_5d = d_ret(5)
    z_5d = round((ret_5d / 100.0) / (daily_vol * math.sqrt(5.0)), 2) if ret_5d is not None else None
    z_24h = round((ret_24h / 100.0) / daily_vol, 2) if ret_24h is not None else None

    # RSI, ATR, SMAs, BB, Volume spikes
    rsi_1d = ind.last(ind.rsi(c1d, 14)) if len(c1d) >= 16 else None
    rsi2_1d = ind.last(ind.rsi(c1d, 2)) if len(c1d) >= 5 else None
    rsi_4h = ind.last(ind.rsi(c4h, 14)) if len(c4h) >= 16 else None
    rsi_1h = ind.last(ind.rsi(c1h, 14)) if len(c1h) >= 16 else None

    atr_4h = ind.last(ind.atr(h4h, l4h, c4h, 14)) if len(c4h) >= 16 else (
        float(np.mean(h4h - l4h)) if len(c4h) >= 3 else None
    )
    atr_1d = ind.last(ind.atr(h1d, l1d, c1d, 14)) if len(c1d) >= 16 else (
        float(np.mean(h1d - l1d)) if len(c1d) >= 3 else None
    )
    if atr_4h is None and atr_1d is not None:
        atr_4h = atr_1d / 2.2
    if atr_1d is None and atr_4h is not None:
        atr_1d = atr_4h * 2.2

    atr_4h_pct = round(atr_4h / live_px * 100.0, 2) if (atr_4h and live_px > 0) else None
    atr_1d_pct = round(atr_1d / live_px * 100.0, 2) if (atr_1d and live_px > 0) else None

    ema20_4h = ind.last(ind.ema(c4h, 20)) if len(c4h) >= 20 else None
    vs_ema20_4h_atr = (
        round((live_px - ema20_4h) / atr_4h, 2)
        if (ema20_4h is not None and atr_4h and atr_4h > 0)
        else None
    )
    sma50_1d = float(np.mean(c1d[-50:])) if len(c1d) >= 50 else None
    sma200_1d = float(np.mean(c1d[-200:])) if len(c1d) >= 200 else None
    vs_sma50_1d_pct = round((live_px / sma50_1d - 1.0) * 100.0, 2) if sma50_1d else None
    vs_sma200_1d_pct = round((live_px / sma200_1d - 1.0) * 100.0, 2) if sma200_1d else None

    bb_pos_4h = None
    if len(c4h) >= 20:
        _, up, lo = ind.bollinger(c4h, 20, 2.0)
        ul, ll = ind.last(up), ind.last(lo)
        if ul is not None and ll is not None and ul > ll:
            bb_pos_4h = round((live_px - ll) / (ul - ll), 2)

    vol_ratio_4h = None
    if len(v4h) >= 21 and np.mean(v4h[-21:-1]) > 0:
        vol_ratio_4h = round(float(v4h[-1] / np.mean(v4h[-21:-1])), 2)
    vol_ratio_1d = None
    if len(v1d) >= 21 and np.mean(v1d[-21:-1]) > 0:
        vol_ratio_1d = round(float(v1d[-1] / np.mean(v1d[-21:-1])), 2)

    # Relative performance vs BTC (crypto) or SPY (equity/index)
    beta_bench = rel_7d_bench = rel_24h_bench = None
    if bench_1d_closes is not None and len(bench_1d_closes) >= 20 and len(c1d) >= 20:
        b7 = (float(bench_1d_closes[-1]) / float(bench_1d_closes[-8]) - 1.0) * 100.0 if len(bench_1d_closes) > 7 else None
        b1 = (float(bench_1d_closes[-1]) / float(bench_1d_closes[-2]) - 1.0) * 100.0 if len(bench_1d_closes) > 1 else None
        if ret_7d is not None and b7 is not None:
            rel_7d_bench = round(ret_7d - b7, 2)
        if ret_24h is not None and b1 is not None:
            rel_24h_bench = round(ret_24h - b1, 2)
        m = min(len(bench_1d_closes), len(c1d), 90)
        rs = np.diff(np.log(c1d[-m:]))
        rm = np.diff(np.log(bench_1d_closes[-m:]))
        vm = float(np.var(rm))
        if vm > 1e-10:
            beta_bench = round(float(np.cov(rs, rm)[0, 1] / vm), 2)

    # Structural support & resistance
    sup, res = [], []
    for k, left in ((k4h, 4), (k1d, 3)):
        if len(k.get("c", [])) >= 20:
            hs, ls = ind.swing_points(k["h"], k["l"], left, left)
            sup += [float(k["l"][i]) for i in ls if k["l"][i] < live_px * 0.995]
            res += [float(k["h"][i]) for i in hs if k["h"][i] > live_px * 1.005]
    for lv in (ema20_4h, sma50_1d, sma200_1d, low_7d):
        if lv and lv < live_px * 0.995:
            sup.append(lv)
        elif lv and lv > live_px * 1.005:
            res.append(lv)
    sup = sorted(set(sup), reverse=True)[:5]
    res = sorted(set(res))[:5]

    return {
        "ok": True,
        "price": live_px,
        "ret_4h": ret_4h,
        "ret_24h": round(ret_24h, 2) if ret_24h is not None else None,
        "ret_3d": ret_3d,
        "ret_5d": ret_5d,
        "ret_7d": ret_7d,
        "ret_14d": ret_14d,
        "ret_30d": ret_30d,
        "ret_90d": ret_90d,
        "peak_high": peak_high,
        "low_range": low_range,
        "low_7d": low_7d,
        "high_14d": high_14d,
        "low_14d": low_14d,
        "dd_from_peak": dd_from_peak,
        "dd_30d": dd_30d,
        "rebound_from_low_7d_pct": rebound_from_low_7d,
        "crash_retrace_pct": crash_retrace_pct,
        "pos_in_range": pos_in_range,
        "z_5d": z_5d,
        "z_24h": z_24h,
        "rsi_1d": round(rsi_1d, 1) if rsi_1d is not None else None,
        "rsi2_1d": round(rsi2_1d, 1) if rsi2_1d is not None else None,
        "rsi_4h": round(rsi_4h, 1) if rsi_4h is not None else None,
        "rsi_1h": round(rsi_1h, 1) if rsi_1h is not None else None,
        "atr_4h": atr_4h,
        "atr_4h_pct": atr_4h_pct,
        "atr_1d": atr_1d,
        "atr_1d_pct": atr_1d_pct,
        "ann_vol_14d": ann_vol_14d,
        "ann_vol_30d": ann_vol_30d,
        "vol_expansion_ratio": vol_expansion_ratio,
        "vs_ema20_4h_atr": vs_ema20_4h_atr,
        "vs_sma50_1d_pct": vs_sma50_1d_pct,
        "vs_sma200_1d_pct": vs_sma200_1d_pct,
        "bb_pos_4h": bb_pos_4h,
        "vol_ratio_4h": vol_ratio_4h,
        "vol_ratio_1d": vol_ratio_1d,
        "beta_bench": beta_bench,
        "rel_7d_bench": rel_7d_bench,
        "rel_24h_bench": rel_24h_bench,
        "support": sup,
        "resistance": res,
    }


def backtest_crash_perp(candles: dict[str, dict], cost_frac: float) -> dict:
    """Vectorized 4h crash-regime setup backtest for both LONG and SHORT strategies."""
    k = candles.get("4h")
    if not k or len(k.get("c", [])) < 90:
        return {}
    c, h, l, v = k["c"], k["h"], k["l"], k["v"]
    n = len(c)
    e20 = ind.ema(c, 20)
    e50 = ind.ema(c, 50)
    e200 = ind.ema(c, 200)
    if np.isnan(e200).all():
        e200 = ind.ema(c, min(100, max(35, n // 2)))
    rsi = ind.rsi(c, 14)
    adx, _, _ = ind.adx(h, l, c, 14)
    atr = ind.atr(h, l, c, 14)
    vavg = ind.sma(v, 20)
    rel_vol = np.divide(v, vavg, out=np.zeros(n), where=vavg > 0)
    dc_lo = setups._shift(ind.rolling_min(l, 20), 1)
    z = np.divide(c - e20, atr, out=np.zeros(n), where=atr > 0)
    valid = ~np.isnan(atr) & (atr > 0)

    with np.errstate(invalid="ignore"):
        specs = [
            ("capitulation_bounce", "long", 2.0, 5.0, 30, (rsi <= 32.0) & (z <= -1.6)),
            ("relief_fade", "short", 2.0, 5.0, 20, (c < e50) & (e50 < e200) & (rsi >= 56.0) & (z >= 0.8)),
            ("breakdown_short", "short", 2.0, 5.0, 30, (c < dc_lo) & (c < e50) & (adx >= 20.0) & (rel_vol >= 1.2)),
            ("strength_long", "long", 2.0, 5.0, 30, (c > e50) & (e20 > e50) & (rsi >= 46.0) & (rsi <= 70.0) & (adx >= 18.0)),
            ("baseline", "long", 2.0, 5.0, 30, np.ones(n, bool)),
            ("baseline", "short", 2.0, 5.0, 30, np.ones(n, bool)),
        ]

    out: dict[str, dict] = {}
    for name, side, ks, kt, hold, raw_sig in specs:
        sig = np.nan_to_num(raw_sig, nan=0).astype(bool) & valid
        stats = setups.simulate(k, atr, sig, side, ks, kt, hold, cost_frac)
        stats["active"] = bool(sig[-1] or sig[-2]) if name != "baseline" else False
        out[f"{name}:{side}"] = stats
    return out


def pool_crash_perp_backtests(all_bts: list[dict]) -> dict:
    """Pool 4h crash-regime setup stats across all contracts for Bayesian shrinkage."""
    agg: dict[str, dict] = {}
    for bt in all_bts:
        for key, s in (bt or {}).items():
            if not s or not s.get("n"):
                continue
            a = agg.setdefault(
                key,
                {"n": 0, "wins": 0, "losses": 0, "timeouts": 0, "sum_r": 0.0, "sum_to_r": 0.0},
            )
            a["n"] += s["n"]
            a["wins"] += s["wins"]
            a["losses"] += s["losses"]
            a["timeouts"] += s["timeouts"]
            a["sum_r"] += s["expectancy_r"] * s["n"]
            a["sum_to_r"] += s["avg_r_timeout"] * s["timeouts"]
    out: dict[str, dict] = {}
    for key, a in agg.items():
        n = a["n"]
        if n == 0:
            continue
        out[key] = {
            "n": n,
            "win_rate": a["wins"] / n,
            "loss_rate": a["losses"] / n,
            "timeout_rate": a["timeouts"] / n,
            "expectancy_r": a["sum_r"] / n,
            "avg_r_timeout": a["sum_to_r"] / a["timeouts"] if a["timeouts"] else 0.0,
        }
    return out


def shrink_crash_perp_backtest(own: dict, pooled: dict | None, kind: str = "setup") -> dict:
    """Empirical Bayes shrinkage for crash-regime 4h perp setups."""
    return setups.shrunk(own or {"n": 0}, pooled, kind)


def detect_perp_catalysts(
    inst: dict,
    news_items: list[dict],
    cg: dict | None = None,
    dl: dict | None = None,
    equity_cat: dict | None = None,
    upcoming_earn: dict | None = None,
) -> dict:
    """Combine live news sentiment, resolved/active corporate flags, and crypto tokenomics risks."""
    red_flags: list[dict] = []
    bull_cues: list[dict] = []
    seen_red: set[str] = set()
    seen_bull: set[str] = set()

    # Check if recent news indicates CEO reinstatement (resolving stale watchlist CEO exit flags)
    ceo_returned = any(
        _CEO_RETURN_RE.search(f"{it.get('title', '')} {it.get('summary', '')}")
        for it in (news_items or [])
    )

    if equity_cat:
        for rf in equity_cat.get("red_flags") or []:
            lbl = rf["label"]
            if ceo_returned and "CEO Exit" in lbl:
                continue
            if lbl not in seen_red:
                red_flags.append(dict(rf))
                seen_red.add(lbl)
        for bc in equity_cat.get("bull_cues") or []:
            if bc["label"] not in seen_bull:
                bull_cues.append(dict(bc))
                seen_bull.add(bc["label"])

    if ceo_returned and "CEO Reinstatement / Governance Relief" not in seen_bull:
        bull_cues.append({
            "label": "CEO Reinstatement / Governance Relief",
            "bonus": 10.0,
            "detail": "Recent headlines report CEO reinstatement, removing immediate leadership vacuum risk",
        })
        seen_bull.add("CEO Reinstatement / Governance Relief")

    for it in news_items or []:
        txt = f"{it.get('title', '')} {it.get('summary', '')}"
        for lbl, pat, pen in _CRYPTO_BEAR_PATTERNS:
            if lbl not in seen_red and pat.search(txt):
                red_flags.append({"label": lbl, "penalty": pen, "detail": (it.get("title") or "")[:140]})
                seen_red.add(lbl)
        for lbl, pat, bonus in _CRYPTO_BULL_PATTERNS:
            if lbl not in seen_bull and pat.search(txt):
                bull_cues.append({"label": lbl, "bonus": bonus, "detail": (it.get("title") or "")[:140]})
                seen_bull.add(lbl)

    # Crypto FDV / supply overhang
    if cg and cg.get("market_cap") and cg.get("fdv") and cg["market_cap"] > 0:
        fdv_ratio = cg["fdv"] / cg["market_cap"]
        circ = cg.get("circulating_ratio")
        if fdv_ratio >= 3.0 and (circ is None or circ < 0.35):
            lbl = "Heavy Token Unlock / FDV Overhang"
            if lbl not in seen_red:
                red_flags.append({
                    "label": lbl,
                    "penalty": 10.0,
                    "detail": f"FDV/MCap {fdv_ratio:.1f}x with low circulating supply ({(circ or 0)*100:.0f}%)",
                })
                seen_red.add(lbl)

    # DeFiLlama TVL bleed / resilience
    if dl:
        tvl_7d = dl.get("tvl_change_7d")
        if tvl_7d is not None and tvl_7d <= -15.0:
            lbl = "Protocol Capital Outflow (TVL)"
            if lbl not in seen_red:
                red_flags.append({"label": lbl, "penalty": 10.0, "detail": f"7d TVL {tvl_7d:+.1f}%"})
                seen_red.add(lbl)
        elif tvl_7d is not None and tvl_7d >= 10.0:
            lbl = "Resilient Protocol TVL Inflows"
            if lbl not in seen_bull:
                bull_cues.append({"label": lbl, "bonus": 6.0, "detail": f"7d TVL {tvl_7d:+.1f}%"})
                seen_bull.add(lbl)

    base_u = (inst.get("base") or "").upper()
    is_inverse = base_u in kraken_fut.INVERSE_ETF_BASES
    is_lev = base_u in kraken_fut.LEVERAGED_PERP_BASES
    if is_inverse and "3x Inverse ETF Perp" not in seen_red:
        red_flags.append({
            "label": "3x Inverse ETF Perp",
            "penalty": 12.0,
            "detail": "Inverse 3x semiconductor ETF: moves opposite to semis and suffers daily compounding decay",
        })
        seen_red.add("3x Inverse ETF Perp")
    elif is_lev and "3x Leveraged ETF Decay" not in seen_red:
        red_flags.append({
            "label": "3x Leveraged ETF Decay",
            "penalty": 12.0,
            "detail": "3x daily reset ETF experiences heightened volatility drag during VIX 30+ whipsaws",
        })
        seen_red.add("3x Leveraged ETF Decay")

    event_risk = "none"
    if upcoming_earn and upcoming_earn.get("days_away", 99) <= 4:
        event_risk = "high"
        lbl = f"Imminent Earnings ({upcoming_earn['date']})"
        if lbl not in seen_red:
            red_flags.append({
                "label": lbl,
                "penalty": 10.0,
                "detail": "Binary earnings gap inside the 5-day perpetual swing window",
            })
            seen_red.add(lbl)
    elif any(rf["penalty"] >= 24.0 for rf in red_flags):
        event_risk = "high"
    elif red_flags:
        event_risk = "medium" if any(rf["penalty"] >= 12.0 for rf in red_flags) else "low"

    # Recency-weighted news sentiment
    if news_items:
        agg_items = [
            {"title": n.get("title", ""), "summary": n.get("summary", ""), "ts": n.get("ts") or 0.0}
            for n in news_items
        ]
        if all(x["ts"] > 0 for x in agg_items):
            news_agg = sentiment.aggregate(agg_items)
            news_lex = news_agg["score"]
        else:
            news_lex = round(float(np.mean([n.get("lex", sentiment.headline_score(n.get("title", ""))) for n in news_items])), 3)
    else:
        news_lex = 0.0

    long_penalty = sum(rf["penalty"] for rf in red_flags)
    long_bonus = min(18.0, sum(bc["bonus"] for bc in bull_cues))
    has_tail_event = any(
        any(tok in (rf.get("label") or "").lower() for tok in ("hack", "exploit", "delist", "halt", "suspend", "bankrupt", "insolven", "fraud"))
        for rf in red_flags
    )
    # Severe bearish catalysts strengthen short thesis (except pure ETF/vol decay and catastrophic tail-risk events)
    short_catalyst_boost = sum(
        rf["penalty"] for rf in red_flags
        if rf["label"] not in ("3x Inverse ETF Perp", "3x Leveraged ETF Decay") and not rf["label"].startswith("Imminent Earnings")
    )
    raw_dir = (long_bonus - long_penalty * 0.7) / 28.0 + 0.35 * news_lex
    if short_catalyst_boost >= 18.0 and news_lex < 0 and not has_tail_event:
        raw_dir -= min(0.35, short_catalyst_boost / 60.0)
    elif has_tail_event:
        # Catastrophic exploits / halts / insolvencies carry severe two-sided squeeze & settlement gap risk:
        # penalize longs cleanly without treating unhedgeable tail risk as a high-conviction safe short
        raw_dir = float(np.clip(raw_dir, -0.45, 0.25))
    directional_bias = round(float(np.clip(raw_dir, -1.0, 1.0)), 3)

    return {
        "red_flags": red_flags,
        "bull_cues": bull_cues,
        "news_score": news_lex,
        "long_penalty": round(long_penalty, 1),
        "long_bonus": round(long_bonus, 1),
        "directional_bias": directional_bias,
        "event_risk": event_risk,
        "has_tail_event": has_tail_event,
        "ceo_reinstated": ceo_returned,
        "is_inverse": is_inverse,
        "is_leveraged_etf": is_lev,
    }


def _bracket_for_side(
    side: str,
    entry: float,
    cm: dict,
    tech: dict,
    sub_regime: str,
    has_active_setup: str | None,
) -> tuple[float, float, float, float, str, str]:
    """Choose crash-calibrated (ks, kt, max_hold_h, exp_hold_h, strategy_key, strategy_label)."""
    atr_4h = cm.get("atr_4h") or entry * 0.025
    atr_4h = max(entry * 0.005, min(entry * 0.12, atr_4h))

    # Base stop width: wider in capitulation / snapback to survive crash wicks
    base_ks = 2.2 if sub_regime in ("active_capitulation", "relief_snapback") else 2.0
    ks = base_ks
    if side == "long" and cm.get("support"):
        for lv in cm["support"]:
            dist_atr = (entry - lv) / atr_4h
            if 1.6 <= dist_atr <= 2.9:
                ks = dist_atr + 0.25  # place stop slightly beyond structural support
                break
    elif side == "short" and cm.get("resistance"):
        for lv in cm["resistance"]:
            dist_atr = (lv - entry) / atr_4h
            if 1.6 <= dist_atr <= 2.9:
                ks = dist_atr + 0.25  # place stop slightly beyond structural resistance
                break

    stop_frac = float(np.clip(ks * atr_4h / entry, 0.014, 0.16))
    ks = stop_frac * entry / atr_4h

    # Strategy classification & R:R
    if side == "long":
        if has_active_setup == "capitulation_bounce" or ((cm.get("rsi_4h") or 50) <= 34 and (cm.get("z_5d") or 0) <= -1.2):
            strat, strat_lbl, rr, max_h, exp_h = "capitulation_bounce", "Capitulation Bounce", 2.6, 120.0, 52.0
        elif has_active_setup == "strength_long" or ((tech.get("trend_score") or 0) > 0.2 and (cm.get("rel_7d_bench") or 0) > 2.0):
            strat, strat_lbl, rr, max_h, exp_h = "strength_long", "Crisis Relative Strength", 2.5, 120.0, 56.0
        else:
            strat, strat_lbl, rr, max_h, exp_h = "mean_reversion", "Crash Reversion Long", 2.5, 120.0, 54.0
        # Snap target conservatively to resistance if within [2.0, 3.2] R
        if cm.get("resistance"):
            for lv in cm["resistance"]:
                r_dist = (lv - entry) / (stop_frac * entry)
                if 2.1 <= r_dist <= 3.1:
                    rr = r_dist * 0.96
                    break
    else:
        if has_active_setup == "relief_fade" or (sub_regime == "relief_snapback" and (cm.get("rebound_from_low_7d_pct") or 0) >= 8.0):
            strat, strat_lbl, rr, max_h, exp_h = "relief_fade", "Dead-Cat Relief Fade", 2.5, 80.0, 40.0
        elif has_active_setup == "breakdown_short" or ((cm.get("z_5d") or 0) <= -1.3 and (tech.get("trend_score") or 0) < -0.25):
            strat, strat_lbl, rr, max_h, exp_h = "breakdown_short", "Trend Breakdown Short", 2.6, 120.0, 48.0
        else:
            strat, strat_lbl, rr, max_h, exp_h = "crowded_fade", "Crowded Long / Weak Fade", 2.4, 96.0, 46.0
        if cm.get("support"):
            for lv in cm["support"]:
                r_dist = (entry - lv) / (stop_frac * entry)
                if 2.1 <= r_dist <= 3.1:
                    rr = r_dist * 0.96
                    break

    rr = float(np.clip(rr, 2.2, 3.1))
    kt = ks * rr
    return ks, kt, max_h, exp_h, strat, strat_lbl


def _pillar_biases(
    b: dict,
    cm: dict,
    tech: dict,
    pos: dict,
    cat: dict,
    macro: dict,
    mctx: dict,
    pooled_crash_bt: dict,
    pooled_setups: dict,
) -> tuple[dict[str, float], float, dict[str, dict]]:
    """Compute the 6 directional pillar biases in [-1, +1] (+ = LONG, - = SHORT) + execution [0, 100]."""
    inst = b["inst"]
    tk = b["tk"]
    eac = effective_asset_class(inst)
    regime = macro.get("perp_regime") or {}
    sub_reg = regime.get("sub_regime", "normal")
    vix_c = (macro.get("vix") or {}).get("close") or 20.0
    rk = (mctx.get("ranks") or {}).get(inst["symbol"], {})
    is_inverse = cat.get("is_inverse", False)

    # 1. Dislocation & Snapback Stretch (-1 .. +1)
    b_dis = 0.0
    dd = cm.get("dd_from_peak") or 0.0
    z5 = cm.get("z_5d") or 0.0
    z24 = cm.get("z_24h") or 0.0
    reb7 = cm.get("rebound_from_low_7d_pct") or 0.0
    rsi4 = cm.get("rsi_4h") or 50.0
    vs_ema4 = cm.get("vs_ema20_4h_atr")
    if not is_inverse:
        # Deeply depressed near lows -> positive (long bounce); sharp extended snapback in downtrend -> negative (short fade)
        if dd <= -15.0 and z5 <= -1.2 and reb7 < 8.0 and rsi4 <= 42.0:
            b_dis += min(0.75, (-dd - 10.0) / 45.0 + (-z5 - 1.0) * 0.25)
        oversold_squeeze_zone = rsi4 <= 32.0 or (vs_ema4 is not None and vs_ema4 <= -1.5)
        if dd <= -18.0 and (reb7 >= 12.0 or z24 >= 1.8 or rsi4 >= 62.0) and not oversold_squeeze_zone:
            # Overextended bounce inside broader crash drawdown (skip when still deeply below 4h EMA / oversold RSI)
            fade = min(0.75, (reb7 - 8.0) / 30.0 + max(0.0, z24 - 1.2) * 0.25)
            if sub_reg == "relief_snapback":
                fade *= 1.25
            if rsi4 < 40.0:
                fade *= 0.5
            b_dis -= fade
        if (cm.get("ret_24h") or 0) <= -5.0 and (cm.get("vs_sma50_1d_pct") or 0) < -10.0 and rsi4 > 34:
            b_dis -= 0.25  # active breakdown without capitulation floor yet
        if dd > -8.0 and (cm.get("ret_7d") or 0) > 1.0:
            b_dis += 0.20  # resilient leader holding above crash
    else:
        # Inverse ETF (SOXS): if it crashed -25% in 24h on relief rally while semis bounced, don't call it a quality dip
        if z24 <= -1.8:
            b_dis -= 0.25  # semi rebound trend makes inverse long dangerous unless semis roll over
    b_dis = float(np.clip(b_dis, -1.0, 1.0))

    # 2. Derivatives Positioning (-1 .. +1)
    pos_s = float(pos.get("score") or 0.0)
    rk_f = rk.get("funding")
    k_f8 = pos.get("kraken_funding_8h_pct")
    cross_f8 = pos.get("cross_funding_8h_pct")
    oi_k = float(pos.get("oi_usd_kraken") or 0.0)
    oi_tot = float(pos.get("oi_usd_total") or oi_k or 0.0)
    # Weight funding signal by global OI when thin Kraken funding diverges sharply from major perp venues
    funding_dislocated = (
        cross_f8 is not None
        and k_f8 is not None
        and ((k_f8 * cross_f8 < 0 and abs(k_f8 - cross_f8) >= 0.12) or abs(k_f8 - cross_f8) >= 0.25)
    )
    if cross_f8 is not None and k_f8 is not None and oi_tot > 0:
        w_k = float(np.clip(oi_k / oi_tot, 0.10, 1.0)) if not funding_dislocated else min(0.15, float(np.clip(oi_k / oi_tot, 0.05, 1.0)))
        eff_f8 = w_k * k_f8 + (1.0 - w_k) * cross_f8
    else:
        eff_f8 = k_f8 if k_f8 is not None else cross_f8

    b_pos = pos_s * 0.65
    if rk_f is not None and not (funding_dislocated and oi_k < 500_000):
        # High funding rank (crowd paying longs) -> favours SHORT; low rank (shorts paying) -> favours LONG
        b_pos += (0.5 - rk_f) * 0.70
    if eff_f8 is not None:
        if eff_f8 <= -0.04:
            b_pos += min(0.45, (-eff_f8) / 0.12)
        elif eff_f8 >= 0.05:
            b_pos -= min(0.45, eff_f8 / 0.12)
    b_pos = float(np.clip(b_pos, -1.0, 1.0))

    # 3. Multi-timeframe Technicals (-1 .. +1)
    t_score = float(tech.get("trend_score") or 0.0)
    m_score = float(tech.get("momentum_score") or 0.0)
    agree = float(tech.get("tf_agreement") or 0.5)
    b_tech = (0.55 * t_score + 0.45 * m_score) * (0.7 + 0.3 * agree)
    if rsi4 <= 26.0:
        b_tech += 0.35
    elif rsi4 >= 74.0:
        b_tech -= 0.35
    lv = tech.get("levels") or {}
    sup_atr = lv.get("support_atr")
    res_atr = lv.get("resistance_atr")
    if sup_atr is not None and sup_atr <= 0.8:
        b_tech += 0.18
    if res_atr is not None and res_atr <= 0.8:
        b_tech -= 0.18
    b_tech = float(np.clip(b_tech, -1.0, 1.0))

    # 4. Fundamentals & Asset Quality (-1 .. +1)
    b_fund = 0.0
    eq_score = b.get("equity_score") or {}
    cg = b.get("cg") or {}
    dl = b.get("dl") or {}
    if eac in ("stock", "index") and eq_score:
        q = (eq_score.get("pillars") or {}).get("quality", 50.0)
        val = (eq_score.get("pillars") or {}).get("valuation", 50.0)
        b_fund = ((q - 52.0) * 0.6 + (val - 50.0) * 0.4) / 35.0
        if is_inverse:
            b_fund = -0.35
    elif eac == "commodity":
        base_u = (inst.get("base") or "").upper()
        if base_u in ("XAU", "PAXG", "XAUT", "XAG", "GLDX"):
            b_fund = 0.35 if vix_c >= 26.0 else 0.15
        else:
            b_fund = -0.20 if vix_c >= 30.0 else 0.0
    elif eac == "crypto":
        rank = cg.get("rank") or 999
        mcap = cg.get("market_cap") or 0.0
        fdv = cg.get("fdv") or 0.0
        rel7 = cm.get("rel_7d_bench") or 0.0
        if rank <= 15 or mcap >= 10e9:
            b_fund += 0.25
        elif rank > 150 or (0 < mcap < 300e6):
            b_fund -= 0.20
        if fdv and mcap and fdv / mcap >= 3.0:
            b_fund -= 0.35
        b_fund += float(np.clip(rel7 / 18.0, -0.35, 0.35))
        if dl and dl.get("tvl_change_7d") is not None:
            b_fund += float(np.clip(dl["tvl_change_7d"] / 30.0, -0.25, 0.25))
    b_fund = float(np.clip(b_fund, -1.0, 1.0))

    # 5. Empirical Setup & Crash Backtest (-1 .. +1)
    crash_bt = b.get("_crash_bt") or {}
    std_bt = (b.get("_bt") or {}).get("4h") or {}

    def best_emp_r(side: str) -> tuple[float, str | None, dict]:
        best_r = -9.0
        active_nm = None
        best_sh: dict = {}
        for k_nm in ("capitulation_bounce", "strength_long", "baseline") if side == "long" else ("relief_fade", "breakdown_short", "baseline"):
            key = f"{k_nm}:{side}"
            st = crash_bt.get(key) or {"n": 0}
            if k_nm != "baseline" and st.get("active"):
                active_nm = k_nm
            sh = shrink_crash_perp_backtest(st, pooled_crash_bt.get(key), "baseline" if k_nm == "baseline" else "setup")
            if k_nm == "baseline" or st.get("active"):
                if sh["expectancy_r"] > best_r:
                    best_r = sh["expectancy_r"]
                    best_sh = sh
        # Check standard 4h setups too
        for k_nm in ("trend_pullback", "mean_reversion", "baseline"):
            key = f"{k_nm}:{side}"
            st = std_bt.get(key) or {"n": 0}
            sh = setups.shrunk(st, (pooled_setups.get("4h") or {}).get(key), "baseline" if k_nm == "baseline" else "setup")
            if k_nm == "baseline" or st.get("active"):
                if sh["expectancy_r"] > best_r:
                    best_r = sh["expectancy_r"]
                    if not best_sh:
                        best_sh = sh
        return best_r, active_nm, best_sh

    emp_r_l, act_l, sh_l = best_emp_r("long")
    emp_r_s, act_s, sh_s = best_emp_r("short")
    b_emp = float(np.clip((emp_r_l - emp_r_s) * 2.5, -1.0, 1.0))

    # 6. Catalysts & News (-1 .. +1)
    b_cat = float(cat.get("directional_bias") or 0.0)

    # 7. Execution & Liquidity Score (0 .. 100)
    vol_usd = float(tk.get("volume_usd") or 0.0)
    spread_pct = (tk.get("spread_frac") or 0.003) * 100.0
    oi_usd = float(pos.get("oi_usd_total") or pos.get("oi_usd_kraken") or 0.0)
    oi_kraken = float(pos.get("oi_usd_kraken") or 0.0)
    atr4_pct = float(cm.get("atr_4h_pct") or 0.0)
    exec_score = 55.0
    if vol_usd >= 10_000_000:
        exec_score += 25.0
    elif vol_usd >= 1_000_000:
        exec_score += 18.0
    elif vol_usd >= 150_000:
        exec_score += 10.0
    elif vol_usd < 50_000:
        exec_score -= 28.0
    if spread_pct <= 0.08:
        exec_score += 14.0
    elif spread_pct <= 0.25:
        exec_score += 6.0
    elif spread_pct >= 0.65:
        exec_score -= 20.0
    if oi_usd >= 5_000_000:
        exec_score += 6.0
    if 0.0 < oi_kraken < 100_000 and vol_usd < 2_000_000:
        exec_score -= 14.0
    if atr4_pct >= 12.0:
        exec_score -= 18.0
    if not inst.get("region_ok"):
        exec_score -= 20.0
    if tk.get("suspended"):
        exec_score = 0.0
    exec_score = round(_clip(exec_score), 1)

    biases = {
        "dislocation": round(b_dis, 3),
        "positioning": round(b_pos, 3),
        "technical": round(b_tech, 3),
        "fundamentals": round(b_fund, 3),
        "empirical": round(b_emp, 3),
        "catalysts": round(b_cat, 3),
    }
    meta = {"active_long": act_l, "active_short": act_s, "sh_long": sh_l, "sh_short": sh_s}
    return biases, exec_score, meta


def score_and_plan_perp(
    b: dict,
    macro: dict,
    mctx: dict,
    pooled_crash_bt: dict,
    pooled_setups: dict,
    cal: cal_mod.Calibration | None,
    ranker: edge_mod.Ranker | None,
    settings: Settings,
    eurusd: float,
) -> dict:
    """Evaluate all 7 pillars, size both LONG and SHORT plans, pick optimal side, tier & narrative."""
    inst = b["inst"]
    inst_ns = _inst_ns(inst)
    tk = b["tk"]
    cm = b.get("crash_metrics") or {"ok": False}
    tech = b.get("tech") or {"ok": False}
    pos = b.get("pos") or {}
    cat = b.get("catalysts") or {"red_flags": [], "bull_cues": [], "news_score": 0.0, "directional_bias": 0.0, "event_risk": "none"}
    eac = effective_asset_class(inst)
    regime = macro.get("perp_regime") or {}
    sub_reg = regime.get("sub_regime", "normal")
    liq_buffer = float(regime.get("liq_buffer") or risk.LIQ_BUFFER)
    vol_lev_factor = float(regime.get("vol_lev_factor") or 1.0)
    sev = (macro.get("diagnosis") or {}).get("severity_score") or 0

    if not cm.get("ok") or not cm.get("price") or eac == "fiat_stablecoin":
        reason = (
            "Fiat stablecoin pegged 1:1 to USD — no directional perpetual edge"
            if eac == "fiat_stablecoin"
            else "Insufficient price history on Kraken Futures to evaluate crash setup"
        )
        return {
            "score": 0.0,
            "tier": "no_edge",
            "tier_reason": reason,
            "recommended_side": "none",
            "best_side": "none",
            "archetype": "Fiat Stablecoin" if eac == "fiat_stablecoin" else "Insufficient Data",
            "pillars": {k: {"score": 0.0, "bias": 0.0} for k in PERP_PILLAR_WEIGHTS},
            "plans": {},
            "recommended_plan": None,
            "narrative": {
                "headline": f"No Trade: {b.get('display', inst['base'])} ({inst['symbol']})",
                "thesis": reason,
                "crash_angle": reason,
                "entry_strategy": "Skip.",
                "bull_points": [],
                "bear_points": [reason],
            },
            "flags": [reason],
        }

    biases, exec_score, emp_meta = _pillar_biases(
        b, cm, tech, pos, cat, macro, mctx, pooled_crash_bt, pooled_setups
    )

    price = cm["price"]
    atr_4h = cm.get("atr_4h") or price * 0.025
    atr_4h = max(price * 0.005, min(price * 0.12, atr_4h))
    vol_usd = float(tk.get("volume_usd") or 0.0)
    rk = (mctx.get("ranks") or {}).get(inst["symbol"], {})
    ann_vol = cm.get("ann_vol_30d") or 65.0
    vol_lev_cap = max(
        settings.leverage_min,
        min(settings.leverage_max, (140.0 * vol_lev_factor) / max(22.0, ann_vol)),
    )

    # Risk cap tightening for high event risk or severe crash conditions
    base_risk = settings.risk()
    risk_mult = 1.0
    if cat.get("event_risk") == "high":
        risk_mult *= 0.65
    if sev >= 80:
        risk_mult *= 0.85
    eff_risk_cfg = {
        "kelly_fraction": base_risk["kelly_fraction"] * risk_mult,
        "max_risk_pct": base_risk["max_risk_pct"] * risk_mult,
    }

    rk_funding = rk.get("funding")
    plans: dict[str, dict] = {}
    aligns: dict[str, float] = {}

    for side in ("long", "short"):
        sgn = 1 if side == "long" else -1
        act_setup = emp_meta["active_long"] if side == "long" else emp_meta["active_short"]
        ks, kt, max_h, exp_h, strat, strat_lbl = _bracket_for_side(side, price, cm, tech, sub_reg, act_setup)
        stop_frac = ks * atr_4h / price
        rr = kt / ks

        # Directional alignment score in [-1, 1] for this side
        dir_wsum = sum(PERP_PILLAR_WEIGHTS[k] for k in biases)
        align_side = sum(PERP_PILLAR_WEIGHTS[k] * biases[k] * sgn for k in biases) / dir_wsum

        # Ranker expected R (from 1-year replay stable carry/vol/liquidity effects)
        rk_row = {
            "side": side,
            "asset_class": inst.get("asset_class", "crypto"),
            "stop_pct": stop_frac * 100.0,
            "vol_usd": vol_usd,
            "rk_funding": rk_funding,
        }
        ranker_r = ranker.expected_r(rk_row) if (ranker and ranker.ok) else 0.0
        ranker_r = float(ranker_r or 0.0)

        # Replay-calibrated base probabilities (rescaled smoothly from 3:1 to exact rr)
        cal_probs = cal.probs({"setup": "baseline", "tf": "4h", "side": side}) if (cal and cal.ok) else None
        if cal_probs:
            p_cal = float(cal_probs["win"]) * (4.0 / (1.0 + rr))
            base_to = float(cal_probs["timeout"])
            base_r_to = float(cal_probs["r_timeout"])
        else:
            p_cal = 0.20 * (4.0 / (1.0 + rr))
            base_to = 0.24
            base_r_to = 0.55

        sh_side = emp_meta["sh_long"] if side == "long" else emp_meta["sh_short"]
        p_emp_side = float(sh_side.get("win_rate") or p_cal) if sh_side else p_cal
        p_anchor = 0.75 * p_cal + 0.25 * p_emp_side

        # Calibrated shift driven by 6-pillar alignment + carry ranker
        delta_p = 0.11 * align_side + 0.04 * float(np.clip(ranker_r / 0.08, -1.0, 1.0))
        if side == "long" and cat.get("long_penalty", 0.0) >= 24.0:
            delta_p -= 0.06
        if cat.get("event_risk") == "high":
            delta_p -= 0.015
        delta_p = float(np.clip(delta_p, -0.13, 0.14))

        p_win = float(np.clip(p_anchor + delta_p, 0.08, 0.68))
        r_timeout = float(np.clip(base_r_to + 0.30 * align_side, -0.35, 0.85))
        base_dist = {"win": p_anchor, "loss": max(0.05, 1.0 - p_anchor - base_to), "timeout": base_to, "r_timeout": r_timeout}
        probs = model.reweight(base_dist, p_win)

        sp = risk.plan(
            side=side,
            entry=price,
            atr=atr_4h,
            ks=ks,
            kt=kt,
            max_hold_h=max_h,
            exp_hold_h=exp_h,
            probs=probs,
            inst=inst_ns,
            spread_frac=tk.get("spread_frac") or 0.002,
            funding_hourly=pos.get("kraken_funding_hourly"),
            settings=settings,
            eurusd=eurusd,
            risk_cfg=eff_risk_cfg,
            liq_buffer=liq_buffer,
            max_leverage_override=vol_lev_cap,
        )
        p_green = float(np.clip(sp["p_win"] + sp["p_timeout"] * (0.65 if r_timeout > 0.2 else 0.35), 0.12, 0.82))
        sp.update({
            "strategy": strat,
            "strategy_label": strat_lbl,
            "align_score": round(align_side, 3),
            "p_cal_win": round(p_cal, 3),
            "p_emp_win": round(p_emp_side, 3),
            "p_green": round(p_green, 3),
            "ranker_r": round(ranker_r, 3),
            "setup_active": act_setup,
            "est_gain_eur": sp["profit_at_target_eur"],
            "est_loss_eur": sp["max_loss_eur"],
            "est_return_eur": sp["ev_eur"],
            "est_return_roi_pct": sp["expected_roi_pct"],
        })
        plans[side] = sp
        aligns[side] = align_side

    # Pick stronger side by expectancy + directional alignment
    best_side = max(
        ("long", "short"),
        key=lambda sd: (plans[sd]["expected_r"] + 0.15 * aligns[sd], aligns[sd]),
    )
    best_plan = plans[best_side]
    sgn_best = 1 if best_side == "long" else -1

    # Build per-pillar 0-100 score aligned with best_side
    pillars: dict[str, dict] = {}
    weighted_sum = 0.0
    for k, w in PERP_PILLAR_WEIGHTS.items():
        if k == "execution":
            p_score = exec_score
            p_bias = 0.0
        else:
            p_bias = biases[k]
            p_score = round(_clip(50.0 + sgn_best * p_bias * 48.0), 1)
        pillars[k] = {"score": p_score, "bias": round(p_bias, 3)}
        weighted_sum += p_score * w

    score = round(_clip(weighted_sum), 1)

    flags: list[str] = list(best_plan.get("flags") or [])
    spread_pct = (tk.get("spread_frac") or 0.0) * 100.0
    wide_spread = spread_pct >= 0.65
    illiquid = vol_usd < settings.min_volume_usd or best_plan["notional_usd"] > 0.02 * max(vol_usd, 1.0)
    atr_4h_pct = float(cm.get("atr_4h_pct") or ((tech.get("atr_pct")) if tech.get("ok") else 0.0) or 0.0)
    ann_vol_30d = float(cm.get("ann_vol_30d") or 0.0)
    extreme_vol = atr_4h_pct >= 12.0 or ann_vol_30d >= 160.0
    oi_kraken = float(pos.get("oi_usd_kraken") or 0.0)
    thin_kraken_oi = 0.0 < oi_kraken < 100_000 and vol_usd < 2_000_000
    has_tail_event = bool(cat.get("has_tail_event"))
    cross_f8 = pos.get("cross_funding_8h_pct")
    pos_score = float(pos.get("score") or 0.0)
    global_squeeze_conflict = (
        (best_side == "short" and cross_f8 is not None and cross_f8 <= -0.15 and pos_score >= 0.45)
        or (best_side == "long" and cross_f8 is not None and cross_f8 >= 0.15 and pos_score <= -0.45)
    )

    if wide_spread:
        flags.append(f"Wide bid-ask spread ({spread_pct:.2f}%) makes leveraged entry prohibitively costly")
    if illiquid:
        flags.append(f"Low 24h liquidity (${vol_usd:,.0f})")
        score = round(min(score, 58.0), 1)
    if thin_kraken_oi:
        flags.append(f"Thin Kraken open interest (${oi_kraken:,.0f}) — slippage & local funding distortion risk")
    if extreme_vol:
        flags.append(
            f"Extreme 4h volatility ({atr_4h_pct:.1f}% ATR / {ann_vol_30d:.0f}% ann. vol) exceeds 16% stop cap (<1.35× ATR)"
        )
    if has_tail_event:
        flags.append("Active security exploit, trading halt, or insolvency tail event — binary gap risk")
    if global_squeeze_conflict:
        flags.append(
            f"Opposing global positioning (cross funding {cross_f8:+.3f}%/8h, pos score {pos_score:+.2f}) — high squeeze risk"
        )
    if not inst.get("region_ok"):
        flags.append("Not tradeable in your configured Kraken region")
    if tk.get("suspended"):
        flags.append("Market suspended on Kraken")
    if cat.get("event_risk") == "high" and not has_tail_event:
        flags.append("High idiosyncratic / earnings event risk inside swing window")
    if eac in ("stock", "index") and best_plan["max_hold_h"] > 24:
        flags.append("Equities subject to weekend/overnight gap risk on NYSE reopen")

    align_best = aligns[best_side]
    exp_r = best_plan["expected_r"]
    ev_eur = best_plan["ev_eur"]

    risk_blockers: list[str] = []
    if not inst.get("region_ok"):
        risk_blockers.append("region limits")
    if has_tail_event:
        risk_blockers.append("security/halt tail risk")
    if global_squeeze_conflict:
        risk_blockers.append("extreme global squeeze conflict")
    if extreme_vol:
        risk_blockers.append("extreme 4h volatility")
    if wide_spread:
        risk_blockers.append(f"wide spread ({spread_pct:.2f}%)")
    if illiquid or thin_kraken_oi:
        risk_blockers.append("thin Kraken liquidity")

    if tk.get("suspended") or not cm.get("ok"):
        tier, tier_reason = "no_edge", "Suspended or insufficient candle history"
        rec_side = "none"
    elif risk_blockers:
        score = round(min(score, 58.0 if illiquid else 60.0), 1)
        blocker_txt = ", ".join(risk_blockers[:3])
        if exp_r >= 0.04 and ev_eur > 0 and align_best >= 0.10:
            tier = "watch"
            tier_reason = f"Capped at Watch due to {blocker_txt}"
        else:
            tier = "no_edge"
            tier_reason = f"Blocked due to {blocker_txt} with insufficient edge"
        rec_side = "none"
    elif exp_r >= 0.12 and ev_eur > 0 and score >= 64.0 and align_best >= 0.18:
        tier = "strong_trade"
        tier_reason = (
            f"High-conviction {best_side.upper()} edge ({exp_r:+.2f}R, EV {ev_eur:+.2f} €) across crash dislocation, "
            f"derivatives positioning, and technical/fundamental alignment"
        )
        rec_side = best_side
    elif exp_r >= 0.04 and ev_eur > 0 and score >= 52.0 and align_best >= 0.08:
        tier = "tactical_trade"
        tier_reason = (
            f"Actionable tactical {best_side.upper()} setup ({exp_r:+.2f}R, EV {ev_eur:+.2f} €) with favourable "
            f"reward-to-risk and safe liquidation clearance"
        )
        rec_side = best_side
    elif exp_r > -0.02 and score >= 48.0 and align_best >= 0.05:
        tier = "watch"
        tier_reason = "Mild directional lean, but net expectancy after fees/funding does not clear entry bar"
        rec_side = "none"
    else:
        tier = "no_edge"
        tier_reason = "No clear net edge after trading costs, funding carry, and crash volatility"
        rec_side = "none"

    archetype = _classify_perp_archetype(b, cm, pos, cat, best_side, best_plan, eac)
    narrative = _build_perp_narrative(b, cm, pos, cat, macro, best_side, best_plan, tier, tier_reason, archetype, score)

    return {
        "score": score,
        "tier": tier,
        "tier_reason": tier_reason,
        "recommended_side": rec_side,
        "best_side": best_side,
        "archetype": archetype,
        "pillars": pillars,
        "plans": plans,
        "recommended_plan": best_plan,
        "narrative": narrative,
        "flags": flags,
    }


def _classify_perp_archetype(
    b: dict, cm: dict, pos: dict, cat: dict, side: str, plan: dict, eac: str
) -> str:
    if cat.get("is_inverse"):
        return "Inverse 3x ETF Perp"
    if cat.get("is_leveraged_etf"):
        return "Leveraged 3x ETF Perp"
    f8 = pos.get("kraken_funding_8h_pct") or 0.0
    if side == "long":
        if f8 <= -0.04:
            return "Short-Squeeze Long"
        if eac == "commodity":
            return "Crisis Hedge Long"
        if plan.get("strategy") == "capitulation_bounce":
            return "Oversold Capitulation Long"
        if plan.get("strategy") == "strength_long":
            return "Crisis Leader Long"
        return "Mean-Reversion Long"
    if plan.get("strategy") == "relief_fade":
        return "Dead-Cat Bounce Short"
    if f8 >= 0.05:
        return "Crowded-Long Fade Short"
    if cat.get("long_penalty", 0.0) >= 20.0:
        return "Impaired Event Short"
    return "Crash Breakdown Short"


def _build_perp_narrative(
    b: dict,
    cm: dict,
    pos: dict,
    cat: dict,
    macro: dict,
    best_side: str,
    plan: dict,
    tier: str,
    tier_reason: str,
    archetype: str,
    score: float,
) -> dict:
    disp = b.get("display") or b["inst"]["base"]
    sym = b["inst"]["symbol"]
    regime = (macro.get("perp_regime") or {}).get("sub_regime", "normal")
    r24 = cm.get("ret_24h")
    r7 = cm.get("ret_7d")
    dd = cm.get("dd_from_peak")
    f8 = pos.get("kraken_funding_8h_pct")
    rsi4 = cm.get("rsi_4h")
    tier_lbl = {
        "strong_trade": f"STRONG {best_side.upper()}",
        "tactical_trade": f"TACTICAL {best_side.upper()}",
        "watch": "WATCH",
        "no_edge": "NO EDGE",
    }.get(tier, tier.upper())

    bits = [
        f"{disp} ({sym}) trades at {plan['entry']:g} ({r24:+.1f}% 24h" if r24 is not None else f"{disp} ({sym}) at {plan['entry']:g} ("
    ]
    bits[-1] += f", {r7:+.1f}% 7d, {dd:.1f}% off peak, 4h RSI {rsi4 if rsi4 is not None else 'n/a'})."
    if f8 is not None:
        bits.append(f"Kraken funding is {f8:+.4f}%/8h across ${((pos.get('oi_usd_total') or pos.get('oi_usd_kraken') or 0)/1e6):.1f}M total OI.")
    bits.append(f"Classified as {archetype} -> {tier_lbl} (Score {score}/100, {plan['expected_r']:+.2f}R).")
    bits.append(tier_reason + ".")

    bulls, bears = [], []
    if f8 is not None and f8 < -0.02:
        bulls.append(f"Shorts paying {abs(f8):.4f}%/8h funding — positive carry & short-squeeze fuel for longs")
    if f8 is not None and f8 > 0.04:
        bears.append(f"Crowded longs paying {f8:+.4f}%/8h funding — squeeze-down risk")
    if (cm.get("rebound_from_low_7d_pct") or 0) >= 12.0 and (dd or 0) <= -15.0:
        bears.append(f"Already bounced +{cm['rebound_from_low_7d_pct']:.1f}% from 7d low inside {dd:.1f}% drawdown — vulnerable to relief fade")
    if (cm.get("rsi_4h") or 50) <= 32.0:
        bulls.append(f"4h RSI capitulated at {cm['rsi_4h']:.1f} (near oversold bounce zone)")
    for bc in (cat.get("bull_cues") or [])[:2]:
        bulls.append(f"{bc['label']}: {bc['detail'][:95]}")
    for rf in (cat.get("red_flags") or [])[:3]:
        bears.append(f"{rf['label']}: {rf['detail'][:95]}")
    for note in (pos.get("notes") or [])[:2]:
        if "bullish" in note.lower() or "squeeze potential" in note.lower() or "buying" in note.lower():
            bulls.append(note)
        else:
            bears.append(note)

    entry_strat = (
        f"{best_side.upper()} at {plan['entry']:g} with {plan['margin_eur']:.2f} € margin @ {plan['leverage']:g}x leverage "
        f"-> Stop {plan['stop']:g} ({plan['stop_pct']:.2f}%, loss {plan['max_loss_eur']:.2f} €) | "
        f"Target {plan['target']:g} (+{plan['target_pct']:.2f}%, gain {plan['profit_at_target_eur']:.2f} €) | "
        f"Liq {plan['liquidation']:g} ({plan['liq_buffer_ratio']}x stop clearance). Max hold {plan['max_hold_h']:.0f}h."
    )
    return {
        "headline": f"{tier_lbl}: {disp} — {archetype}"[:115],
        "thesis": " ".join(bits),
        "crash_angle": f"Regime {regime}: 7d {r7:+.1f}% vs peak DD {dd:.1f}% (7d rebound {cm.get('rebound_from_low_7d_pct', 0):+.1f}%)." if r7 is not None else f"Regime {regime}.",
        "entry_strategy": entry_strat,
        "bull_points": bulls[:5],
        "bear_points": bears[:5],
    }


def build_perp_portfolio(ranked: list[dict], settings: Settings) -> dict:
    """Build correlation-guarded, margin- and loss-capped LONG/SHORT perpetuals book."""
    cap = settings.capital_eur
    budget = cap * settings.max_portfolio_margin_pct
    max_total_loss = cap * 0.30

    rets: dict[str, np.ndarray] = {}
    for item in ranked:
        cnds = item.get("_candles") or {}
        k1h = cnds.get("1h")
        k4h = cnds.get("4h")
        if k1h is not None and len(k1h.get("c", [])) >= 60:
            rets[item["symbol"]] = np.diff(np.log(k1h["c"][-min(169, len(k1h["c"])):]))
        elif k4h is not None and len(k4h.get("c", [])) >= 30:
            rets[item["symbol"]] = np.diff(np.log(k4h["c"][-min(43, len(k4h["c"])):]))

    chosen: list[dict] = []
    skipped: list[dict] = []
    used_margin = 0.0
    total_loss = 0.0

    for item in ranked:
        if len(chosen) >= settings.max_positions:
            break
        tier = item.get("tier")
        side = item.get("recommended_side")
        p = item.get("recommended_plan")
        if tier not in ("strong_trade", "tactical_trade") or side not in ("long", "short") or not p:
            continue
        if used_margin + p["margin_eur"] > budget + 1e-6:
            skipped.append({"symbol": item["symbol"], "display": item["display"], "reason": "margin budget reached"})
            continue
        if total_loss + p["max_loss_eur"] > max_total_loss + 1e-6:
            skipped.append({"symbol": item["symbol"], "display": item["display"], "reason": "30% combined stop-loss cap reached"})
            continue

        corr_with = None
        a = rets.get(item["symbol"])
        if a is not None:
            for c in chosen:
                if c["side"] != side:
                    continue  # Opposite-side pairs act as natural crash hedges
                b_ret = rets.get(c["symbol"])
                if b_ret is not None:
                    m = min(len(a), len(b_ret))
                    if m >= 24:
                        r = float(np.corrcoef(a[-m:], b_ret[-m:])[0, 1])
                        if np.isfinite(r) and r > 0.78:
                            corr_with = (c["display"], r)
                            break
        if corr_with:
            skipped.append({
                "symbol": item["symbol"],
                "display": item["display"],
                "reason": f"{corr_with[1]:.2f} correlated with {corr_with[0]} ({side})",
            })
            continue

        chosen.append({
            "symbol": item["symbol"],
            "display": item["display"],
            "name": item.get("name") or item["display"],
            "asset_class": effective_asset_class(item["inst"]),
            "group": item.get("group") or perp_group_name(item["inst"]),
            "side": side,
            "tier": tier,
            "archetype": item.get("archetype", ""),
            "score": item.get("score", 0.0),
            "entry": p["entry"],
            "stop": p["stop"],
            "target": p["target"],
            "liquidation": p["liquidation"],
            "margin_eur": p["margin_eur"],
            "leverage": p["leverage"],
            "notional_eur": p["notional_eur"],
            "qty": p["qty"],
            "est_gain_eur": p["profit_at_target_eur"],
            "roi_at_target_pct": p["roi_at_target_pct"],
            "est_loss_eur": p["max_loss_eur"],
            "loss_at_stop_pct_of_margin": p["loss_at_stop_pct_of_margin"],
            "est_return_eur": p["ev_eur"],
            "expected_roi_pct": p["expected_roi_pct"],
            "expected_r": p["expected_r"],
            "p_win": p["p_win"],
            "p_green": p.get("p_green"),
            "rr": p["rr"],
            "max_hold_h": p["max_hold_h"],
            "strategy_label": p.get("strategy_label", ""),
        })
        used_margin += p["margin_eur"]
        total_loss += p["max_loss_eur"]

    long_pos = [c for c in chosen if c["side"] == "long"]
    short_pos = [c for c in chosen if c["side"] == "short"]
    long_notional = round(sum(c["notional_eur"] for c in long_pos), 2)
    short_notional = round(sum(c["notional_eur"] for c in short_pos), 2)
    total_gain = round(sum(c["est_gain_eur"] for c in chosen), 2)
    total_ev = round(sum(c["est_return_eur"] for c in chosen), 2)
    avg_lev = (
        round(sum(c["notional_eur"] for c in chosen) / used_margin, 2)
        if used_margin > 0
        else 0.0
    )

    warnings: list[str] = []
    if len(chosen) >= 3 and (len(long_pos) == len(chosen) or len(short_pos) == len(chosen)):
        side_lbl = "LONG" if long_pos else "SHORT"
        warnings.append(f"All {len(chosen)} positions are {side_lbl} — portfolio carries directional crash beta.")

    return {
        "capital_eur": round(cap, 2),
        "margin_used_eur": round(used_margin, 2),
        "margin_budget_eur": round(budget, 2),
        "free_margin_eur": round(max(0.0, cap - used_margin), 2),
        "max_positions": settings.max_positions,
        "long_count": len(long_pos),
        "short_count": len(short_pos),
        "long_notional_eur": long_notional,
        "short_notional_eur": short_notional,
        "net_exposure_eur": round(long_notional - short_notional, 2),
        "total_est_gain_eur": total_gain,
        "total_est_loss_eur": round(total_loss, 2),
        "total_ev_eur": total_ev,
        "portfolio_expected_return_pct": round(total_ev / cap * 100.0, 2) if cap > 0 else 0.0,
        "margin_expected_roi_pct": round(total_ev / used_margin * 100.0, 2) if used_margin > 0 else 0.0,
        "avg_leverage": avg_lev,
        "positions": chosen,
        "skipped": skipped[:8],
        "warnings": warnings,
    }


def build_perp_group_dispersion(bundles: list[dict]) -> list[dict]:
    """Summarize 24h, 7d, drawdown, and funding across Kraken perpetual market groups."""
    groups: dict[str, list[dict]] = {}
    for b in bundles:
        inst = b.get("inst") or {}
        if effective_asset_class(inst) == "fiat_stablecoin":
            continue
        cm = b.get("crash_metrics") or {}
        if not cm.get("ok"):
            continue
        grp = b.get("group") or perp_group_name(inst)
        groups.setdefault(grp, []).append(b)

    out: list[dict] = []
    for grp, items in groups.items():
        r24s = [x["crash_metrics"]["ret_24h"] for x in items if x["crash_metrics"].get("ret_24h") is not None]
        r7s = [x["crash_metrics"]["ret_7d"] for x in items if x["crash_metrics"].get("ret_7d") is not None]
        dds = [x["crash_metrics"]["dd_from_peak"] for x in items if x["crash_metrics"].get("dd_from_peak") is not None]
        f8s = [(x.get("pos") or {}).get("kraken_funding_8h_pct") for x in items if (x.get("pos") or {}).get("kraken_funding_8h_pct") is not None]
        recs = sum(1 for x in items if x.get("tier") in ("strong_trade", "tactical_trade"))
        out.append({
            "group": grp,
            "count": len(items),
            "recommended_count": recs,
            "med_24h_pct": round(float(np.median(r24s)), 2) if r24s else 0.0,
            "med_7d_pct": round(float(np.median(r7s)), 2) if r7s else 0.0,
            "med_dd_pct": round(float(np.median(dds)), 2) if dds else 0.0,
            "med_funding_8h_pct": round(float(np.median(f8s)), 4) if f8s else 0.0,
        })
    out.sort(key=lambda x: x["med_7d_pct"])
    return out
