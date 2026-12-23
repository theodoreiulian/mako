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

PERP_PILLAR_WEIGHTS = {
    "dislocation": 0.16,
    "positioning": 0.24,
    "technical": 0.22,
    "fundamentals": 0.10,
    "empirical": 0.10,
    "catalysts": 0.08,
    "execution": 0.10,
}

PERP_TIER_ORDER = {"strong_trade": 0, "tactical_trade": 1, "watch": 2, "no_edge": 3}


def perp_sort_key(x: dict) -> tuple:
    """Rank perpetual recommendations by tier, risk-adjusted rank_metric, then EV."""
    p = x.get("recommended_plan") or {}
    rm = p.get("rank_metric")
    if rm is None:
        er = p.get("expected_r") or -9.0
        rm = 0.55 * er + 0.28 * ((x.get("score", 0.0) - 50.0) / 100.0)
    ev = p.get("ev_eur") or -1e9
    return (PERP_TIER_ORDER.get(x.get("tier", "no_edge"), 3), -rm, -ev)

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

    # Causal 48h (12 x 4h bars) 95th-percentile upside/downside tail excursion from closed 4h history
    tail_fallback = round(min(25.0, max(6.0, (atr_4h_pct or 2.5) * 4.5)), 2)
    tail_up_48h_pct = tail_fallback
    tail_dn_48h_pct = tail_fallback
    if len(c4h) >= 30 and len(h4h) == len(c4h) and len(l4h) == len(c4h):
        lo_tail = max(0, len(c4h) - 180)
        cw = c4h[lo_tail:]
        hw = h4h[lo_tail:]
        lw = l4h[lo_tail:]
        if len(cw) >= 30:
            hi_fwd = np.lib.stride_tricks.sliding_window_view(hw[1:], 12).max(axis=1)
            lo_fwd = np.lib.stride_tricks.sliding_window_view(lw[1:], 12).min(axis=1)
            base_w = cw[: len(hi_fwd)]
            vb = base_w > 0
            if np.any(vb):
                tail_up_48h_pct = round(float(np.percentile((hi_fwd[vb] / base_w[vb] - 1.0) * 100.0, 95)), 2)
                tail_dn_48h_pct = round(float(np.percentile((1.0 - lo_fwd[vb] / base_w[vb]) * 100.0, 95)), 2)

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
        "tail_up_48h_pct": tail_up_48h_pct,
        "tail_dn_48h_pct": tail_dn_48h_pct,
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
    low_float_squeeze_risk = False
    if cg and cg.get("market_cap") and cg.get("fdv") and cg["market_cap"] > 0:
        fdv_ratio = cg["fdv"] / cg["market_cap"]
        circ = cg.get("circulating_ratio")
        if fdv_ratio >= 3.0 and (circ is None or circ < 0.25):
            low_float_squeeze_risk = True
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
    # Severe bearish catalysts strengthen short thesis (exclude static FDV overhang, ETF/vol decay, earnings, and catastrophic tail-risk events)
    dir_penalty = sum(
        rf["penalty"] for rf in red_flags
        if rf["label"] not in ("Heavy Token Unlock / FDV Overhang", "3x Inverse ETF Perp", "3x Leveraged ETF Decay")
        and not rf["label"].startswith("Imminent Earnings")
    )
    short_catalyst_boost = dir_penalty
    raw_dir = (long_bonus - dir_penalty * 0.7) / 28.0 + 0.35 * news_lex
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
        "low_float_squeeze_risk": low_float_squeeze_risk,
        "ceo_reinstated": ceo_returned,
        "is_inverse": is_inverse,
        "is_leveraged_etf": is_lev,
    }


def effective_funding_8h(pos: dict | None) -> tuple[float | None, bool]:
    """Return (OI-weighted & smoothed 8h funding %, funding_dislocated flag)."""
    pos = pos or {}
    k_f8 = _float(pos.get("kraken_funding_8h_pct"))
    k_pred = _float(pos.get("kraken_predicted_8h_pct"))
    f24 = _float(pos.get("funding_8h_24h_avg_pct"))
    cross_f8 = _float(pos.get("cross_funding_8h_pct"))
    oi_k = float(pos.get("oi_usd_kraken") or 0.0)
    oi_tot = float(pos.get("oi_usd_total") or oi_k or 0.0)

    if k_f8 is not None and f24 is not None:
        k_eff: float | None = 0.65 * k_f8 + 0.35 * f24
    elif k_f8 is not None and k_pred is not None:
        k_eff = 0.65 * k_f8 + 0.35 * k_pred
    else:
        k_eff = k_f8 if k_f8 is not None else f24

    funding_dislocated = bool(
        cross_f8 is not None
        and k_f8 is not None
        and (
            abs(k_f8 - cross_f8) >= 0.05
            or (k_f8 * cross_f8 < 0 and abs(k_f8 - cross_f8) >= 0.03)
            or (oi_k > 0 and oi_tot > 0 and (oi_k / oi_tot) < 0.03 and abs(k_f8 - cross_f8) >= 0.025)
        )
    )
    if cross_f8 is not None and k_eff is not None and oi_tot > 0:
        share = oi_k / oi_tot
        w_k = min(0.05, share) if funding_dislocated else float(np.clip(share, 0.02, 0.25))
        eff_f8: float | None = w_k * k_eff + (1.0 - w_k) * cross_f8
    elif cross_f8 is not None:
        eff_f8 = cross_f8
    else:
        eff_f8 = k_eff
    return eff_f8, funding_dislocated


