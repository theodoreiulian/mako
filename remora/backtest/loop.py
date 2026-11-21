"""The improvement loop: learn from replayed outcomes, test variants, keep what wins.

Honesty rules (all enforced here, not left to discipline):
- Walk-forward: a decision at time T is only ever scored by an edge model fitted on
  outcomes that were fully closed before T (an embargo of the longest hold).
- Variants are compared on the TRAIN period only. The HOLDOUT period (after
  backtest.__main__.SPLIT) is evaluated once per finalist, never used for choosing.
- The objective is the prime directive: final equity (compounded return) at the
  user's settings, with drawdown reported alongside.
"""

from __future__ import annotations

import json
import pickle
from dataclasses import replace

import numpy as np

from ..analysis import edge as E
from ..config import Settings
from . import history as H
from . import replay, report

MONTH = 30 * 86400
EMBARGO = 6 * 86400  # longest hold is 5 days (30 x 4h bars)


def usable(rows: list[dict]) -> list[dict]:
    """Rows a model can learn from: real stops (not the dust-volatility guard) and a resolved outcome."""
    return [r for r in rows if (r.get("stop_pct") or 0) >= 0.25 and r["out"] in ("target", "stopped", "timeout", "liquidated")]


class WalkForwardEdge:
    """A sequence of edge models, each fitted only on outcomes closed before its start."""

    def __init__(self, rows: list[dict], first: float, last: float, l2: float = 30.0, step: float = MONTH,
                 min_rows: int = 3000, features: list[str] | None = None, target: str = "win"):
        self.models: list[tuple[float, dict]] = []
        self.T = None
        self.features = features or E.FEATURES
        rows = usable(rows)
        X_all = E.matrix(rows, self.features)
        Tt = np.array([r["T"] for r in rows])
        close = Tt + np.array([r["hold_h"] for r in rows]) * 3600
        y = np.array([float(r["win"]) for r in rows]) if target == "win" else np.array([r["r"] for r in rows])
        t = first
        while t <= last:
            m = close < t - 3600
            if m.sum() >= min_rows:
                mdl = E.fit(X_all[m], y[m], l2=l2)
                mdl["features"] = self.features
                mdl["trained_until"] = t
                mdl["n"] = int(m.sum())
                self.models.append((t, mdl))
            t += step
        self.ok = bool(self.models)

    def set_time(self, T: float) -> None:
        self.T = T

    def current(self) -> dict | None:
        cur = None
        for t, m in self.models:
            if t <= self.T:
                cur = m
        return cur

    def p_win(self, row: dict) -> float | None:
        m = self.current()
        if m is None:
            return None
        x = np.array([[E.features(row)[k] for k in m["features"]]])
        return float(E.predict(m, x)[0])


class WalkForwardCalibration:
    """Calibration tables refitted every `step`, each on outcomes closed before its start."""

    def __init__(self, rows: list[dict], first: float, last: float, step: float = MONTH, min_rows: int = 2000):
        from ..analysis import calibration as CAL

        rows = usable(rows)
        close = np.array([r["T"] + r["hold_h"] * 3600 for r in rows])
        self.models: list[tuple[float, object]] = []
        t = first
        while t <= last:
            sel = [r for r, c in zip(rows, close) if c < t - 3600]
            if len(sel) >= min_rows:
                self.models.append((t, CAL.Calibration(CAL.fit(sel))))
            t += step
        self.T = None
        self.ok = bool(self.models)

    def set_time(self, T: float) -> None:
        self.T = T

    def current(self):
        cur = None
        for t, m in self.models:
            if t <= self.T:
                cur = m
        return cur

    def p_win(self, row: dict) -> float | None:
        m = self.current()
        return m.p_win(row) if m else None

    def probs(self, row: dict) -> dict | None:
        m = self.current()
        return m.probs(row) if m else None


def oos_predictions(rows: list[dict], l2: float, split: float, step: float = MONTH, features=None) -> tuple[np.ndarray, np.ndarray, list]:
    """Out-of-sample P(win) for every usable row before `split` (walk-forward, monthly refits)."""
    rows = sorted(usable(rows), key=lambda r: r["T"])
    first = rows[0]["T"]
    wf = WalkForwardEdge(rows, first + 2 * MONTH, split, l2=l2, step=step, features=features)
    keep, ps = [], []
    for r in rows:
        if r["T"] >= split:
            break
        wf.set_time(r["T"])
        p = wf.p_win(r)
        if p is not None:
            keep.append(r)
            ps.append(p)
    y = np.array([float(r["win"]) for r in keep])
    return np.array(ps), y, keep


def ev_r(p: np.ndarray, rows: list[dict]) -> np.ndarray:
    """Expected R of each row's bracket given P(win), with timeouts at their recorded share."""
    rr = np.array([r["rr"] for r in rows])
    cost = np.array([max(0.0, r.get("cost_r", 0.0)) for r in rows])
    return p * rr - (1 - p) - cost


def run_variant(label: str, params: dict, settings: Settings, mk, p1, news, start: str, end: str,
                edge: WalkForwardEdge | None = None, cadence_h: int = 12) -> dict:
    cfg = replay.ReplayConfig(start=start, end=end, cadence_h=cadence_h, settings=settings, params=params, label=label,
                              use_news=news is not None)
    res = replay.run(cfg, mk=mk, p1=p1, news=news, progress=None, keep_candidates=False, edge=edge)
    return res


