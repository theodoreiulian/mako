"""Outcome calibration: what plans like this one actually did.

The setup backtest on a contract's own history is overconfident: in the replay, plans the
scanner rated Trade (predicted 37% target-first) hit 29%, and the highest predicted edges
realised the worst results (winner's curse on noisy backtests). This module replaces that
estimate with the realised outcome rate of past plans with the same setup, timeframe and
side (shrunk toward the side's overall rate), and lets the plan's own backtest move it only
in proportion to the skill that backtest has actually shown (`slope`, fitted, clipped to [0, 1]).

Fitted by the historical replay (python -m remora.backtest calibrate) and stored in
remora/calibration.json. In the replay it is refitted walk-forward, so a decision at T only
uses outcomes that closed before T.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

PATH = Path(__file__).resolve().parent.parent / "calibration.json"
PRIOR_N = 300.0  # pseudo-observations pulling a group toward its side's overall rate


def _key(setup, tf, side) -> str:
    return f"{setup}|{tf}|{side}"


def fit(rows: list[dict], neutral: bool = True, slope_cap: float = 0.0) -> dict:
    """rows: resolved candidates with setup, tf, side, p_emp_win, win, r, out, hold_h, T.

    neutral=True pools longs and shorts of the same setup/timeframe. Without it the table
    learns the market's recent direction (in a falling month shorts "win" 42%), and the
    replay showed that drift reverses and costs money once the regime turns.
    """
    if not rows:
        return {}
    side_of = (lambda r: "any") if neutral else (lambda r: r["side"])
    side_stats = {}
    for sd in sorted({side_of(r) for r in rows}):
        rs = [r for r in rows if side_of(r) == sd]
        side_stats[sd] = _stats(rs)
    groups = {}
    by: dict[str, list[dict]] = {}
    for r in rows:
        by.setdefault(_key(r["setup"], r["tf"], side_of(r)), []).append(r)
    for k, rs in by.items():
        g = _stats(rs)
        prior = side_stats.get(side_of(rs[0]), g)
        w = len(rs) / (len(rs) + PRIOR_N)
        groups[k] = {f: w * g[f] + (1 - w) * prior[f] for f in ("win", "loss", "timeout", "r_timeout", "avg_r", "p_emp", "hold_h")}
        groups[k]["n"] = len(rs)
    # Skill of the contract-level backtest, measured within (month, side, group) cells so a
    # month where one side won everything cannot pass for skill.
    cells: dict[tuple, list[dict]] = {}
    for r in rows:
        cells.setdefault((int(r.get("T", 0) // (30 * 86400)), r["side"], r["setup"], r["tf"]), []).append(r)
    x, y = [], []
    for rs in cells.values():
        if len(rs) < 10:
            continue
        pe = np.array([r.get("p_emp_win") or 0.33 for r in rs])
        w_ = np.array([float(r["win"]) for r in rs])
        x.extend(pe - pe.mean())
        y.extend(w_ - w_.mean())
    x, y = np.array(x), np.array(y)
    raw = float((x * y).sum() / max(1e-9, (x * x).sum())) if len(x) > 100 else 0.0
    # slope_cap = 0 by default: on average the contract's own backtest does carry skill
    # (raw slope ~0.9 within month/side), but the replay showed it fails exactly where it is
    # used, at the top of the ranking (Trade-tier picks realised below their group average).
    slope = float(np.clip(raw, 0.0, slope_cap))
    return {"groups": groups, "sides": side_stats, "slope": slope, "slope_raw": raw, "n": len(rows), "neutral": neutral}


def _stats(rs: list[dict]) -> dict:
    win = np.array([float(r["win"]) for r in rs])
    to = np.array([r["out"] == "timeout" for r in rs], float)
    rr = np.array([r["r"] for r in rs])
    return {"win": float(win.mean()), "timeout": float(to.mean()), "loss": float(1 - win.mean() - to.mean()),
            "r_timeout": float(rr[to > 0].mean()) if to.any() else 0.0, "avg_r": float(np.clip(rr, -3, 6).mean()),
            "p_emp": float(np.mean([r.get("p_emp_win") or 0.33 for r in rs])),
            "hold_h": float(np.mean([r.get("hold_h") or 0.0 for r in rs]))}


class Calibration:
    """Interface shared with the edge model: p_win(row) and probs(row)."""

    def __init__(self, table: dict | None = None, path: Path = PATH):
        if table is None and path.exists():
            table = json.loads(path.read_text())
        self.t = table or None

    @property
    def ok(self) -> bool:
        return bool(self.t and self.t.get("groups"))

    def _group(self, row: dict) -> dict | None:
        sd = "any" if self.t.get("neutral") else row.get("side")
        g = self.t["groups"].get(_key(row.get("setup"), row.get("tf"), sd))
        return g or self.t["sides"].get(sd)

    def probs(self, row: dict) -> dict | None:
        if not self.ok:
            return None
        g = self._group(row)
        if not g:
            return None
        p = g["win"] + self.t["slope"] * ((row.get("p_emp_win") or g["p_emp"]) - g["p_emp"])
        p = float(np.clip(p, 0.02, 0.95))
        rest = max(1e-9, g["loss"] + g["timeout"])
        share_loss = g["loss"] / rest
        return {"win": p, "loss": (1 - p) * share_loss, "timeout": (1 - p) * (1 - share_loss), "r_timeout": g["r_timeout"],
                # Realised all-in R of this kind of plan (fees, spread, gaps, funding included).
                "hold_h": g.get("hold_h"),
                "r_cap": g["avg_r"] + self.t["slope"] * 3 * ((row.get("p_emp_win") or g["p_emp"]) - g["p_emp"])}

    def p_win(self, row: dict) -> float | None:
        pr = self.probs(row)
        return pr["win"] if pr else None
