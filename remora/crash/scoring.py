"""6-Pillar Top-Down Crash Dip-Buying Quantitative Scoring Engine, Empirical Dip-Bounce
Backtester, Crash Red-Flag NLP, and Deterministic Research Analyst."""

from __future__ import annotations

import re
from typing import Any

import numpy as np

from ..analysis import indicators as ind

# Pillar weights sum to 1.00
PILLAR_WEIGHTS = {
    "dislocation": 0.18,
    "quality": 0.24,
    "valuation": 0.20,
    "technical": 0.18,
    "safety": 0.12,
    "execution": 0.08,
}

# Crash-specific structural red flags vs bullish sympathy/catalyst cues.
CRITICAL_RED_FLAGS: list[tuple[str, re.Pattern, float]] = [
    ("SEC / Accounting Probe", re.compile(r"\b(sec\s+(probe|investigat|inquir|subpoena|enforc)|accounting\s+(probe|issue|irregular|review|restat))\b", re.I), 32.0),
    ("CEO Exit / Governance Crisis", re.compile(r"\b(ceo\s+(resign|step\w*\s+down|ousted|fired)|resign\w*\s+as\s+ceo|leadership\s+crisis|interim\s+ceo)\b", re.I), 24.0),
    ("DOJ / Antitrust / Export Action", re.compile(r"\b(doj\s+(probe|review|su|antitrust)|criminal\s+probe|transshipment|export\s+(ban|curb|restrict))\b", re.I), 14.0),
    ("Guidance Cut / Earnings Miss", re.compile(r"\b(cut\w*\s+(its\s+)?(revenue|profit|sales|eps|full-year|guidance|forecast)|lower\w*\s+guidance|missed\s+(estimates|expectations)|earnings\s+miss)\b", re.I), 18.0),
    ("FDA Delay / Clinical Failure", re.compile(r"\b(fda\s+(delay|reject|hold|complete\s+response)|trial\s+fail)\b", re.I), 22.0),
    ("Dilution / Liquidity Distress", re.compile(r"\b(bankrupt|chapter\s+11|going\s+concern|debt\s+default|emergency\s+offering|margin\s+call)\b", re.I), 30.0),
]

BULLISH_CATALYSTS: list[tuple[str, re.Pattern, float]] = [
    ("Earnings Beat Disconnect", re.compile(r"\b(beat\w*\s+(estimates|expectations|q[1-4])|revenue\s+up\s+\d+%|record\s+revenue|raised\s+guidance)\b", re.I), 8.0),
    ("Analyst Upgrade / Top Pick", re.compile(r"\b(upgrade\w*\s+to\s+buy|overweight|top\s+pick|buy\s+the\s+dip|significantly\s+oversold)\b", re.I), 6.0),
    ("M&A / Buyout Interest", re.compile(r"\b(acquisition\s+talks|buyout|takeover\s+bid|strategic\s+buyer)\b", re.I), 10.0),
    ("Buyback / Dividend Hike", re.compile(r"\b(share\s+(repurchase|buyback)|dividend\s+increase)\b", re.I), 5.0),
]

# Known Nov 2026 idiosyncratic risk overrides (in case RSS headlines momentarily rotate out).
KNOWN_CRASH_WATCHLIST_FLAGS: dict[str, list[tuple[str, float, str]]] = {
    "NVDA": [
        ("SEC / Accounting Probe", 26.0, "Reuters (Nov 20) reported SEC enforcement staff reviewing accounting practices; Senate hearing Dec 3"),
        ("CEO Exit / Governance Crisis", 16.0, "CEO Jensen Huang resigned Nov 12; CFO Colette Kress serving as interim CEO"),
    ],
    "SMCI": [
        ("Historical Governance / Accounting Overhang", 18.0, "Elevated AI server margin & accounting scrutiny during capex reset"),
    ],
    "CRWV": [
        ("Debt-Financed Neocloud Risk", 22.0, "High capex leverage & AI infrastructure financing sensitivity during 5% rate regime"),
    ],
    "NBIS": [
        ("AI Neocloud CapEx Sensitivity", 16.0, "High-beta AI cloud buildout exposure during capex ROI repricing"),
    ],
    "BE": [
        ("Data-Center Permitting Sensitivity", 14.0, "Directly exposed to post-midterm local data-center moratoria"),
    ],
    "ANT": [
        ("Post-IPO Volatility & Steep Losses", 18.0, "Fresh Nov 19 IPO ($83 offer) with $104B 9M accounting loss; price discovery still unfolding"),
    ],
}


