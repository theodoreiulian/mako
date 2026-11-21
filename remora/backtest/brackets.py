"""Re-score candidate trades under alternative stop / target / holding-time brackets.

Same fill rules as replay.score_plan (15m bars, a same-bar touch counts as the stop,
gaps through the stop fill at the open, real funding charged), vectorised per contract
so a whole year of candidates can be re-scored under dozens of brackets in seconds.
"""

from __future__ import annotations

import numpy as np

STOP_SLIP = 0.0005


def rescore(mk, rows: list[dict], ks: float, kt: float, hold_h: float, taker: float = 0.0005,
            trail: float | None = None) -> dict[str, np.ndarray]:
    """Net R (in units of the new stop distance), target-hit flag and hours held for each
    row under the new bracket. NaN where history is missing.

    rows need: symbol, T, side, entry, stop_pct, ks (the ATR multiple behind stop_pct).
    trail: if set, once price has moved `trail` x stop-distance in favour, the stop moves
    to break-even (a simple, robust trailing rule).
    """
    out = np.full(len(rows), np.nan)
    won = np.full(len(rows), np.nan)
    held = np.full(len(rows), np.nan)
    by_sym: dict[str, list[int]] = {}
    for i, r in enumerate(rows):
        by_sym.setdefault(r["symbol"], []).append(i)
    nb = int(round(hold_h * 4))
    for sym, idx in by_sym.items():
        k = mk.candles[sym]["15m"]
        t, o, h, l, c = k["t"], k["o"], k["h"], k["l"], k["c"]
        n = len(t)
        if n < nb + 2:
            continue
        T = np.array([rows[i]["T"] for i in idx])
        a = np.searchsorted(t, T, side="left")
        ok = (a + nb <= n) & (a < n)
        ok &= np.abs(t[np.minimum(a, n - 1)] - T) < 3600  # first bar must be right after T
        if not ok.any():
            continue
        ii = np.array(idx)[ok]
        a = a[ok]
        entry = np.array([rows[i]["entry"] for i in ii])
        atr = np.array([rows[i]["stop_pct"] / 100 * rows[i]["entry"] / (rows[i].get("ks") or 1.5) for i in ii])
        sgn = np.array([1.0 if rows[i]["side"] == "long" else -1.0 for i in ii])
        spread = np.array([mk.spread.get(sym, 0.001)] * len(ii))
        win = np.arange(nb)[None, :] + a[:, None]
        O, Hh, L, C = o[win], h[win], l[win], c[win]
        sd = ks * atr / entry  # stop distance (fraction)
        stop = entry * (1 - sgn * sd)
        tgt = entry * (1 + sgn * kt * atr / entry)
        up = sgn[:, None] > 0
        hit_s = np.where(up, L <= stop[:, None], Hh >= stop[:, None])
        hit_t = np.where(up, Hh >= tgt[:, None], L <= tgt[:, None])
        if trail:
            be_lvl = entry * (1 + sgn * trail * sd)
            reached = np.where(up, Hh >= be_lvl[:, None], L <= be_lvl[:, None])
            armed = np.maximum.accumulate(reached, axis=1)
            armed_prev = np.concatenate([np.zeros((len(ii), 1), bool), armed[:, :-1]], axis=1)
            hit_be = armed_prev & np.where(up, L <= entry[:, None], Hh >= entry[:, None])
        else:
            hit_be = np.zeros_like(hit_s)
        big = nb + 1
        fs = np.where(hit_s.any(1), hit_s.argmax(1), big)
        ft = np.where(hit_t.any(1), hit_t.argmax(1), big)
        fb = np.where(hit_be.any(1), hit_be.argmax(1), big)
        rr = np.arange(len(ii))
        px = C[:, -1].copy()
        exit_bar = np.full(len(ii), nb - 1)
        # stop (or break-even stop) before / on the same bar as the target
        first_stop = np.minimum(fs, fb)
        is_stop = (first_stop <= ft) & (first_stop < big)
        is_tgt = (ft < first_stop) & (ft < big)
        sb = np.minimum(first_stop, nb - 1)
        stop_lvl = np.where(fb < fs, entry, stop)
        o_at = O[rr, sb]
        gap = np.where(sgn > 0, o_at <= stop_lvl, o_at >= stop_lvl)
        px = np.where(is_stop, np.where(gap, o_at, stop_lvl * (1 - sgn * STOP_SLIP)), px)
        exit_bar = np.where(is_stop, sb, exit_bar)
        tb = np.minimum(ft, nb - 1)
        o_t = O[rr, tb]
        gap_t = np.where(sgn > 0, o_t >= tgt, o_t <= tgt)
        px = np.where(is_tgt, np.where(gap_t, o_t, tgt), px)
        exit_bar = np.where(is_tgt, tb, exit_bar)
        gross = sgn * (px / entry - 1)
        exit_t = t[a + exit_bar] + 900
        fund = np.array([mk.funding_paid(sym, int(sg), T0, T1) for sg, T0, T1 in zip(sgn, t[a], exit_t)])
        net = gross - 2 * taker - spread - fund
        out[ii] = net / sd
        won[ii] = is_tgt.astype(float)
        held[ii] = (exit_t - T[ok]) / 3600
    return {"r": out, "win": won, "hold_h": held}
