"""Recommendation journal: replays each past recommendation against what the
market actually did (15-minute candles) and records the outcome in R.
This is how you find out whether the scanner's probabilities are honest."""

from __future__ import annotations

import time

import numpy as np

from . import storage
from .net import Fetcher, safe

FUT = "https://futures.kraken.com"


async def _bars(f: Fetcher, symbol: str, frm: float, to: float) -> np.ndarray | None:
    data = await safe(
        f.get_json(f"{FUT}/api/charts/v1/trade/{symbol}/15m", params={"from": int(frm), "to": int(to)}, ttl=120),
        None,
    )
    rows = (data or {}).get("candles") or []
    if not rows:
        return None
    return np.array([[r["time"] / 1000, r["high"], r["low"], r["close"]] for r in rows], dtype=float)


def replay(rec: dict, bars: np.ndarray, now: float) -> dict | None:
    """Return the outcome, or None if the trade is still running."""
    sgn = 1 if rec["side"] == "long" else -1
    risk = abs(rec["entry"] - rec["stop"])
    if risk <= 0:
        return {"status": "invalid", "r": 0.0, "at": now, "px": rec["entry"], "note": "zero risk"}
    deadline = rec["ts"] + rec["max_hold_h"] * 3600
    # Skip the bar the recommendation was made in (entry happened at its close at the earliest).
    for t, hi, lo, cl in bars:
        if t + 900 <= rec["ts"]:
            continue
        if t > deadline:
            break
        hit_stop = lo <= rec["stop"] if sgn > 0 else hi >= rec["stop"]
        hit_tgt = hi >= rec["target"] if sgn > 0 else lo <= rec["target"]
        if hit_stop:
            return {"status": "stopped", "r": -1.0, "at": t, "px": rec["stop"], "note": "stop hit first"}
        if hit_tgt:
            return {"status": "target", "r": abs(rec["target"] - rec["entry"]) / risk, "at": t, "px": rec["target"],
                    "note": "target hit"}
    if now >= deadline:
        inside = bars[bars[:, 0] <= deadline]
        if not len(inside):
            return None
        px = float(inside[-1, 3])
        return {"status": "timeout", "r": sgn * (px - rec["entry"]) / risk, "at": deadline, "px": px,
                "note": "closed at max holding time"}
    return None


async def evaluate_open(f: Fetcher) -> int:
    closed = 0
    now = time.time()
    for rec in storage.open_recs():
        bars = await _bars(f, rec["symbol"], rec["ts"] - 900, min(now, rec["ts"] + rec["max_hold_h"] * 3600 + 900))
        if bars is None:
            continue
        out = replay(rec, bars, now)
        if out:
            storage.close_rec(rec["id"], out["status"], round(out["r"], 3), out["at"], out["px"], out["note"])
            closed += 1
    return closed


def stats() -> dict:
    recs = storage.all_recs(1000)
    done = [r for r in recs if r["status"] in ("target", "stopped", "timeout")]
    out = {"total": len(recs), "open": sum(1 for r in recs if r["status"] == "open"), "closed": len(done)}
    if done:
        rs = np.array([r["outcome_r"] for r in done])
        out.update({
            "win_rate": round(float(np.mean([r["status"] == "target" for r in done])), 3),
            "avg_r": round(float(rs.mean()), 3),
            "total_r": round(float(rs.sum()), 2),
            "predicted_win_rate": round(float(np.mean([r["p_win"] or 0 for r in done])), 3),
            "predicted_avg_r": round(float(np.mean([r["expected_r"] or 0 for r in done])), 3),
        })
        # Calibration buckets on predicted P(win).
        buckets = []
        for lo, hi in ((0, 0.3), (0.3, 0.4), (0.4, 0.5), (0.5, 1.01)):
            sel = [r for r in done if lo <= (r["p_win"] or 0) < hi]
            if sel:
                buckets.append({"range": f"{lo:.1f}-{min(hi, 1):.1f}", "n": len(sel),
                                "predicted": round(float(np.mean([r["p_win"] for r in sel])), 3),
                                "actual": round(float(np.mean([r["status"] == "target" for r in sel])), 3)})
        out["calibration"] = buckets
    return out