def _clip(x: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return float(np.clip(x, lo, hi))


def compute_technicals(ohlc: dict[str, np.ndarray], spy_closes: np.ndarray | None = None) -> dict:
    """Compute crash-focused daily technicals, drawdowns, relative strength, support levels, and capitulation."""
    c, h, l, o, v = ohlc["c"], ohlc["h"], ohlc["l"], ohlc["o"], ohlc["v"]
    n = len(c)
    if n < 5:
        return {"ok": False}

    px = float(c[-1])
    ret = lambda k: round((px / float(c[-k - 1]) - 1.0) * 100.0, 2) if n > k else None
    r1d, r1w, r2w, r1m, r3m, r6m = ret(1), ret(5), ret(10), ret(21), ret(63), ret(126)

    peak_52w = float(np.max(h[-252:])) if n >= 5 else px
    low_52w = float(np.min(l[-252:])) if n >= 5 else px
    peak_60d = float(np.max(h[-min(60, n):]))
    dd_52w = round((px / peak_52w - 1.0) * 100.0, 2) if peak_52w > 0 else 0.0
    dd_60d = round((px / peak_60d - 1.0) * 100.0, 2) if peak_60d > 0 else 0.0
    pos_52w = round((px - low_52w) / (peak_52w - low_52w) * 100.0, 1) if peak_52w > low_52w else 50.0

    sma20 = float(np.mean(c[-20:])) if n >= 20 else None
    sma50 = float(np.mean(c[-50:])) if n >= 50 else None
    sma200 = float(np.mean(c[-200:])) if n >= 200 else None
    rsi14 = ind.last(ind.rsi(c, 14)) if n >= 16 else None
    rsi2 = ind.last(ind.rsi(c, 2)) if n >= 5 else None
    atr14 = ind.last(ind.atr(h, l, c, 14)) if n >= 16 else float(np.mean(h - l))
    atr_pct = round(atr14 / px * 100.0, 2) if (atr14 and px > 0) else 2.5

    # Bollinger position (%B)
    bb_pos = None
    if n >= 20:
        mid, up, lo = ind.bollinger(c, 20, 2.0)
        u_last, l_last = ind.last(up), ind.last(lo)
        if u_last and l_last and u_last > l_last:
            bb_pos = round((px - l_last) / (u_last - l_last), 2)

    # Realized volatility (annualized) & 5-day crash Z-score
    rets = np.diff(np.log(c[-min(126, n):])) if n >= 15 else np.array([])
    daily_vol = float(np.std(rets)) if len(rets) >= 10 else 0.02
    ann_vol = round(daily_vol * np.sqrt(252) * 100.0, 1)
    z_5d = None
    if r1w is not None and daily_vol > 0:
        z_5d = round((r1w / 100.0) / (daily_vol * np.sqrt(5)), 2)

    # Capitulation volume ratio (latest session vs 20d avg)
    vol_ratio = None
    if n >= 21 and np.mean(v[-21:-1]) > 0:
        vol_ratio = round(float(v[-1] / np.mean(v[-21:-1])), 2)

    # Consecutive down days
    down_streak = 0
    for i in range(n - 1, 0, -1):
        if c[i] < c[i - 1]:
            down_streak += 1
        else:
            break

    # Relative performance vs SPY
    rel_1w_spy = None
    beta_est = None
    if spy_closes is not None and len(spy_closes) >= 25 and n >= 25:
        spy_1w = (float(spy_closes[-1]) / float(spy_closes[-6]) - 1.0) * 100.0
        if r1w is not None:
            rel_1w_spy = round(r1w - spy_1w, 2)
        m = min(len(spy_closes), n, 126)
        rs = np.diff(np.log(c[-m:]))
        rm = np.diff(np.log(spy_closes[-m:]))
        var_m = float(np.var(rm))
        if var_m > 1e-10:
            beta_est = round(float(np.cov(rs, rm)[0, 1] / var_m), 2)

    # Structural support & resistance levels (swing lows/highs + SMAs + 52w low)
    sup, res = [], []
    if n >= 30:
        hs, ls = ind.swing_points(h, l, 4, 4)
        sup += [float(l[i]) for i in ls if l[i] < px * 0.995]
        res += [float(h[i]) for i in hs if h[i] > px * 1.005]
    for lv in (sma200, sma50, sma20, low_52w):
        if lv and lv < px * 0.995:
            sup.append(lv)
        elif lv and lv > px * 1.005:
            res.append(lv)
    sup = sorted({round(x, 2) for x in sup}, reverse=True)[:4]
    res = sorted({round(x, 2) for x in res})[:4]

    dist_sma20_atr = round((px - sma20) / atr14, 2) if (sma20 and atr14 and atr14 > 0) else None
    vs_sma50 = round((px / sma50 - 1.0) * 100.0, 2) if sma50 else None
    vs_sma200 = round((px / sma200 - 1.0) * 100.0, 2) if sma200 else None

    return {
        "ok": True,
        "bars": n,
        "price": round(px, 4),
        "ret_1d": r1d,
        "ret_1w": r1w,
        "ret_2w": r2w,
        "ret_1m": r1m,
        "ret_3m": r3m,
        "ret_6m": r6m,
        "peak_52w": round(peak_52w, 2),
        "low_52w": round(low_52w, 2),
        "dd_52w": dd_52w,
        "dd_60d": dd_60d,
        "pos_52w": pos_52w,
        "sma20": round(sma20, 2) if sma20 else None,
        "sma50": round(sma50, 2) if sma50 else None,
        "sma200": round(sma200, 2) if sma200 else None,
        "vs_sma50": vs_sma50,
        "vs_sma200": vs_sma200,
        "dist_sma20_atr": dist_sma20_atr,
        "rsi14": round(rsi14, 1) if rsi14 is not None else None,
        "rsi2": round(rsi2, 1) if rsi2 is not None else None,
        "bb_pos": bb_pos,
        "atr14": round(atr14, 4) if atr14 else None,
        "atr_pct": atr_pct,
        "ann_vol": ann_vol,
        "z_5d": z_5d,
        "vol_ratio": vol_ratio,
        "down_streak": down_streak,
        "rel_1w_spy": rel_1w_spy,
        "beta_est": beta_est,
        "support": sup,
        "resistance": res,
    }


def backtest_dip_bounces(ohlc: dict[str, np.ndarray]) -> dict:
    """Empirical spot dip-bounce study on the stock's own daily history.

    Identifies past sharp dips (RSI14 <= 36 OR 5d return <= -1.6 * weekly_vol)
    spaced at least 5 trading days apart, and measures forward 5d, 10d, and 20d
    returns + win rate + max adverse excursion (MAE).
    """
    c, l = ohlc["c"], ohlc["l"]
    n = len(c)
    if n < 60:
        return {"n": 0}
    rsi = ind.rsi(c, 14)
    rets = np.diff(np.log(c))
    vol_w = float(np.std(rets)) * np.sqrt(5) if len(rets) >= 20 else 0.04
    thresh = -max(0.045, 1.55 * vol_w)

    signals = []
    last_i = -10
    for i in range(20, n - 21):
        if i - last_i < 5:
            continue
        r5 = c[i] / c[i - 5] - 1.0
        if (not np.isnan(rsi[i]) and rsi[i] <= 36.0) or r5 <= thresh:
            signals.append(i)
            last_i = i

    if not signals:
        return {"n": 0}

    out: dict[str, Any] = {"n": len(signals)}
    for h in (5, 10, 20):
        fwd = [(c[i + h] / c[i] - 1.0) * 100.0 for i in signals if i + h < n]
        maes = [(float(np.min(l[i + 1 : i + h + 1])) / c[i] - 1.0) * 100.0 for i in signals if i + h < n]
        if fwd:
            out[f"win_{h}d"] = round(float(np.mean([x > 0 for x in fwd])), 3)
            out[f"med_{h}d_pct"] = round(float(np.median(fwd)), 2)
            out[f"avg_{h}d_pct"] = round(float(np.mean(fwd)), 2)
            out[f"mae_{h}d_pct"] = round(float(np.median(maes)), 2)
    return out


def pool_dip_backtests(items: list[dict]) -> dict:
    """Compute cross-universe empirical dip-bounce base rates for Bayesian shrinkage."""
    n_tot = sum(x.get("n", 0) for x in items)
    if n_tot == 0:
        return {"n": 0, "win_20d": 0.58, "med_20d_pct": 3.5, "win_10d": 0.55, "med_10d_pct": 2.0, "mae_20d_pct": -5.5}
    wsum = lambda k, default: sum(x.get(k, default) * x.get("n", 0) for x in items if x.get("n", 0)) / n_tot
    return {
        "n": n_tot,
        "win_5d": round(wsum("win_5d", 0.53), 3),
        "med_5d_pct": round(wsum("med_5d_pct", 1.2), 2),
        "win_10d": round(wsum("win_10d", 0.56), 3),
        "med_10d_pct": round(wsum("med_10d_pct", 2.2), 2),
        "win_20d": round(wsum("win_20d", 0.60), 3),
        "med_20d_pct": round(wsum("med_20d_pct", 4.0), 2),
        "mae_20d_pct": round(wsum("mae_20d_pct", -5.5), 2),
    }


def shrink_dip_backtest(own: dict, pooled: dict, prior_n: float = 12.0) -> dict:
    n = own.get("n", 0)
    w = n / (n + prior_n) if n > 0 else 0.0
    blend = lambda k, d: round(w * own.get(k, d) + (1 - w) * pooled.get(k, d), 3)
    return {
        "n": n,
        "weight_own": round(w, 2),
        "win_5d": blend("win_5d", 0.53),
        "med_5d_pct": round(w * own.get("med_5d_pct", 1.2) + (1 - w) * pooled.get("med_5d_pct", 1.2), 2),
        "win_10d": blend("win_10d", 0.56),
        "med_10d_pct": round(w * own.get("med_10d_pct", 2.2) + (1 - w) * pooled.get("med_10d_pct", 2.2), 2),
        "win_20d": blend("win_20d", 0.60),
        "med_20d_pct": round(w * own.get("med_20d_pct", 4.0) + (1 - w) * pooled.get("med_20d_pct", 4.0), 2),
        "mae_20d_pct": round(w * own.get("mae_20d_pct", -5.5) + (1 - w) * pooled.get("mae_20d_pct", -5.5), 2),
    }


def detect_crash_catalysts(underlying: str, news_items: list[dict], inst: dict) -> dict:
    """Scan news + known crash watchlist for structural impairment flags vs sympathy dip catalysts."""
    red_flags: list[dict] = []
    bull_cues: list[dict] = []
    seen_red: set[str] = set()
    seen_bull: set[str] = set()

    for label, pen, detail in KNOWN_CRASH_WATCHLIST_FLAGS.get(underlying.upper(), []):
        red_flags.append({"label": label, "penalty": pen, "detail": detail})
        seen_red.add(label)

    for it in news_items or []:
        txt = f"{it.get('title', '')} {it.get('summary', '')}"
        for label, pat, pen in CRITICAL_RED_FLAGS:
            if label not in seen_red and pat.search(txt):
                red_flags.append({"label": label, "penalty": pen, "detail": it.get("title", "")[:140]})
                seen_red.add(label)
        for label, pat, bonus in BULLISH_CATALYSTS:
            if label not in seen_bull and pat.search(txt):
                bull_cues.append({"label": label, "bonus": bonus, "detail": it.get("title", "")[:140]})
                seen_bull.add(label)

    if inst.get("is_leveraged"):
        red_flags.append({
            "label": "Leveraged ETF Volatility Decay",
            "penalty": 28.0,
            "detail": "Daily-rebalanced leveraged ETF decays in VIX 35+ chop; unsuitable as core spot dip hold",
        })
    if "Crypto Proxy" in (inst.get("cohorts") or []):
        red_flags.append({
            "label": "High Crypto / BTC Beta",
            "penalty": 10.0,
            "detail": "Directly coupled to Bitcoin drawdown & leveraged liquidation flows",
        })

    news_lex = round(float(np.mean([n.get("lex", 0.0) for n in news_items[:8]])), 2) if news_items else 0.0
    total_penalty = sum(r["penalty"] for r in red_flags)
    total_bonus = min(18.0, sum(b["bonus"] for b in bull_cues))
    return {
        "red_flags": red_flags,
        "bull_cues": bull_cues,
        "news_lex": news_lex,
        "total_penalty": total_penalty,
        "total_bonus": total_bonus,
        "has_structural_impairment": total_penalty >= 24.0,
    }


def score_ticker(
    bundle: dict,
    macro: dict,
    pooled_bt: dict,
    earnings_cal: dict | None = None,
) -> dict:
    """Evaluate all 6 pillars, assign Crash Archetype & Verdict Tier, and write deterministic thesis."""
    inst = bundle["inst"]
    tech = bundle.get("tech") or {"ok": False}
    summary = bundle.get("summary") or {}
    fin = bundle.get("financials") or {}
    an = bundle.get("analysts") or {}
    bt_raw = bundle.get("_dip_bt") or {"n": 0}
    bt = shrink_dip_backtest(bt_raw, pooled_bt)
    cat = detect_crash_catalysts(bundle["underlying"], bundle.get("news") or [], inst)

    is_etf = bool(inst.get("is_etf"))
    cohorts = inst.get("cohorts") or []
    price = tech.get("price") or bundle.get("underlying_close") or inst.get("kraken_mid") or 0.0

    # --- Pillar 1: Crash Dislocation (0-100) ---
    r1w = tech.get("ret_1w")
    dd52 = tech.get("dd_52w")
    dd60 = tech.get("dd_60d")
    z5 = tech.get("z_5d")

    p1 = 35.0
    if r1w is not None:
        drop_1w = -r1w
        if drop_1w <= 0:
            p1 -= min(20.0, abs(drop_1w) * 3.0)
        elif drop_1w <= 16.0:
            p1 += drop_1w * 2.4  # peaks around +38 pts at -16% 1w crash
        else:
            # Extreme >16% 1w drop: still dislocated, but diminishing reward vs distress
            p1 += 38.4 - min(18.0, (drop_1w - 16.0) * 0.9)
    if dd52 is not None:
        dd = -dd52
        if 8.0 <= dd <= 42.0:
            p1 += min(28.0, (dd - 5.0) * 0.95)
        elif dd > 42.0:
            p1 += max(8.0, 28.0 - (dd - 42.0) * 0.65)
        elif dd > 3.0:
            p1 += (dd - 3.0) * 2.0
    if z5 is not None and z5 < -1.2:
        p1 += min(12.0, (-z5 - 1.2) * 5.0)
    p1 = round(_clip(p1), 1)

    # --- Pillar 2: Fundamental Fortress & Earnings Quality (0-100) ---
    if is_etf:
        # Broad / sector ETFs get structural diversification quality; leveraged ETFs penalized.
        if inst.get("is_leveraged"):
            p2 = 28.0
        elif bundle["underlying"] in ("SPY", "VOO", "VTI", "QQQ", "VUG", "VT", "SMH", "SOXX"):
            p2 = 78.0
        elif bundle["underlying"] in ("GLD", "SGOV", "TBLL", "JPST", "JAAA", "XLE", "ITA", "IWM", "IJR", "VGK"):
            p2 = 72.0
        else:
            p2 = 65.0
    elif inst.get("is_pre_ipo"):
        p2 = 48.0
    else:
        p2 = 50.0
        gm = fin.get("gross_margin_pct")
        om = fin.get("op_margin_pct")
        fcf_m = fin.get("fcf_margin_pct")
        rev_g = fin.get("rev_growth_yoy_pct")
        net_cash = fin.get("net_cash")
        cur_r = fin.get("current_ratio")
        dte = fin.get("debt_to_equity")
        mcap = summary.get("market_cap") or 0.0

        if gm is not None:
            p2 += np.clip((gm - 35.0) * 0.32, -12, 14)
        if om is not None:
            if om < 0:
                p2 -= min(22.0, abs(om) * 0.6 + 6.0)
            else:
                p2 += np.clip((om - 12.0) * 0.45, -6, 14)
        if fcf_m is not None:
            if fcf_m < 0:
                p2 -= min(18.0, abs(fcf_m) * 0.5 + 5.0)
            else:
                p2 += np.clip(fcf_m * 0.45, 0, 14)
        if rev_g is not None:
            p2 += np.clip(rev_g * 0.25, -10, 12)
        if net_cash is not None:
            p2 += 8.0 if net_cash > 0 else (-6.0 if (mcap and abs(net_cash) > 0.25 * mcap) else -2.0)
        if cur_r is not None:
            if cur_r >= 1.5:
                p2 += 5.0
            elif cur_r < 0.9:
                p2 -= 7.0
        if dte is not None and dte > 2.0:
            p2 -= min(10.0, (dte - 2.0) * 3.0)

        # Earnings beat quality
        ea = an.get("earnings") or {}
        beats = ea.get("beats_4q")
        misses = ea.get("misses_4q")
        if beats is not None:
            p2 += beats * 2.5 - (misses or 0) * 5.0

        # Scale & balance-sheet durability bonus for mega-cap compounders
        if mcap >= 200e9:
            p2 += 6.0
        elif mcap >= 50e9:
            p2 += 3.0
        elif 0 < mcap < 3e9:
            p2 -= 6.0

        # Hyperscaler/AI capex squeeze mild awareness (not fatal when FCF stays positive)
        capex_ocf = fin.get("capex_to_ocf_pct")
        if capex_ocf is not None and capex_ocf > 85.0 and (fcf_m is None or fcf_m < 5.0):
            p2 -= 8.0

        p2 = round(_clip(p2), 1)

    # --- Pillar 3: Valuation Margin of Safety (0-100) ---
    tgt = an.get("targets") or {}
    mean_tgt = tgt.get("mean") or summary.get("target_1y_summary")
    low_tgt = tgt.get("low")
    high_tgt = tgt.get("high")
    # Guard against split-unadjusted stale consensus targets (e.g. >4x or <0.15x spot price)
    if price > 0:
        if mean_tgt and (mean_tgt > price * 4.0 or mean_tgt < price * 0.15):
            mean_tgt = low_tgt = high_tgt = None
        if low_tgt and (low_tgt > price * 4.0 or low_tgt < price * 0.10):
            low_tgt = None
        if high_tgt and (high_tgt > price * 5.0 or high_tgt < price * 0.15):
            high_tgt = None
    upside_mean = round((mean_tgt / price - 1.0) * 100.0, 1) if (mean_tgt and price > 0) else None
    upside_low = round((low_tgt / price - 1.0) * 100.0, 1) if (low_tgt and price > 0) else None
    peg_d = an.get("peg") or {}
    pe_fwd = summary.get("pe_forward") or peg_d.get("pe_forward")
    pe_tr = summary.get("pe_trailing") or peg_d.get("pe_trailing") or peg_d.get("pe")
    peg = peg_d.get("peg")
    fcf0 = fin.get("latest_fcf")
    mcap = summary.get("market_cap")
    if pe_tr is None and mcap and mcap > 0 and fin.get("latest_net_income") and fin["latest_net_income"] > 0:
        calc_pe = mcap / fin["latest_net_income"]
        if 1.0 <= calc_pe <= 500.0:
            pe_tr = round(calc_pe, 1)
    fcf_yield = round(fcf0 / mcap * 100.0, 2) if (fcf0 is not None and mcap and mcap > 0) else None

    if is_etf:
        # Valuation proxy for ETFs: drawdown from 52w high + distance below 50d/200d SMA
        p3 = 50.0
        if dd52 is not None:
            p3 += np.clip((-dd52 - 4.0) * 1.6, -10, 32)
        if tech.get("vs_sma50") is not None and tech["vs_sma50"] < 0:
            p3 += min(15.0, abs(tech["vs_sma50"]) * 1.2)
        p3 = round(_clip(p3), 1)
    else:
        p3 = 46.0
        if upside_mean is not None:
            p3 += np.clip(upside_mean * 0.75, -18, 28)
        if upside_low is not None:
            # Trading near or below the lowest Wall Street price target is a powerful margin-of-safety signal
            if upside_low >= 0:
                p3 += 14.0
            elif upside_low >= -10:
                p3 += 8.0
            elif upside_low < -30:
                p3 -= 6.0
        if peg is not None and peg > 0:
            if peg <= 1.2:
                p3 += 12.0
            elif peg <= 2.0:
                p3 += 6.0
            elif peg > 3.5:
                p3 -= 10.0
        eff_pe = pe_fwd or pe_tr
        if eff_pe is not None and eff_pe > 0:
            if eff_pe <= 18:
                p3 += 10.0
            elif eff_pe <= 28:
                p3 += 4.0
            elif eff_pe > 55:
                p3 -= 10.0
        elif eff_pe is not None and eff_pe < 0:
            p3 -= 12.0
        if fcf_yield is not None:
            if fcf_yield >= 4.0:
                p3 += 10.0
            elif fcf_yield >= 2.0:
                p3 += 5.0
            elif fcf_yield < 0:
                p3 -= 10.0
        buy_pct = tgt.get("buy_pct")
        if buy_pct is not None and (tgt.get("total") or 0) >= 5:
            p3 += np.clip((buy_pct - 50.0) * 0.18, -8, 8)
        p3 = round(_clip(p3), 1)

    # --- Pillar 4: Technical Capitulation, Support & Empirical Bounce Edge (0-100) ---
    p4 = 42.0
    rsi14 = tech.get("rsi14")
    rsi2 = tech.get("rsi2")
    bb_pos = tech.get("bb_pos")
    vol_ratio = tech.get("vol_ratio")
    vs_sma200 = tech.get("vs_sma200")
    if rsi14 is not None:
        if rsi14 <= 30:
            p4 += 18.0
        elif rsi14 <= 38:
            p4 += 11.0
        elif rsi14 <= 45:
            p4 += 4.0
        elif rsi14 >= 65:
            p4 -= 12.0
    if rsi2 is not None and rsi2 <= 12:
        p4 += 8.0
    if bb_pos is not None and bb_pos <= 0.12:
        p4 += 8.0
    if vol_ratio is not None and vol_ratio >= 1.5 and (tech.get("ret_1d") or 0) < -1.0:
        p4 += min(10.0, (vol_ratio - 1.2) * 5.0)
    # Near or slightly testing 200d SMA support
    if vs_sma200 is not None:
        if -6.0 <= vs_sma200 <= 5.0:
            p4 += 8.0
        elif vs_sma200 < -25.0:
            p4 -= 6.0  # deeply broken trend
    # Empirical shrunk 20d dip-bounce win rate & median bounce
    p4 += np.clip((bt["win_20d"] - 0.50) * 50.0, -12, 16)
    p4 += np.clip(bt["med_20d_pct"] * 1.1, -8, 10)
    p4 = round(_clip(p4), 1)

    # --- Pillar 5: Structural Safety & News Integrity (0-100) ---
    p5 = 82.0 - cat["total_penalty"] + cat["total_bonus"]
    # Earnings landmine check (upcoming earnings within 10 days during high VIX)
    upcoming_earn = (earnings_cal or {}).get(bundle["underlying"])
    if upcoming_earn and upcoming_earn.get("days_away", 99) <= 10:
        p5 -= 8.0
        cat["red_flags"].append({
            "label": f"Earnings in {upcoming_earn['days_away']}d ({upcoming_earn['date']})",
            "penalty": 8.0,
            "detail": "Imminent binary earnings event during heightened VIX regime",
        })
    # Insider buying signal bonus (when deep research has it)
    ins = an.get("insiders") or {}
    if ins.get("buys_3m", 0) >= 2 and ins.get("buys_3m", 0) >= ins.get("sells_3m", 0):
        p5 += 8.0
    p5 = round(_clip(p5), 1)

    # --- Pillar 6: Kraken Spot Liquidity & Top-Down Regime Fit (0-100) ---
    p6 = 60.0
    trad = inst.get("tradability")
    if trad == "online_24_7":
        p6 += 20.0
    elif trad == "spot_market_hours":
        p6 += 10.0
    elif trad == "convert_only":
        p6 += 2.0
    else:
        p6 -= 15.0

    spread = inst.get("kraken_spread_pct")
    if spread is not None:
        if spread <= 0.15:
            p6 += 12.0
        elif spread <= 0.40:
            p6 += 5.0
        elif spread > 1.2:
            p6 -= 14.0
    vol24 = inst.get("kraken_vol_24h_usd") or 0.0
    if vol24 >= 200_000:
        p6 += 10.0
    elif vol24 >= 25_000:
        p6 += 5.0

    # Weekend basis check: penalize paying an excessive weekend premium on Kraken vs Friday close
    basis = bundle.get("weekend_basis_pct")
    if basis is not None:
        if basis <= -0.5:
            p6 += 6.0  # trading at a slight discount to Friday close
        elif basis >= 2.0:
            p6 -= 12.0  # expensive weekend premium; wait for market open

    # Top-down sector alignment
    sec_etf = summary.get("sector_etf")
    sec_info = (macro.get("sector_map") or {}).get(sec_etf or "")
    if sec_info:
        if sec_info.get("role") == "Epicenter / Forced Liquidation" and p2 >= 65 and not cat["has_structural_impairment"]:
            p6 += 6.0  # high-quality sympathy dip in crash epicenter
    p6 = round(_clip(p6), 1)

    pillars = {
        "dislocation": p1,
        "quality": p2,
        "valuation": p3,
        "technical": p4,
        "safety": p5,
        "execution": p6,
    }
    composite = round(sum(pillars[k] * PILLAR_WEIGHTS[k] for k in PILLAR_WEIGHTS), 1)
    if cat["has_structural_impairment"]:
        # Structurally impaired setups (e.g., active SEC probe / CEO exit) cannot outrank clean Strong Buy compounders.
        composite = round(min(67.9, composite * 0.78), 1)

    # --- Crash Archetype & Verdict Tier ---
    archetype = _classify_archetype(bundle["underlying"], inst, tech, pillars, cat, cohorts)
    tier, tier_reason = _classify_tier(composite, tech, pillars, cat, inst)

    # --- Deterministic Equity Research Thesis (works 100% without LLM keys) ---
    narrative = _build_narrative(
        bundle, tech, summary, fin, an, bt, composite, pillars, cat, archetype, tier, tier_reason, upside_mean, upside_low, fcf_yield
    )

    return {
        "score": composite,
        "pillars": pillars,
        "tier": tier,
        "tier_reason": tier_reason,
        "archetype": archetype,
        "catalysts": cat,
        "dip_backtest": bt,
        "valuation_metrics": {
            "upside_mean_pct": upside_mean,
            "upside_low_pct": upside_low,
            "fcf_yield_pct": fcf_yield,
            "pe_trailing": pe_tr,
            "pe_forward": pe_fwd,
            "peg": peg,
            "target_mean": mean_tgt,
            "target_low": low_tgt,
            "target_high": high_tgt,
        },
        "upcoming_earnings": upcoming_earn,
        "narrative": narrative,
    }


def _classify_archetype(underlying: str, inst: dict, tech: dict, pillars: dict, cat: dict, cohorts: list[str]) -> str:
    if inst.get("is_leveraged"):
        return "Leveraged ETF (Decay Risk)"
    if "Safe-Haven / Cash ETF" in cohorts:
        return "Safe-Haven / Ballast ETF"
    if inst.get("is_etf"):
        return "Broad / Sector ETF Reset" if (tech.get("dd_52w") or 0) <= -8 else "Broad / Sector ETF"
    if cat["has_structural_impairment"]:
        return "Idiosyncratic / Governance Risk"
    if "Crypto Proxy" in cohorts:
        return "Crypto-Beta Proxy"
    if "Hyperscaler" in cohorts:
        return "Quality Hyperscaler Reset"
    if "Semiconductors" in cohorts:
        return "Semi Supply-Chain Dislocation"
    if "AI Infra / Power" in cohorts:
        return "AI Infra / High-Beta" if pillars["quality"] < 62 else "AI Infrastructure Compounder"
    if "Cybersecurity" in cohorts:
        return "Cybersecurity Resilience"
    if (tech.get("ret_1w") or 0) > -3.0 and (tech.get("dd_52w") or 0) > -8.0:
        return "Defensive Safe Haven"
    if pillars["quality"] >= 65 and pillars["dislocation"] >= 55:
        return "Oversold Quality Compounder"
    if pillars["dislocation"] >= 60 and pillars["quality"] < 52:
        return "Speculative High-Beta Dip"
    return "Broad Market Equity"


def _classify_tier(score: float, tech: dict, pillars: dict, cat: dict, inst: dict) -> tuple[str, str]:
    dd = tech.get("dd_52w") or 0.0
    r1w = tech.get("ret_1w") or 0.0
    meaningful_dip = dd <= -7.0 or r1w <= -4.5

    if inst.get("is_leveraged"):
        return "avoid", "Daily-reset leveraged ETF suffers volatility decay in VIX 35+ chop"
    if not tech.get("ok"):
        return "avoid", "Insufficient daily price history to validate crash dip edge"
    if cat["has_structural_impairment"]:
        if pillars["dislocation"] >= 65 and pillars["valuation"] >= 55:
            return "speculative", "Deeply oversold, but active idiosyncratic/governance red flags require tactical sizing only"
        return "avoid", "Structural or governance red flags outweigh dip discount"
    if not meaningful_dip and (r1w > -3.0 and dd > -6.0):
        return "defensive", "Held up through the crash; defensive ballast rather than a dislocated dip"
    if score >= 68.0 and pillars["quality"] >= 58.0 and pillars["safety"] >= 62.0 and meaningful_dip:
        return "strong_buy", "High-quality franchise caught in indiscriminate crash selling with strong valuation & bounce support"
    if score >= 58.0 and pillars["quality"] >= 48.0 and pillars["safety"] >= 52.0 and meaningful_dip:
        return "accumulate", "Attractive crash dislocation with solid risk/reward for staggered 3-tranche spot entry"
    if meaningful_dip and pillars["dislocation"] >= 55.0 and score >= 48.0:
        return "speculative", "High-beta oversold bounce candidate with weaker balance sheet or macro sensitivity"
    if pillars["quality"] >= 62.0 and r1w > -5.0:
        return "defensive", "Quality business showing relative strength; monitor for deeper pullback"
    return "avoid", "Unfavorable risk/reward or weak fundamental margin of safety in current regime"


def _build_narrative(
    bundle: dict,
    tech: dict,
    summary: dict,
    fin: dict,
    an: dict,
    bt: dict,
    composite: float,
    pillars: dict,
    cat: dict,
    archetype: str,
    tier: str,
    tier_reason: str,
    upside_mean: float | None,
    upside_low: float | None,
    fcf_yield: float | None,
) -> dict:
    u = bundle["underlying"]
    name = bundle["name"]
    r1w = tech.get("ret_1w")
    dd52 = tech.get("dd_52w")
    rsi14 = tech.get("rsi14")

    tier_lbl = {
        "strong_buy": "Strong Buy Dip",
        "accumulate": "Accumulate Dip",
        "speculative": "Speculative Bounce",
        "defensive": "Defensive Hold",
        "avoid": "Avoid / Falling Knife",
    }.get(tier, tier)

    bits = []
    if r1w is not None and dd52 is not None:
        bits.append(f"{u} fell {r1w:+.1f}% during the crash week and sits {dd52:.1f}% below its 52-week high (RSI-14 {rsi14 if rsi14 is not None else 'n/a'}).")
    bits.append(f"Classified as {archetype} -> {tier_lbl} (Dip Score {composite}/100).")
    bits.append(tier_reason + ".")
    if upside_mean is not None:
        u_txt = f"Street consensus implies {upside_mean:+.1f}% upside"
        if upside_low is not None:
            u_txt += f" (and {upside_low:+.1f}% even to the lowest Wall Street target)"
        bits.append(u_txt + ".")
    if bt.get("n", 0) > 0:
        bits.append(f"Historically across {bt['n']} prior sharp dips, {u} bounced {bt['win_20d']*100:.0f}% of the time over 20 trading days (shrunk median {bt['med_20d_pct']:+.1f}%).")

    bulls, bears = [], []
    if dd52 is not None and dd52 <= -12:
        # r1w is None for very short histories (e.g. 5-bar new listings) even when dd52 is set
        crash_wk = f" ({r1w:+.1f}% in crash week)" if r1w is not None else ""
        bulls.append(f"Meaningful valuation reset: {dd52:.1f}% off 52-week peak{crash_wk}")
    if rsi14 is not None and rsi14 <= 35:
        bulls.append(f"Technically capitulated at daily RSI-14 = {rsi14}" + (f" with {tech['vol_ratio']}x volume spike" if (tech.get("vol_ratio") or 0) >= 1.5 else ""))
    if fin.get("gross_margin_pct") and fin["gross_margin_pct"] >= 50:
        bulls.append(f"High-moat economics: {fin['gross_margin_pct']}% gross margin" + (f", {fin['op_margin_pct']}% operating margin" if fin.get("op_margin_pct") is not None else ""))
    if fin.get("net_cash") and fin["net_cash"] > 0:
        bulls.append(f"Net cash fortress balance sheet (${fin['net_cash']/1e9:.1f}B net cash)")
    if fin.get("fcf_margin_pct") and fin["fcf_margin_pct"] >= 15:
        bulls.append(f"Strong cash generation: {fin['fcf_margin_pct']}% FCF margin" + (f" ({fcf_yield:.1f}% FCF yield)" if fcf_yield else ""))
    if upside_mean is not None and upside_mean >= 18:
        tgt_mean = (an.get("targets") or {}).get("mean") or summary.get("target_1y_summary")
        tgt_txt = f"${tgt_mean:.2f} " if tgt_mean is not None else ""
        bulls.append(f"Analyst consensus target {tgt_txt}implies +{upside_mean:.1f}% recovery")
    ea = an.get("earnings") or {}
    if ea.get("beats_4q", 0) >= 3:
        bulls.append(f"Consistent execution: beat EPS estimates in {ea['beats_4q']}/4 recent quarters (avg {ea.get('avg_surprise_pct', 0):+.1f}%)")
    for c in cat["bull_cues"][:2]:
        bulls.append(f"{c['label']}: {c['detail'][:95]}")

    for rf in cat["red_flags"]:
        bears.append(f"{rf['label']}: {rf['detail'][:110]}")
    if fin.get("net_cash") is not None and fin["net_cash"] < 0 and (summary.get("market_cap") or 0) > 0:
        if abs(fin["net_cash"]) > 0.15 * summary["market_cap"]:
            bears.append(f"Net debt load (${abs(fin['net_cash'])/1e9:.1f}B) increases sensitivity to ~5% Treasury yields")
    if fin.get("fcf_margin_pct") is not None and fin["fcf_margin_pct"] < 0:
        bears.append(f"Negative free cash flow ({fin['fcf_margin_pct']}% FCF margin) raises financing risk in tight markets")
    if tech.get("vs_sma200") is not None and tech["vs_sma200"] < -15:
        bears.append(f"Trading {tech['vs_sma200']:.1f}% below 200-day SMA; overhead supply may slow rebound")
    if bundle.get("weekend_basis_pct") is not None and bundle["weekend_basis_pct"] >= 1.5:
        bears.append(f"Kraken weekend xStock trades at +{bundle['weekend_basis_pct']:.2f}% premium to Friday close — use limit orders or wait for US open")
    bears.append("Near-term macro overhang: Goldman projects $28.6B–$80.6B further CTA selling & Dec 8–9 FOMC rate decision")

    headline = f"{tier_lbl}: {name} ({u}) — {archetype}"
    return {
        "headline": headline[:115],
        "thesis": " ".join(bits),
        "bull_points": bulls[:5],
        "bear_points": bears[:5],
    }
