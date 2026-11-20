"""Trade setups and a vectorized backtest that measures how each setup actually
played out on this instrument's own recent history.

Each setup is a rule evaluated on every bar (long and short mirrored). For
every past bar where it fired we simulate the exact trade we would recommend:
entry at the close, stop ks*ATR away, target kt*ATR away, exit at market after
H bars. If stop and target sit inside the same bar we assume the stop hit
first. The result is an empirical win rate and expectancy in R (multiples of
the amount risked), net of fees and spread.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from . import indicators as ind


@dataclass(frozen=True)
class SetupSpec:
    name: str
    label: str
    ks: float  # stop distance in ATRs
    kt: float  # target distance in ATRs
    hold: dict  # timeframe -> max bars held


SETUPS = [
    SetupSpec("trend_pullback", "Trend pullback", 1.5, 3.0, {"1h": 24, "4h": 30}),
    SetupSpec("breakout", "Range breakout on volume", 1.5, 3.0, {"1h": 24, "4h": 30}),
    SetupSpec("momentum", "Momentum continuation", 1.5, 3.0, {"1h": 24, "4h": 30}),
    SetupSpec("mean_reversion", "Mean reversion from extreme", 1.5, 2.0, {"1h": 12, "4h": 12}),
    SetupSpec("baseline", "No setup (base rate)", 1.5, 3.0, {"1h": 24, "4h": 30}),
]
SPEC = {s.name: s for s in SETUPS}
TF_HOURS = {"15m": 0.25, "1h": 1.0, "4h": 4.0, "1d": 24.0}
MIN_STOP_FRAC = 0.0025  # ignore bars where the stop would sit <0.25% away (stablecoins, dead markets)


def _shift(x: np.ndarray, k: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if k < len(x):
        out[k:] = x[:-k]
    return out


def _rolling_pctile(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) < n:
        return out
    w = np.lib.stride_tricks.sliding_window_view(x, n)
    out[n - 1:] = (w < w[:, -1:]).mean(axis=1) * 100
    return out


def conditions(k: dict) -> dict[str, dict[str, np.ndarray]]:
    c, h, l, v = k["c"], k["h"], k["l"], k["v"]
    n = len(c)
    e20, e50, e200 = ind.ema(c, 20), ind.ema(c, 50), ind.ema(c, 200)
    if np.isnan(e200).all():  # short history: use a 100 EMA as the slow trend filter
        e200 = ind.ema(c, min(100, max(30, n // 2)))
    rsi = ind.rsi(c, 14)
    _, _, hist = ind.macd(c)
    adx, pdi, mdi = ind.adx(h, l, c, 14)
    atr = ind.atr(h, l, c, 14)
    vavg = ind.sma(v, 20)
    rel_vol = np.divide(v, vavg, out=np.zeros(n), where=vavg > 0)
    dc_hi = _shift(ind.rolling_max(h, 20), 1)
    dc_lo = _shift(ind.rolling_min(l, 20), 1)
    rsi_min5 = _shift(ind.rolling_min(np.nan_to_num(rsi, nan=50), 5), 1)
    rsi_max5 = _shift(ind.rolling_max(np.nan_to_num(rsi, nan=50), 5), 1)
    rsi_prev = _shift(rsi, 1)
    hist_prev = _shift(hist, 1)
    z = np.divide(c - e20, atr, out=np.zeros(n), where=atr > 0)

    with np.errstate(invalid="ignore"):
        up = (e50 > e200) & (c > e200)
        dn = (e50 < e200) & (c < e200)
        cond = {
            "trend_pullback": {
                "long": up & (rsi_min5 < 42) & (rsi > 48) & (rsi > rsi_prev) & (c > e20),
                "short": dn & (rsi_max5 > 58) & (rsi < 52) & (rsi < rsi_prev) & (c < e20),
            },
            "breakout": {
                "long": (c > dc_hi) & (rel_vol >= 1.5),
                "short": (c < dc_lo) & (rel_vol >= 1.5),
            },
            "momentum": {
                "long": (e20 > e50) & (e50 > e200) & (hist > 0) & (hist > hist_prev) & (adx > 25)
                & (pdi > mdi) & (rsi >= 55) & (rsi <= 72),
                "short": (e20 < e50) & (e50 < e200) & (hist < 0) & (hist < hist_prev) & (adx > 25)
                & (mdi > pdi) & (rsi >= 28) & (rsi <= 45),
            },
            "mean_reversion": {
                "long": (z <= -2.5) & (rsi <= 28),
                "short": (z >= 2.5) & (rsi >= 72),
            },
            "baseline": {"long": np.ones(n, bool), "short": np.ones(n, bool)},
        }
    valid = ~np.isnan(atr) & (atr > 0)
    for s in cond.values():
        for side in s:
            s[side] = np.nan_to_num(s[side], nan=0).astype(bool) & valid
    return {"cond": cond, "atr": atr}


def _thin(idx: np.ndarray, gap: int) -> np.ndarray:
    """Drop signals that fire within `gap` bars of the previous kept one."""
    out, last = [], -10**9
    for i in idx:
        if i - last >= gap:
            out.append(i)
            last = i
    return np.array(out, dtype=int)


def simulate(k: dict, atr: np.ndarray, signal: np.ndarray, side: str, ks: float, kt: float,
             hold: int, cost_frac: float) -> dict:
    c, h, l = k["c"], k["h"], k["l"]
    n = len(c)
    if n < hold + 30:
        return {"n": 0}
    sig = signal[: n - hold - 1] & (ks * atr[: n - hold - 1] / c[: n - hold - 1] >= MIN_STOP_FRAC)
    idx = np.where(sig)[0]
    idx = _thin(idx, max(1, hold // 3))
    if len(idx) == 0:
        return {"n": 0}
    hw = np.lib.stride_tricks.sliding_window_view(h[1:], hold)[idx]
    lw = np.lib.stride_tricks.sliding_window_view(l[1:], hold)[idx]
    entry = c[idx]
    a = atr[idx]
    sgn = 1 if side == "long" else -1
    stop = entry - sgn * ks * a
    tgt = entry + sgn * kt * a
    if side == "long":
        hit_s, hit_t = lw <= stop[:, None], hw >= tgt[:, None]
    else:
        hit_s, hit_t = hw >= stop[:, None], lw <= tgt[:, None]
    big = hold + 1
    fs = np.where(hit_s.any(1), hit_s.argmax(1), big)
    ft = np.where(hit_t.any(1), hit_t.argmax(1), big)
    loss = (fs <= ft) & (fs < big)
    win = (ft < fs)
    to = ~(loss | win)
    exit_px = c[idx + hold]
    risk = ks * a
    r_to = sgn * (exit_px - entry) / risk
    cost_r = np.minimum(cost_frac * entry / risk, 2.0)
    R = np.where(win, kt / ks, np.where(loss, -1.0, r_to)) - cost_r
    bars = np.where(win, ft + 1, np.where(loss, fs + 1, hold))
    return {
        "n": int(len(idx)),
        "wins": int(win.sum()),
        "losses": int(loss.sum()),
        "timeouts": int(to.sum()),
        "win_rate": float(win.mean()),
        "loss_rate": float(loss.mean()),
        "timeout_rate": float(to.mean()),
        "avg_r_timeout": float(r_to[to].mean()) if to.any() else 0.0,
        "expectancy_r": float(R.mean()),
        "median_bars_win": float(np.median(bars[win])) if win.any() else None,
        "median_bars": float(np.median(bars)),
        "avg_cost_r": float(cost_r.mean()),
    }


def evaluate(candles: dict, cost_frac: float) -> dict:
    """Backtest every setup on 1h and 4h. Also flags which setups are active now."""
    out: dict = {}
    for tf in ("1h", "4h"):
        k = candles.get(tf)
        if not k or len(k.get("c", [])) < 80:
            continue
        cs = conditions(k)
        tf_out = {}
        for spec in SETUPS:
            hold = spec.hold[tf]
            for side in ("long", "short"):
                sig = cs["cond"][spec.name][side]
                stats = simulate(k, cs["atr"], sig, side, spec.ks, spec.kt, hold, cost_frac)
                # Active if the rule holds on the live bar or the last closed bar.
                stats["active"] = bool(sig[-1] or sig[-2]) if spec.name != "baseline" else False
                tf_out[f"{spec.name}:{side}"] = stats
        tf_out["_atr"] = float(cs["atr"][-1]) if not np.isnan(cs["atr"][-1]) else None
        out[tf] = tf_out
    return out


def pool(all_results: list[dict]) -> dict:
    """Cross-sectional base rates: sum the per-instrument stats for each tf/setup/side."""
    agg: dict = {}
    for res in all_results:
        for tf, d in res.items():
            for key, s in d.items():
                if key.startswith("_") or not s.get("n"):
                    continue
                a = agg.setdefault(tf, {}).setdefault(key, {"n": 0, "wins": 0, "losses": 0, "timeouts": 0, "sum_r": 0.0, "sum_to_r": 0.0})
                a["n"] += s["n"]
                a["wins"] += s["wins"]
                a["losses"] += s["losses"]
                a["timeouts"] += s["timeouts"]
                a["sum_r"] += s["expectancy_r"] * s["n"]
                a["sum_to_r"] += s["avg_r_timeout"] * s["timeouts"]
    out: dict = {}
    for tf, d in agg.items():
        for key, a in d.items():
            n = a["n"]
            out.setdefault(tf, {})[key] = {
                "n": n,
                "win_rate": a["wins"] / n,
                "loss_rate": a["losses"] / n,
                "timeout_rate": a["timeouts"] / n,
                "expectancy_r": a["sum_r"] / n,
                "avg_r_timeout": a["sum_to_r"] / a["timeouts"] if a["timeouts"] else 0.0,
            }
    return out


SHRINK = 20.0  # pseudo-observations borrowed from the pooled base rate
# Backtest trades on one instrument are not independent: they share the same
# regime, so the effective sample is much smaller than the count. The
# unconditional "baseline" mostly measures the window's drift, which persists
# only weakly, so it is discounted hardest.
N_EFF = {"setup": 0.35, "baseline": 0.07}
NEUTRAL = {"win_rate": 0.32, "loss_rate": 0.62, "timeout_rate": 0.06, "expectancy_r": -0.1, "avg_r_timeout": 0.0}


def shrunk(stats: dict, pooled: dict | None, kind: str = "setup") -> dict:
    """Blend a per-instrument estimate with the cross-market base rate (empirical Bayes)."""
    n = stats.get("n", 0) or 0
    if not pooled or pooled.get("n", 0) < 50:
        pooled = NEUTRAL
    elif kind == "baseline":
        # The pooled baseline is itself the market's recent drift: pull it halfway to neutral.
        pooled = {k: 0.5 * pooled.get(k, v) + 0.5 * v for k, v in NEUTRAL.items()}
    n_eff = n * N_EFF.get(kind, 0.35)
    w = n_eff / (n_eff + SHRINK)
    g = lambda key, default=0.0: w * (stats.get(key) if stats.get(key) is not None else default) + (1 - w) * pooled.get(key, default)  # noqa: E731
    return {
        "n": n,
        "weight_own": round(w, 2),
        "win_rate": g("win_rate"),
        "loss_rate": g("loss_rate"),
        "timeout_rate": g("timeout_rate"),
        "avg_r_timeout": g("avg_r_timeout"),
        "expectancy_r": g("expectancy_r"),
        "median_bars_win": stats.get("median_bars_win"),
        "median_bars": stats.get("median_bars"),
    }
