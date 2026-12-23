"""Compare what the model predicted with what happened."""

from __future__ import annotations

import math
from datetime import datetime, timezone

import numpy as np


def _d(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")


def max_drawdown(curve: list[tuple[float, float]]) -> float:
    eq = np.array([e for _, e in curve], float)
    if not len(eq):
        return 0.0
    peak = np.maximum.accumulate(eq)
    return float(((eq - peak) / peak).min())


def calibration(p: np.ndarray, y: np.ndarray, edges=(0, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 1.01)) -> list[dict]:
    out = []
    for lo, hi in zip(edges[:-1], edges[1:]):
        m = (p >= lo) & (p < hi)
        if m.sum():
            out.append({"range": f"{lo:.1f}-{min(hi, 1):.1f}", "n": int(m.sum()),
                        "predicted": round(float(p[m].mean()), 3), "actual": round(float(y[m].mean()), 3)})
    return out


def ece(p: np.ndarray, y: np.ndarray, bins: int = 10) -> float:
    if not len(p):
        return float("nan")
    idx = np.clip((p * bins).astype(int), 0, bins - 1)
    e = 0.0
    for b in range(bins):
        m = idx == b
        if m.any():
            e += m.mean() * abs(p[m].mean() - y[m].mean())
    return float(e)


def trade_metrics(trades: list[dict], curve: list[tuple[float, float]], capital0: float, t0: float | None = None,
                  t1: float | None = None) -> dict:
    tr = [x for x in trades if (t0 is None or x["T"] >= t0) and (t1 is None or x["T"] < t1)]
    cv = [c for c in curve if (t0 is None or c[0] >= t0) and (t1 is None or c[0] <= t1)]
    if not cv:
        return {"n": 0}
    start_eq, end_eq = cv[0][1], cv[-1][1]
    days = max(1.0, (cv[-1][0] - cv[0][0]) / 86400)
    out: dict = {
        "from": _d(cv[0][0]), "to": _d(cv[-1][0]), "days": round(days),
        "start_equity": round(start_eq, 2), "end_equity": round(end_eq, 2),
        "return_pct": round((end_eq / start_eq - 1) * 100, 1) if start_eq > 0 else None,
        "max_drawdown_pct": round(max_drawdown(cv) * 100, 1),
        "n": len(tr),
    }
    if start_eq > 0 and end_eq > 0:
        out["cagr_pct"] = round(((end_eq / start_eq) ** (365 / days) - 1) * 100, 1)
    if not tr:
        return out
    pnl = np.array([x["pnl_eur"] for x in tr])
    r = np.array([x["out"]["r"] for x in tr])
    win = np.array([x["out"]["status"] == "target" for x in tr], float)
    prof = (pnl > 0).astype(float)
    p = np.array([x["pred_p_win"] for x in tr])
    pr = np.array([x["pred_r"] for x in tr])
    hold = np.array([x["out"]["hold_h"] for x in tr])
    phold = np.array([x["pred_hold_h"] for x in tr])
    dir_ok = np.array([(x["out"]["exit_px"] - x["entry"]) * (1 if x["side"] == "long" else -1) > 0 for x in tr], float)
    out.update({
        "target_hit_rate": round(float(win.mean()), 3),
        "profitable_rate": round(float(prof.mean()), 3),
        "direction_right_rate": round(float(dir_ok.mean()), 3),
        "predicted_p_win": round(float(p.mean()), 3),
        "brier": round(float(((p - win) ** 2).mean()), 4),
        "ece": round(ece(p, win), 3),
        "avg_r": round(float(r.mean()), 3),
        "predicted_avg_r": round(float(pr.mean()), 3),
        "pnl_eur": round(float(pnl.sum()), 2),
        "avg_pnl_eur": round(float(pnl.mean()), 2),
        "predicted_ev_eur": round(float(np.sum([x["pred_ev_eur"] for x in tr])), 2),
        "avg_hold_h": round(float(hold.mean()), 1),
        "predicted_hold_h": round(float(phold.mean()), 1),
        "liquidations": int(sum(x["out"]["status"] == "liquidated" for x in tr)),
        "outcomes": {s: int(sum(x["out"]["status"] == s for x in tr)) for s in ("target", "stopped", "timeout", "liquidated")},
        "calibration": calibration(p, win),
        "longs": int(sum(x["side"] == "long" for x in tr)),
        "shorts": int(sum(x["side"] == "short" for x in tr)),
    })
    if len(pnl) > 1:
        out["profit_factor"] = round(float(pnl[pnl > 0].sum() / max(1e-9, -pnl[pnl < 0].sum())), 2)
    by = {}
    for key in ("setup", "asset_class", "side", "tf"):
        g: dict = {}
        for x, pp in zip(tr, pnl):
            k = x.get(key) or "?"
            a = g.setdefault(k, {"n": 0, "pnl_eur": 0.0, "wins": 0, "r": 0.0})
            a["n"] += 1
            a["pnl_eur"] += pp
            a["wins"] += x["out"]["status"] == "target"
            a["r"] += x["out"]["r"]
        by[key] = {k: {"n": v["n"], "pnl_eur": round(v["pnl_eur"], 2), "win_rate": round(v["wins"] / v["n"], 3),
                       "avg_r": round(v["r"] / v["n"], 3)} for k, v in sorted(g.items(), key=lambda kv: -kv[1]["n"])}
    out["by"] = by
    months: dict = {}
    for x, pp in zip(tr, pnl):
        m = _d(x["T"])[:7]
        months[m] = round(months.get(m, 0.0) + pp, 2)
    out["pnl_by_month"] = months
    return out


def candidate_metrics(cands: list[dict], t0: float | None = None, t1: float | None = None, only_chosen: bool = True) -> dict:
    c = [x for x in cands if (t0 is None or x["T"] >= t0) and (t1 is None or x["T"] < t1)
         and (not only_chosen or x["chosen_side"])]
    if not c:
        return {"n": 0}
    p = np.array([x["p_win"] for x in c])
    y = np.array([x["win"] for x in c], float)
    r = np.array([x["r"] for x in c])
    er = np.array([x["expected_r"] for x in c])
    out = {"n": len(c), "p_mean": round(float(p.mean()), 3), "win_rate": round(float(y.mean()), 3),
           "avg_r": round(float(r.mean()), 3), "pred_r": round(float(er.mean()), 3), "ece": round(ece(p, y), 3),
           "calibration": calibration(p, y)}
    for tier in ("trade", "watch", "no_edge"):
        m = np.array([x["tier"] == tier for x in c])
        if m.any():
            out[f"tier_{tier}"] = {"n": int(m.sum()), "win_rate": round(float(y[m].mean()), 3),
                                   "avg_r": round(float(r[m].mean()), 3), "pred_r": round(float(er[m].mean()), 3),
                                   "p_mean": round(float(p[m].mean()), 3)}
    return out


def fmt(m: dict) -> str:
    if not m.get("n"):
        return f"{m.get('from', '?')}..{m.get('to', '?')}: no trades (return {m.get('return_pct')}%)"
    return (f"{m['from']}..{m['to']}  trades {m['n']}  return {m['return_pct']:+.1f}%  CAGR {m.get('cagr_pct', float('nan')):+.0f}%  "
            f"maxDD {m['max_drawdown_pct']:.1f}%  target-hit {m['target_hit_rate']:.0%} (pred {m['predicted_p_win']:.0%})  "
            f"profitable {m['profitable_rate']:.0%}  avgR {m['avg_r']:+.2f} (pred {m['predicted_avg_r']:+.2f})  "
            f"PF {m.get('profit_factor', float('nan')):.2f}  liq {m['liquidations']}")


def safe_float(x) -> float | None:
    return float(x) if isinstance(x, (int, float)) and math.isfinite(x) else None