def compute_perp_market_ctx(bundles: list[dict], fng: dict | int | None, T: float | None = None) -> dict:
    """Cross-sectional context with liquid OI-weighted funding ranks and causal market regime prior."""
    mctx = model.market_ctx(bundles, fng, T)
    eff_map: dict[str, float] = {}
    liq_eff: list[float] = []
    all_eff: list[float] = []
    trds: list[float] = []
    r14s: list[float] = []

    for b in bundles:
        sym = b.get("symbol")
        if not sym:
            continue
        eff_f8, _ = effective_funding_8h(b.get("pos") or {})
        vol_usd = float((b.get("tk") or {}).get("volume_usd") or 0.0)
        is_liq = vol_usd >= 150_000.0
        if eff_f8 is not None:
            eff_map[sym] = eff_f8
            all_eff.append(eff_f8)
            if is_liq:
                liq_eff.append(eff_f8)
        tech = b.get("tech") or {}
        inst = b.get("inst") or {}
        if is_liq and tech.get("ok") and effective_asset_class(inst) != "fiat_stablecoin":
            if tech.get("trend_score") is not None:
                trds.append(float(tech["trend_score"]))
            cm = b.get("crash_metrics") or {}
            r14 = cm.get("ret_14d")
            if r14 is None:
                r14 = (tech.get("returns") or {}).get("14d")
            r14s.append(float(r14) if r14 is not None else 0.0)

    dist = sorted(liq_eff if len(liq_eff) >= 6 else all_eff)
    if len(dist) >= 2:
        arr = np.array(dist, dtype=float)
        denom = float(len(arr) - 1)
        for sym, eff_f8 in eff_map.items():
            idx = int(np.searchsorted(arr, eff_f8, side="left"))
            rk_val = float(np.clip(idx / denom, 0.0, 1.0))
            rk_d = mctx["ranks"].setdefault(sym, {})
            rk_d["funding"] = rk_val
            rk_d["eff_funding_8h"] = eff_f8
    else:
        for sym, eff_f8 in eff_map.items():
            mctx["ranks"].setdefault(sym, {})["eff_funding_8h"] = eff_f8

    if len(trds) >= 8:
        mkt_trd = float(np.median(trds))
        mkt_r14 = float(np.median(r14s)) if r14s else 0.0
        mkt_prior = float(np.clip(0.38 * mkt_trd + 0.18 * math.tanh(mkt_r14 / 14.0), -0.50, 0.50))
    else:
        mkt_prior = 0.0
    mctx["mkt_prior"] = round(mkt_prior, 3)
    return mctx


