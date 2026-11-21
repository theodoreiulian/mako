"""Sampled replay of the Gemini analysis layer.

Replaying Gemini on every historical scan would cost about 0.5 EUR per scan, and any
date before the model's training cutoff can leak (it may remember what happened). So
this module takes a small random sample of historical (ticker, scan) pairs from the
HOLDOUT months only, rebuilds the exact dossier the live scan would have sent at that
moment (prices, technicals, setups, funding, the news and social items available then),
asks Gemini for P(long target first) and P(short target first), and scores both against
what actually happened. The answer tells us how much weight Gemini's probability deserves.
"""

from __future__ import annotations

import asyncio
import random
from dataclasses import replace

import numpy as np

from .. import dossier, model
from ..analysis import setups
from ..config import keys
from ..llm import prompts
from ..llm.gemini import Gemini
from ..net import Fetcher
from . import history as H
from . import replay


def market_text(ctx: dict, btc: dict | None) -> str:
    lines = ["MARKET CONTEXT"]
    if btc:
        tech = btc.get("tech") or {}
        tr = tech.get("trend_score") or 0
        regime = "uptrend (risk-on)" if tr > 0.35 else "downtrend (risk-off)" if tr < -0.35 else "range / chop"
        lines.append(f"  BTC {btc['tk']['price']:.0f}, 24h {btc['tk']['change24h']:+.2f}%, 7d {(tech.get('returns') or {}).get('7d')}%, "
                     f"trend {tr:+.2f}, regime {regime}")
    if ctx.get("fng") is not None:
        lines.append(f"  Fear & Greed {ctx['fng']}")
    return "\n".join(lines)


async def run(n: int = 120, start: str = "2026-08-01", end: str = "2026-11-10", seed: int = 7, model_name: str | None = None,
              budget_usd: float = 1.5, progress=print) -> list[dict]:
    from ..config import load_settings

    s = load_settings()
    model_name = model_name or s.gemini_model
    cfg = replay.ReplayConfig(start=start, end=end, cadence_h=12, settings=s)
    mk = replay.Market()
    times = replay.base_schedule(replay.ReplayConfig(cadence_h=12))  # the full-year schedule phase 1 was cached for
    p1 = replay.phase1(mk, times, s, progress=progress)
    news = replay.NewsIndex(mk)
    fng = H.load_fear_greed()
    rng = random.Random(seed)
    scan_times = [T for T in times if H.ts(start) <= T < H.ts(end)]
    picks: list[tuple[float, str]] = []
    universe_cache: dict[float, list[dict]] = {}
    # Sample tickers that the quant layer rated Trade/Watch: those are where the AI's weight matters.
    while len(picks) < n and scan_times:
        T = rng.choice(scan_times)
        if T not in universe_cache:
            TL = replay.build_universe(mk, p1, news, T, cfg)
            pooled = setups.pool([t["_bt"] for t in TL])
            ctx = model.market_ctx(TL, fng, T)
            for t in TL:
                t["_ctx"] = ctx
                model.build_plans(t, pooled, s, replay.EURUSD)
                model.finalize(t, s, replay.EURUSD)
            universe_cache[T] = TL
        TL = universe_cache[T]
        cand = [t for t in TL if t["final"]["tier"] in ("trade", "watch") and (T, t["symbol"]) not in picks]
        if cand:
            picks.append((T, rng.choice(cand)["symbol"]))
    f = Fetcher()
    gem = Gemini(f, keys().gemini)
    out: list[dict] = []
    sem = asyncio.Semaphore(6)

    async def one(T: float, sym: str):
        TL = universe_cache[T]
        t = next(x for x in TL if x["symbol"] == sym)
        btc = next((x for x in TL if x["symbol"] == "PF_XBTUSD"), None)
        # News items in the dossier say "Nh ago" relative to the scan time, not to today.
        for it in t["news"]:
            it.setdefault("source", "news")
        old_time = dossier.time
        dossier.time = type("Clock", (), {"time": staticmethod(lambda: T)})
        try:
            prompt = dossier.full(t, market_text(t["_ctx"], btc))
        finally:
            dossier.time = old_time
        async with sem:
            if gem.spent_usd > budget_usd:
                return
            try:
                ans, _ = await gem.generate(model_name, prompt, system=prompts.SYSTEM, schema=prompts.TICKER_SCHEMA,
                                            thinking=s.gemini_thinking, max_output=3000)
            except Exception as exc:  # noqa: BLE001
                progress(f"[llm] {sym} failed: {exc}")
                return
        rec = {"T": T, "symbol": sym, "llm": ans, "plans": {}}
        for side, sp in (t.get("sized") or {}).items():
            sp = dict(sp, _spread=t["tk"]["spread_frac"], _mm=t["_inst"].maint_margin)
            res = replay.score_plan(mk, sym, sp, T, replace(s))
            rec["plans"][side] = {"p_quant": sp["p_win"], "p_llm": ans.get(f"p_{side}") if isinstance(ans, dict) else None,
                                  "win": res.get("win"), "r": res.get("r"), "status": res.get("status"), "rr": sp["rr"]}
        out.append(rec)
        if len(out) % 20 == 0:
            progress(f"[llm] {len(out)}/{len(picks)} scored, ${gem.spent_usd:.3f}")

    try:
        await asyncio.gather(*(one(T, sym) for T, sym in picks))
    finally:
        await f.close()
    progress(f"[llm] done: {len(out)} samples, {gem.calls} calls, ${gem.spent_usd:.3f}")
    return out


def evaluate(samples: list[dict]) -> dict:
    rows = [(p["p_quant"], p["p_llm"], float(p["win"]), p["r"], p["rr"], rec["llm"].get("preferred_side"), side)
            for rec in samples for side, p in rec["plans"].items()
            if isinstance(p.get("p_llm"), (int, float)) and p.get("status") in ("target", "stopped", "timeout", "liquidated")]
    if not rows:
        return {"n": 0}
    pq, pl, y, r, rr, pref, side = map(np.array, zip(*rows))
    out = {"n": len(y), "win_rate": round(float(y.mean()), 3),
           "brier_quant": round(float(((pq - y) ** 2).mean()), 4), "brier_llm": round(float(((pl - y) ** 2).mean()), 4)}
    for w in (0.0, 0.15, 0.3, 0.5):
        pb = (1 - w) * pq + w * np.clip(pl, 0.03, 0.92)
        out[f"brier_blend_{w}"] = round(float(((pb - y) ** 2).mean()), 4)
    corr = np.corrcoef(pl - pq, y - pq)[0, 1] if len(y) > 5 else float("nan")
    out["corr_llm_adjustment_vs_surprise"] = round(float(corr), 3)
    m = pref == side
    if m.any():
        out["preferred_side"] = {"n": int(m.sum()), "win_rate": round(float(y[m].mean()), 3), "avg_r": round(float(r[m].mean()), 3)}
    if (~m).any():
        out["not_preferred"] = {"n": int((~m).sum()), "win_rate": round(float(y[~m].mean()), 3), "avg_r": round(float(r[~m].mean()), 3)}
    return out