def summarize(res: dict, split: float) -> dict:
    cap = res["config"]["settings"]["capital_eur"]
    return {"train": report.trade_metrics(res["trades"], res["curve"], cap, None, split),
            "holdout": report.trade_metrics(res["trades"], res["curve"], cap, split, None),
            "all": report.trade_metrics(res["trades"], res["curve"], cap)}


def load(label: str) -> dict:
    return pickle.loads((replay.OUT_DIR / f"{label}.pkl").read_bytes())


def save_edge(model: dict, path=E.MODEL_PATH) -> None:
    path.write_text(json.dumps(model, indent=1))


__all__ = ["WalkForwardEdge", "oos_predictions", "run_variant", "summarize", "load", "save_edge", "usable", "H", "replace"]


# ------------------------------------------------------------------ bracket study
def with_geometry(rows: list[dict], scored: dict, ks: float, kt: float, hold_h: float) -> list[dict]:
    """Copies of `rows` whose outcome fields describe the (ks, kt, hold) bracket instead."""
    out = []
    for r, rr_, w, h in zip(rows, scored["r"], scored["win"], scored["hold_h"]):
        if not np.isfinite(rr_):
            continue
        atr_pct = r["stop_pct"] / (r.get("ks") or 1.5)
        nr = dict(r)
        nr.update({"r": float(rr_), "win": bool(w), "hold_h": float(h), "rr": kt / ks, "stop_pct": atr_pct * ks,
                   "ks": ks, "kt": kt, "out": "target" if w else "stopped", "max_hold_h": hold_h,
                   "cost_r": r.get("cost_r", 0.0) * (r["stop_pct"] / (atr_pct * ks))})
        out.append(nr)
    return out


def geometry_grid(mk, rows: list[dict], tf: str, grid_ks, grid_kt, holds_h, progress=print) -> list[dict]:
    from . import brackets

    sel = [r for r in rows if r["tf"] == tf]
    res = []
    for hold in holds_h:
        for ks in grid_ks:
            for kt in grid_kt:
                sc = brackets.rescore(mk, sel, ks, kt, hold)
                ok = np.isfinite(sc["r"])
                res.append({"tf": tf, "ks": ks, "kt": kt, "hold_h": hold, "n": int(ok.sum()),
                            "avg_r": float(np.nanmean(sc["r"])), "win": float(np.nanmean(sc["win"])),
                            "avg_hold_h": float(np.nanmean(sc["hold_h"]))})
                if progress:
                    x = res[-1]
                    progress(f"  {tf} ks={ks} kt={kt} hold={hold}h  n={x['n']} win={x['win']:.3f} avgR={x['avg_r']:+.3f}")
    return res


class WalkForwardRanker:
    """Ridge expected-R models refitted every `step` on outcomes closed before each start."""

    def __init__(self, rows: list[dict], first: float, last: float, step: float = MONTH, min_rows: int = 5000,
                 features: list[str] | None = None, l2: float = 100.0):
        self.features = features or E.RANKER_FEATURES
        X = E.matrix(rows, self.features)
        y = np.clip(np.array([r["r"] for r in rows]), -1.5, 4)
        close = np.array([r["T"] + r["hold_h"] * 3600 for r in rows])
        self.models: list[tuple[float, E.Ranker]] = []
        t = first
        while t <= last:
            m = close < t - 3600
            if m.sum() >= min_rows:
                mdl = E.fit_ridge(X[m], y[m], l2)
                mdl["features"] = self.features
                self.models.append((t, E.Ranker(mdl)))
            t += step
        self.T = None
        self.ok = bool(self.models)

    def set_time(self, T: float) -> None:
        self.T = T

    def expected_r(self, row: dict) -> float | None:
        cur = None
        for t, m in self.models:
            if t <= self.T:
                cur = m
        return cur.expected_r(row) if cur else None


Combined = E.Combined


def rescored_rows(label: str, ks: float, kt: float, hold_h: float, tf: str = "4h") -> list[dict]:
    """A replay's candidates, re-scored under the (ks, kt, hold) bracket."""
    from . import brackets

    rows = [r for r in usable(load(label)["candidates"]) if r["tf"] == tf and r["stop_pct"] >= 0.25]
    mk = replay.Market()
    sc = brackets.rescore(mk, rows, ks, kt, hold_h)
    out = with_geometry(rows, sc, ks, kt, hold_h)
    for r in out:
        r["out"] = "target" if r["win"] else ("timeout" if r["hold_h"] >= hold_h - 1 else "stopped")
    return out


def fit_production(rows: list[dict]) -> dict:
    """Write remora/calibration.json and remora/ranker.json from re-scored replay outcomes."""
    from ..analysis import calibration as CAL

    cal = CAL.fit(rows)
    CAL.PATH.write_text(json.dumps(cal, indent=1))
    X = E.matrix(rows, E.RANKER_FEATURES)
    y = np.clip(np.array([r["r"] for r in rows]), -1.5, 4)
    rk = E.fit_ridge(X, y)
    rk["features"] = E.RANKER_FEATURES
    rk["n"] = len(rows)
    E.RANKER_PATH.write_text(json.dumps(rk, indent=1))
    return {"calibration": cal, "ranker": rk}