def _bracket_for_side(
    side: str,
    entry: float,
    cm: dict,
    tech: dict,
    sub_regime: str,
    has_active_setup: str | None,
    eac: str = "crypto",
) -> tuple[float, float, float, float, str, str]:
    """Choose noise-resistant (ks, kt, max_hold_h, exp_hold_h, strategy_key, strategy_label)."""
    atr_4h = cm.get("atr_4h") or entry * 0.025
    atr_4h = max(entry * 0.005, min(entry * 0.12, atr_4h))

    # Wider noise-resistant stops; expanded in capitulation / snapback volatility
    base_ks = 2.6 if sub_regime in ("active_capitulation", "relief_snapback") else 2.4
    ks = base_ks
    if side == "long" and cm.get("support"):
        for lv in cm["support"]:
            dist_atr = (entry - lv) / atr_4h
            if 2.0 <= dist_atr <= 3.1:
                ks = dist_atr + 0.25  # place stop slightly beyond structural support
                break
    elif side == "short" and cm.get("resistance"):
        for lv in cm["resistance"]:
            dist_atr = (lv - entry) / atr_4h
            if 2.0 <= dist_atr <= 3.1:
                ks = dist_atr + 0.25  # place stop slightly beyond structural resistance
                break

    min_stop_frac = 0.022 if eac in ("stock", "index", "commodity") else 0.015
    stop_frac = float(np.clip(ks * atr_4h / entry, min_stop_frac, 0.14))
    ks = stop_frac * entry / atr_4h

    # Strategy classification & realistic R:R
    if side == "long":
        if has_active_setup == "capitulation_bounce" or ((cm.get("rsi_4h") or 50) <= 34 and (cm.get("z_5d") or 0) <= -1.2):
            strat, strat_lbl, rr, max_h, exp_h = "capitulation_bounce", "Capitulation Bounce", 2.0, 96.0, 44.0
        elif has_active_setup == "strength_long" or ((tech.get("trend_score") or 0) > 0.2 and (cm.get("rel_7d_bench") or 0) > 2.0):
            strat, strat_lbl, rr, max_h, exp_h = "strength_long", "Crisis Relative Strength", 2.2, 120.0, 52.0
        else:
            strat, strat_lbl, rr, max_h, exp_h = "mean_reversion", "Crash Reversion Long", 2.1, 108.0, 48.0
        if cm.get("resistance"):
            for lv in cm["resistance"]:
                r_dist = (lv - entry) / (stop_frac * entry)
                if 1.8 <= r_dist <= 2.5:
                    rr = r_dist * 0.96
                    break
        rr = float(np.clip(rr, 1.8, 2.4))
    else:
        if has_active_setup == "relief_fade" or (sub_regime == "relief_snapback" and (cm.get("rebound_from_low_7d_pct") or 0) >= 8.0):
            strat, strat_lbl, rr, max_h, exp_h = "relief_fade", "Dead-Cat Relief Fade", 2.0, 96.0, 44.0
        elif has_active_setup == "breakdown_short" or ((cm.get("z_5d") or 0) <= -1.3 and (tech.get("trend_score") or 0) < -0.25):
            strat, strat_lbl, rr, max_h, exp_h = "breakdown_short", "Trend Breakdown Short", 2.1, 108.0, 48.0
        else:
            strat, strat_lbl, rr, max_h, exp_h = "crowded_fade", "Crowded Long / Weak Fade", 2.0, 108.0, 48.0
        if cm.get("support"):
            for lv in cm["support"]:
                r_dist = (entry - lv) / (stop_frac * entry)
                if 1.7 <= r_dist <= 2.3:
                    rr = r_dist * 0.96
                    break
        rr = float(np.clip(rr, 1.8, 2.3))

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
) -> tuple[dict[str, float], float, dict[str, Any]]:
    """Compute the 6 directional pillar biases in [-1, +1] (+ = LONG, - = SHORT) + execution [0, 100]."""
    inst = b["inst"]
    tk = b["tk"]
    eac = effective_asset_class(inst)
    regime = macro.get("perp_regime") or {}
    sub_reg = regime.get("sub_regime", "normal")
    vix_c = (macro.get("vix") or {}).get("close") or 20.0
    rk = (mctx.get("ranks") or {}).get(inst["symbol"], {})
    is_inverse = cat.get("is_inverse", False)
    vol_usd = float(tk.get("volume_usd") or 0.0)
    atr4_pct = float(cm.get("atr_4h_pct") or 2.5)
    cg = b.get("cg") or {}
    dl = b.get("dl") or {}
    cg_rank = cg.get("rank") or 999
    mcap = cg.get("market_cap") or 0.0

    eff_f8, funding_dislocated = effective_funding_8h(pos)
    t_score = float(tech.get("trend_score") or 0.0)
    m_score = float(tech.get("momentum_score") or 0.0)

    # 1. Dislocation & Market Structure (-1 .. +1): rewards orderly sweet spots only
    b_dis = 0.0
    dd = cm.get("dd_from_peak") or 0.0
    z5 = cm.get("z_5d") or 0.0
    z24 = cm.get("z_24h") or 0.0
    reb7 = cm.get("rebound_from_low_7d_pct") or 0.0
    rsi1d = cm.get("rsi_1d") or 50.0
    rsi4 = cm.get("rsi_4h") or 50.0
    pir = cm.get("pos_in_range") if cm.get("pos_in_range") is not None else 50.0
    ret24 = cm.get("ret_24h") or 0.0
    ret7 = cm.get("ret_7d") or 0.0
    vs_ema4 = cm.get("vs_ema20_4h_atr")
    vs_sma50 = cm.get("vs_sma50_1d_pct")
    if not is_inverse:
        sma50_ok = vs_sma50 is None or (-32.0 <= vs_sma50 <= -2.0)
        if -60.0 <= dd <= -10.0 and sma50_ok and rsi1d >= 28.0 and (vs_ema4 is None or vs_ema4 < 1.3) and ret24 < 6.0:
            if 4.0 <= reb7 <= 16.0 and 42.0 <= rsi4 <= 62.0:
                fade = 0.45 * (1.15 if sub_reg == "relief_snapback" else 1.0)
                b_dis -= fade
            elif z5 <= -1.0 and t_score < -0.25 and pir >= 8.0 and reb7 >= 2.0:
                b_dis -= 0.45
            elif t_score < -0.25 and pir >= 10.0:
                b_dis -= 0.25
        if t_score >= 0.40 and m_score >= 0.0 and pir >= 30.0 and ret7 < 38.0 and z5 < 3.2:
            b_dis += 0.40
        if eac in ("stock", "index", "commodity") and dd > -8.0 and ret7 > 1.0:
            b_dis += 0.15
        if (
            dd <= -15.0
            and eff_f8 is not None
            and eff_f8 <= -0.06
            and vol_usd >= 1_000_000
            and atr4_pct < 5.0
            and (eac != "crypto" or cg_rank <= 25 or mcap >= 5e9)
        ):
            b_dis += 0.30
    else:
        if z24 <= -1.8:
            b_dis -= 0.25
    b_dis = float(np.clip(b_dis, -1.0, 1.0))

    # 2. Derivatives Positioning & OI-Weighted Smoothed Funding (-1 .. +1)
    pos_s = float(pos.get("score") or 0.0)
    rk_f = rk.get("funding")
    oi_k = float(pos.get("oi_usd_kraken") or 0.0)
    oi_tot = float(pos.get("oi_usd_total") or oi_k or 0.0)

    b_pos = pos_s * 0.55
    if eff_f8 is not None:
        b_pos += -0.65 * math.tanh(eff_f8 / 0.06)
    if rk_f is not None and not (funding_dislocated and oi_k < 500_000):
        b_pos += (0.5 - rk_f) * 0.50
    thin_share = (0.0 < oi_k < 500_000) or (oi_tot > 0.0 and (oi_k / oi_tot) < 0.05)
    if pos_s >= 0.20 and b_pos < 0.0 and thin_share:
        b_pos = max(b_pos, -0.10)
    elif pos_s <= -0.20 and b_pos > 0.0 and thin_share:
        b_pos = min(b_pos, 0.10)
    b_pos = float(np.clip(b_pos, -1.0, 1.0))

    # 3. Multi-timeframe Technicals (-1 .. +1)
    agree = float(tech.get("tf_agreement") or 0.5)
    b_tech = (0.55 * t_score + 0.25 * m_score + 0.20 * float(np.clip(z5 / 2.5, -1.0, 1.0))) * (0.75 + 0.25 * agree)
    if b_tech < 0.0 and ((vs_sma50 is not None and vs_sma50 <= -32.0) or rsi1d <= 27.0 or (vs_ema4 is not None and vs_ema4 <= -1.8)):
        b_tech *= 0.40
    if b_tech > 0.0 and (ret7 >= 40.0 or z5 >= 3.8):
        b_tech *= 0.40
    lv = tech.get("levels") or {}
    sup_atr = lv.get("support_atr")
    res_atr = lv.get("resistance_atr")
    if sup_atr is not None and sup_atr <= 0.8 and t_score > -0.4:
        b_tech += 0.15
    if res_atr is not None and res_atr <= 0.8 and ret24 < 8.0 and (vs_ema4 is None or vs_ema4 < 1.5):
        b_tech -= 0.15
    b_tech = float(np.clip(b_tech, -1.0, 1.0))

    # 4. Fundamentals & Asset Quality (-1 .. +1; FDV/low-float handled as long-only hazard, not short boost)
    b_fund = 0.0
    eq_score = b.get("equity_score") or {}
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
        rel7 = cm.get("rel_7d_bench") or 0.0
        if cg_rank <= 15 or mcap >= 10e9:
            b_fund += 0.25
        b_fund += float(np.clip(rel7 / 22.0, -0.35, 0.35))
        if dl and dl.get("tvl_change_7d") is not None:
            b_fund += float(np.clip(dl["tvl_change_7d"] / 30.0, -0.25, 0.25))
    b_fund = float(np.clip(b_fund, -1.0, 1.0))

    # 5. Empirical Regime + 48h Tail-Survival + Active Setup (-1 .. +1)
    crash_bt = b.get("_crash_bt") or {}
    std_bt = (b.get("_bt") or {}).get("4h") or {}

    def best_emp_r(side: str) -> tuple[float, str | None, dict]:
        best_r = 0.0
        active_nm = None
        best_sh: dict = {}
        for k_nm in ("capitulation_bounce", "strength_long") if side == "long" else ("relief_fade", "breakdown_short"):
            key = f"{k_nm}:{side}"
            st = crash_bt.get(key) or {"n": 0}
            if st.get("active"):
                sh = shrink_crash_perp_backtest(st, pooled_crash_bt.get(key), "setup")
                if active_nm is None or sh["expectancy_r"] > best_r:
                    active_nm = k_nm
                    best_r = sh["expectancy_r"]
                    best_sh = sh
        for k_nm in ("trend_pullback", "mean_reversion"):
            key = f"{k_nm}:{side}"
            st = std_bt.get(key) or {"n": 0}
            if st.get("active"):
                sh = setups.shrunk(st, (pooled_setups.get("4h") or {}).get(key), "setup")
                if not best_sh or sh["expectancy_r"] > best_r:
                    best_r = sh["expectancy_r"]
                    best_sh = sh
        return best_r, active_nm, best_sh

    emp_r_l, act_l, sh_l = best_emp_r("long")
    emp_r_s, act_s, sh_s = best_emp_r("short")
    mkt_prior = float(mctx.get("mkt_prior") or 0.0)
    tail_up = float(cm.get("tail_up_48h_pct") or 12.0)
    tail_dn = float(cm.get("tail_dn_48h_pct") or 12.0)
    tail_sym = float(np.clip((tail_up - tail_dn) / 32.0, -0.25, 0.25))
    active_delta = float(np.clip((emp_r_l - emp_r_s) * 0.5, -0.20, 0.20))
    b_emp = float(np.clip(mkt_prior + tail_sym + active_delta, -0.75, 0.75))

    # 6. Catalysts & News (-1 .. +1)
    b_cat = float(cat.get("directional_bias") or 0.0)

    # 7. Execution & Liquidity Score (0 .. 100)
    spread_pct = (tk.get("spread_frac") or 0.003) * 100.0
    oi_usd = float(pos.get("oi_usd_total") or oi_k or 0.0)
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
    if 0.0 < oi_k < 100_000 and vol_usd < 2_000_000:
        exec_score -= 14.0
    if atr4_pct <= 2.5:
        exec_score += 8.0
    elif atr4_pct <= 4.0:
        exec_score += 3.0
    elif atr4_pct >= 8.0:
        exec_score -= 22.0
    elif atr4_pct >= 5.5:
        exec_score -= 14.0
    elif atr4_pct >= 4.8:
        exec_score -= 7.0
    if (cm.get("ann_vol_30d") or 0.0) >= 120.0:
        exec_score -= 10.0
    if funding_dislocated:
        exec_score -= 8.0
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
    meta = {
        "active_long": act_l,
        "active_short": act_s,
        "sh_long": sh_l,
        "sh_short": sh_s,
        "eff_f8": eff_f8,
        "funding_dislocated": funding_dislocated,
        "mkt_prior": mkt_prior,
    }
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
    liq_buffer = max(2.0, float(regime.get("liq_buffer") or 2.0))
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
        min(settings.leverage_max, (115.0 * vol_lev_factor) / max(22.0, ann_vol)),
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
    eff_f8 = emp_meta.get("eff_f8")
    funding_dislocated = bool(emp_meta.get("funding_dislocated"))
    mkt_prior = float(emp_meta.get("mkt_prior") or 0.0)
    t_score = float(tech.get("trend_score") or 0.0)
    m_score = float(tech.get("momentum_score") or 0.0)
    vs_sma50 = cm.get("vs_sma50_1d_pct")
    rsi_1d = cm.get("rsi_1d")
    vs_ema4 = cm.get("vs_ema20_4h_atr")
    ret_24h = cm.get("ret_24h") or 0.0
    ret_7d = cm.get("ret_7d") or 0.0
    z_5d = cm.get("z_5d") or 0.0
    pir = cm.get("pos_in_range") if cm.get("pos_in_range") is not None else 50.0
    reb7 = cm.get("rebound_from_low_7d_pct") or 0.0
    crash_retrace = cm.get("crash_retrace_pct") if cm.get("crash_retrace_pct") is not None else 50.0
    atr_4h_pct = float(cm.get("atr_4h_pct") or ((tech.get("atr_pct")) if tech.get("ok") else 0.0) or 2.5)
    tail_up = float(cm.get("tail_up_48h_pct") or 12.0)
    tail_dn = float(cm.get("tail_dn_48h_pct") or 12.0)
    cg = b.get("cg") or {}
    cg_rank = cg.get("rank") or 999
    mcap = cg.get("market_cap") or 0.0
    bluechip_neg_fund_ok = bool(
        eff_f8 is not None
        and eff_f8 <= -0.06
        and vol_usd >= 1_000_000
        and atr_4h_pct < 5.0
        and tail_dn < 22.0
        and (eac != "crypto" or cg_rank <= 25 or mcap >= 5e9)
    )
    tradfi_quality_ok = eac in ("stock", "index", "commodity") and float(biases.get("fundamentals") or 0.0) >= 0.05
    eff_funding_hourly = (eff_f8 / 800.0) if eff_f8 is not None else pos.get("kraken_funding_hourly")

    plans: dict[str, dict] = {}
    aligns: dict[str, float] = {}
    w_sum_all = sum(PERP_PILLAR_WEIGHTS.values())
    dir_wsum = sum(PERP_PILLAR_WEIGHTS[k] for k in biases)

    for side in ("long", "short"):
        sgn = 1 if side == "long" else -1
        act_setup = emp_meta["active_long"] if side == "long" else emp_meta["active_short"]
        ks, kt, max_h, exp_h, strat, strat_lbl = _bracket_for_side(side, price, cm, tech, sub_reg, act_setup, eac=eac)
        stop_frac = ks * atr_4h / price
        rr = kt / ks

        align_side = sum(PERP_PILLAR_WEIGHTS[k] * biases[k] * sgn for k in biases) / dir_wsum

        # Side-specific asymmetric hazard penalty (penalizes traps without flipping the opposite side!)
        haz_side = 0.0
        if side == "short":
            if vs_sma50 is not None and vs_sma50 <= -30.0:
                haz_side += min(0.35, (-vs_sma50 - 28.0) / 25.0)
            if rsi_1d is not None and rsi_1d <= 29.0:
                haz_side += min(0.25, (30.0 - rsi_1d) / 18.0)
            if vs_ema4 is not None and vs_ema4 >= 1.5:
                haz_side += min(0.30, (vs_ema4 - 1.3) / 2.2)
            if ret_24h >= 8.0:
                haz_side += min(0.25, (ret_24h - 7.0) / 14.0)
            if eff_f8 is not None and eff_f8 < -0.005:
                haz_side += min(0.30, (-eff_f8) / 0.035)
            if t_score > 0.25:
                haz_side += min(0.35, t_score * 0.45)
            if mkt_prior > 0.18:
                haz_side += (mkt_prior - 0.15) * 0.70
        else:
            if not bluechip_neg_fund_ok:
                if t_score < 0.35:
                    raw_kn = min(0.50, (0.40 - t_score) * 0.65)
                    haz_side += min(0.15, raw_kn) if tradfi_quality_ok else raw_kn
                if m_score < 0.0:
                    haz_side += min(0.25, (-m_score + 0.05) * 0.45)
            if eff_f8 is not None:
                if eac in ("stock", "index", "commodity"):
                    if eff_f8 > 0.015:
                        haz_side += min(0.30, (eff_f8 - 0.015) / 0.04)
                elif eff_f8 > -0.025:
                    haz_side += min(0.40, (eff_f8 + 0.03) / 0.04)
            if ret_7d >= 38.0 or z_5d >= 3.5:
                haz_side += min(0.35, max(0.0, (ret_7d - 35.0) / 35.0) + max(0.0, (z_5d - 3.2) / 3.0))
            if cat.get("low_float_squeeze_risk"):
                haz_side += 0.18
            if eac == "crypto" and mkt_prior < -0.10 and not bluechip_neg_fund_ok:
                haz_side += (-mkt_prior - 0.08) * 0.85

        eff_align = align_side - haz_side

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

        # Honest market-neutral base probabilities calibrated to actual bracket geometry (RR-invariant)
        p_base_win = float(np.clip(0.151 - (rr - 2.0) * 0.075, 0.11, 0.19))
        base_to = 0.392
        base_loss = max(0.35, 1.0 - p_base_win - base_to)
        base_r_to = float(np.clip(0.325 + (rr - 2.0) * 0.20, 0.22, 0.40))

        sh_side = emp_meta["sh_long"] if side == "long" else emp_meta["sh_short"]
        p_emp_side = float(sh_side.get("win_rate") or p_base_win) if sh_side else p_base_win

        delta_p = 0.12 * eff_align + 0.02 * float(np.clip(ranker_r / 0.08, -1.0, 1.0))
        if side == "long" and eac == "crypto":
            # Crypto longs carry structural negative-skew crash/stop-out risk; anchor base win prob conservatively
            delta_p -= 0.008 if (eff_f8 is not None and eff_f8 <= -0.06) else 0.014
        if side == "long" and cat.get("long_penalty", 0.0) >= 24.0:
            delta_p -= 0.05
        if cat.get("event_risk") == "high":
            delta_p -= 0.015
        delta_p = float(np.clip(delta_p, -0.12, 0.14))

        p_win = float(np.clip(p_base_win + delta_p, 0.05, 0.52))
        r_timeout = float(np.clip(base_r_to + 0.22 * eff_align, -0.25, 0.45))
        base_dist = {"win": p_base_win, "loss": base_loss, "timeout": base_to, "r_timeout": r_timeout}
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
            funding_hourly=eff_funding_hourly,
            settings=settings,
            eurusd=eurusd,
            risk_cfg=eff_risk_cfg,
            liq_buffer=liq_buffer,
            max_leverage_override=vol_lev_cap,
        )
        weighted_pillar_sum = sum(
            PERP_PILLAR_WEIGHTS[k] * (exec_score if k == "execution" else _clip(50.0 + sgn * biases[k] * 48.0))
            for k in PERP_PILLAR_WEIGHTS
        ) / w_sum_all
        score_side = round(_clip(weighted_pillar_sum - haz_side * 22.0), 1)
        tail_adv = tail_dn if side == "long" else tail_up
        tail_pen = max(0.0, (tail_adv - 14.0) / 35.0) + max(0.0, (atr_4h_pct - 3.8) / 14.0)
        rank_metric = (
            0.55 * sp["expected_r"]
            + 0.28 * ((score_side - 50.0) / 100.0)
            + 0.17 * ((exec_score - 50.0) / 100.0)
            - 0.10 * tail_pen
        )
        p_green = float(np.clip(sp["p_win"] + sp["p_timeout"] * (0.65 if r_timeout > 0.2 else 0.35), 0.12, 0.78))
        sp.update({
            "strategy": strat,
            "strategy_label": strat_lbl,
            "align_score": round(eff_align, 3),
            "hazard_penalty": round(haz_side, 3),
            "tail_adv_48h_pct": round(tail_adv, 2),
            "rank_metric": round(rank_metric, 4),
            "score_side": score_side,
            "p_cal_win": round(p_base_win, 3),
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
        aligns[side] = eff_align

    # Pick stronger side by tail-risk-adjusted rank metric + net alignment
    best_side = max(
        ("long", "short"),
        key=lambda sd: (plans[sd]["rank_metric"], aligns[sd]),
    )
    best_plan = plans[best_side]
    sgn_best = 1 if best_side == "long" else -1

    # Build per-pillar 0-100 score aligned with best_side
    pillars: dict[str, dict] = {}
    for k in PERP_PILLAR_WEIGHTS:
        if k == "execution":
            p_score = exec_score
            p_bias = 0.0
        else:
            p_bias = biases[k]
            p_score = round(_clip(50.0 + sgn_best * p_bias * 48.0), 1)
        pillars[k] = {"score": p_score, "bias": round(p_bias, 3)}

    score = best_plan["score_side"]

    flags: list[str] = list(best_plan.get("flags") or [])
    spread_pct = (tk.get("spread_frac") or 0.0) * 100.0
    wide_spread = spread_pct >= 0.65
    illiquid = vol_usd < settings.min_volume_usd or best_plan["notional_usd"] > 0.02 * max(vol_usd, 1.0)
    ann_vol_30d = float(cm.get("ann_vol_30d") or 0.0)
    extreme_vol = atr_4h_pct >= 7.5 or ann_vol_30d >= 140.0
    extreme_tail = best_plan["tail_adv_48h_pct"] >= 28.0
    liq_too_close = (best_plan.get("liq_buffer_ratio") or 0.0) < 1.6 or best_plan["stop_pct"] > 14.5
    oi_kraken = float(pos.get("oi_usd_kraken") or 0.0)
    oi_tot = float(pos.get("oi_usd_total") or oi_kraken or 0.0)
    thin_kraken_oi = 0.0 < oi_kraken < 100_000 and vol_usd < 2_000_000
    has_tail_event = bool(cat.get("has_tail_event"))
    cross_f8 = pos.get("cross_funding_8h_pct")
    pos_score = float(pos.get("score") or 0.0)
    global_squeeze_conflict = (
        (best_side == "short" and cross_f8 is not None and cross_f8 <= -0.15 and pos_score >= 0.45)
        or (best_side == "long" and cross_f8 is not None and cross_f8 >= 0.15 and pos_score <= -0.45)
    )

    short_exhausted = best_side == "short" and (
        (vs_sma50 is not None and vs_sma50 <= -35.0)
        or (rsi_1d is not None and rsi_1d <= 25.0)
        or (
            rsi_1d is not None
            and rsi_1d <= 29.0
            and pir <= 8.0
            and reb7 <= 5.0
            and vs_ema4 is not None
            and vs_ema4 <= -1.2
        )
    )
    short_active_squeeze = best_side == "short" and (
        (vs_ema4 is not None and vs_ema4 >= 2.0)
        or ret_24h >= 12.0
        or (crash_retrace >= 75.0 and ret_24h >= 5.0)
    )
    short_crowded_funding = best_side == "short" and eff_f8 is not None and eff_f8 <= -0.015
    short_opp_global_pos = best_side == "short" and (
        pos_score >= 0.25 and ((0.0 < oi_kraken < 500_000) or (oi_tot > 0.0 and (oi_kraken / oi_tot) < 0.05))
    )
    short_low_float_trap = best_side == "short" and bool(
        cat.get("low_float_squeeze_risk") and (vol_usd < 1_000_000 or (0.0 < oi_kraken < 500_000))
    )

    long_blowoff_top = best_side == "long" and (ret_7d >= 45.0 or z_5d >= 4.0)
    long_falling_knife = best_side == "long" and (
        eac == "crypto" and (t_score <= 0.25 or m_score < 0.0) and not bluechip_neg_fund_ok
    )
    long_crowded_funding = best_side == "long" and (
        eff_f8 is not None and eff_f8 > (0.015 if eac in ("stock", "index", "commodity") else -0.025)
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
            f"Extreme 4h volatility ({atr_4h_pct:.1f}% ATR / {ann_vol_30d:.0f}% ann. vol) exceeds safe leverage stop range"
        )
    if extreme_tail:
        flags.append(
            f"Extreme 48h historical tail excursion ({best_plan['tail_adv_48h_pct']:.1f}% 95th-pct) carries severe gap/liquidation risk"
        )
    if liq_too_close:
        flags.append(
            f"Stop distance ({best_plan['stop_pct']:.1f}%) or liquidation buffer ({best_plan.get('liq_buffer_ratio')}x) outside safe limits"
        )
    if has_tail_event:
        flags.append("Active security exploit, trading halt, or insolvency tail event — binary gap risk")
    if global_squeeze_conflict:
        flags.append(
            f"Opposing global positioning (cross funding {cross_f8:+.3f}%/8h, pos score {pos_score:+.2f}) — high squeeze risk"
        )
    if short_exhausted:
        flags.append("Oversold crash-floor exhaustion (deep below 50d SMA / low 1d RSI near range floor) — severe short-squeeze risk")
    if short_active_squeeze:
        flags.append("Active short squeeze (+24h / extended above 4h EMA) — do not step in front of vertical momentum")
    if short_crowded_funding:
        flags.append(f"Effective funding is negative ({eff_f8:+.3f}%/8h) — shorts are crowded and paying longs")
    if short_opp_global_pos:
        flags.append("Global positioning is bullish while Kraken OI share is thin — local funding distortion risk")
    if short_low_float_trap:
        flags.append("Low-float / high-FDV token with thin liquidity — elevated vertical short-squeeze risk")
    if long_blowoff_top:
        flags.append("Parabolic 7d / 5d z-score blow-off extension — high pullback & liquidation risk for longs")
    if long_falling_knife:
        flags.append("Active downtrend without blue-chip negative-funding squeeze fuel — falling-knife long blocked")
    if long_crowded_funding:
        if eac == "crypto":
            flags.append(f"Effective funding ({eff_f8:+.3f}%/8h) lacks negative-funding squeeze edge for leveraged crypto longs")
        else:
            flags.append(f"Effective funding ({eff_f8:+.3f}%/8h) is unfavourable for leveraged longs")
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
    if extreme_tail:
        risk_blockers.append("extreme 48h tail risk")
    if liq_too_close:
        risk_blockers.append("tight liquidation buffer")
    if wide_spread:
        risk_blockers.append(f"wide spread ({spread_pct:.2f}%)")
    if illiquid or thin_kraken_oi:
        risk_blockers.append("thin Kraken liquidity")
    if short_exhausted:
        risk_blockers.append("oversold floor exhaustion")
    if short_active_squeeze:
        risk_blockers.append("active short squeeze")
    if short_crowded_funding:
        risk_blockers.append("negative funding short crowd")
    if short_opp_global_pos:
        risk_blockers.append("bullish global positioning vs thin Kraken OI")
    if short_low_float_trap:
        risk_blockers.append("low-float squeeze trap")
    if long_blowoff_top:
        risk_blockers.append("parabolic blow-off extension")
    if long_falling_knife:
        risk_blockers.append("falling-knife downtrend")
    if long_crowded_funding:
        risk_blockers.append("insufficient negative funding edge on crypto long" if eac == "crypto" else "positive funding drag on long")

    crypto_long_strong_ok = (
        best_side != "long"
        or eac != "crypto"
        or (
            eff_f8 is not None
            and eff_f8 <= -0.03
            and (mkt_prior >= 0.0 or bluechip_neg_fund_ok)
        )
    )
    strong_ok = (
        vol_usd >= 500_000
        and (oi_kraken <= 0.0 or oi_kraken >= 250_000)
        and atr_4h_pct < 5.0
        and ann_vol_30d < 115.0
        and best_plan["tail_adv_48h_pct"] < 22.0
        and spread_pct <= 0.35
        and not funding_dislocated
        and best_plan["hazard_penalty"] <= 0.08
        and crypto_long_strong_ok
        and min(pillars["dislocation"]["score"], pillars["positioning"]["score"], pillars["technical"]["score"]) >= 40.0
    )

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
    elif strong_ok and exp_r >= 0.08 and ev_eur > 0 and score >= 63.0 and align_best >= 0.22:
        tier = "strong_trade"
        tier_reason = (
            f"High-conviction {best_side.upper()} edge ({exp_r:+.2f}R, EV {ev_eur:+.2f} €) with clean liquidity, "
            f"contained 48h tail risk, and multi-pillar consensus"
        )
        rec_side = best_side
    elif exp_r >= 0.04 and ev_eur > 0 and score >= 56.0 and align_best >= 0.14:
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
        "risk_blockers": risk_blockers,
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

    moves = [txt for v, txt in (
        (r24, f"{r24:+.1f}% 24h" if r24 is not None else ""),
        (r7, f"{r7:+.1f}% 7d" if r7 is not None else ""),
        (dd, f"{dd:.1f}% off peak" if dd is not None else ""),
    ) if v is not None] + [f"4h RSI {rsi4 if rsi4 is not None else 'n/a'}"]
    bits = [f"{disp} ({sym}) trades at {plan['entry']:g} ({', '.join(moves)})."]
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
        bears.append(f"Already bounced +{cm['rebound_from_low_7d_pct']:.1f}% from 7d low inside {dd or 0:.1f}% drawdown — vulnerable to relief fade")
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
        "crash_angle": f"Regime {regime}: 7d {r7:+.1f}% vs peak DD {dd:.1f}% (7d rebound {cm.get('rebound_from_low_7d_pct') or 0:+.1f}%)." if r7 is not None and dd is not None else f"Regime {regime}.",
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
    group_side_counts: dict[tuple[str, str], int] = {}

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

        grp = item.get("group") or perp_group_name(item["inst"])
        if group_side_counts.get((grp, side), 0) >= 2:
            skipped.append({
                "symbol": item["symbol"],
                "display": item["display"],
                "reason": f"max 2 {side} positions in {grp}",
            })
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
                        if np.isfinite(r) and r > 0.65:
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
            "group": grp,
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
        group_side_counts[(grp, side)] = group_side_counts.get((grp, side), 0) + 1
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
