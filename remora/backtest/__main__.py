"""Backtest CLI.

    uv run python -m remora.backtest sync                 # download candles + funding (incremental)
    uv run python -m remora.backtest news                 # build/extend the news + social archive
    uv run python -m remora.backtest run --label base     # replay the model over history
    uv run python -m remora.backtest report base          # print the prediction-vs-reality report
    uv run python -m remora.backtest calibrate base       # fit remora/calibration.json from a replay
    uv run python -m remora.backtest events               # per-source news / social event study
"""

from __future__ import annotations

import argparse
import asyncio
import json
import pickle

from . import history, newsarchive, replay, report
from ..config import load_settings

SPLIT = "2026-08-01"  # tune on everything before, judge on everything after


def main() -> None:
    ap = argparse.ArgumentParser(prog="remora.backtest")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sync")
    s.add_argument("--start", default="2025-11-20")
    n = sub.add_parser("news")
    n.add_argument("--start", default="2025-11-17")
    n.add_argument("--parts", default="wp,sitemap,telegram,announce,gnews_outlets,ft,gnews_tickers,bluesky")
    r = sub.add_parser("run")
    r.add_argument("--label", default="run")
    r.add_argument("--start", default="2025-11-20")
    r.add_argument("--end", default="2026-11-14")
    r.add_argument("--cadence", type=int, default=12)
    r.add_argument("--no-news", action="store_true")
    r.add_argument("--params", default="{}", help="JSON overrides for model.Params")
    r.add_argument("--settings", default="{}", help="JSON overrides for Settings")
    r.add_argument("--legacy", action="store_true", help="replay the original (pre-review) model")
    r.add_argument("--calibrated", action="store_true", help="walk-forward outcome calibration (needs a prior replay)")
    r.add_argument("--calibrate-from", default="base0", help="replay whose candidates feed the walk-forward calibration")
    c = sub.add_parser("calibrate")
    c.add_argument("label")
    c.add_argument("--bracket", default="2,6,120", help="ks,kt,hold_h the live plans use (must match model.Params.geometry)")
    sub.add_parser("events")
    p = sub.add_parser("report")
    p.add_argument("label")
    a = ap.parse_args()

    if a.cmd == "sync":
        asyncio.run(history.sync_all(a.start))
        asyncio.run(replay.snapshot_spreads())
    elif a.cmd == "news":
        print(json.dumps(asyncio.run(newsarchive.build(a.start, parts=tuple(a.parts.split(",")))), indent=1))
        print(json.dumps(newsarchive.counts(), indent=1))
    elif a.cmd == "run":
        from ..config import update_settings

        from .. import model
        from . import loop

        st = update_settings(load_settings(), json.loads(a.settings), persist=False)
        params = {**(model.LEGACY if a.legacy else {}), **json.loads(a.params)}
        cfg = replay.ReplayConfig(start=a.start, end=a.end, cadence_h=a.cadence, use_news=not a.no_news,
                                  settings=st, params=params, label=a.label)
        edge = None
        if a.calibrated:
            g = model.Params(**params).geometry or {}
            ks, kt, bars = g.get("4h", (1.5, 3.0, 30))
            prior = loop.rescored_rows(a.calibrate_from, ks, kt, bars * 4)
            t0, t1 = history.ts(a.start), history.ts(a.end)
            edge = loop.Combined(loop.WalkForwardCalibration(prior, t0 + 7 * 86400, t1, step=7 * 86400),
                                 loop.WalkForwardRanker(prior, t0 + 30 * 86400, t1, step=14 * 86400))
        res = replay.run(cfg, edge=edge)
        path = replay.save(res, a.label)
        print_report(res)
        print("saved", path)
    elif a.cmd == "calibrate":
        from . import loop

        ks, kt, hold = (float(x) for x in a.bracket.split(","))
        rows = loop.rescored_rows(a.label, ks, kt, hold)
        out = loop.fit_production(rows)
        cal, rk = out["calibration"], out["ranker"]
        print(f"calibration: {cal['n']} outcomes under {ks:g}/{kt:g} ATR, {hold:g}h; ranker coefs {[round(b, 3) for b in rk['beta']]}")
        for k, g in sorted(cal["groups"].items(), key=lambda kv: -kv[1]["n"]):
            print(f"  {k:28} n={g['n']:7d} win={g['win']:.3f} realised R={g['avg_r']:+.3f}")
    elif a.cmd == "events":
        from . import events

        mk = replay.Market()
        ev = events.collect(mk, replay.NewsIndex(mk))
        print(json.dumps(events.summarize(ev, SPLIT, 72), indent=1))
    elif a.cmd == "report":
        res = pickle.loads((replay.OUT_DIR / f"{a.label}.pkl").read_bytes())
        print_report(res)


def print_report(res: dict) -> None:
    cap = res["config"]["settings"]["capital_eur"]
    split = history.ts(SPLIT)
    for name, t0, t1 in (("ALL", None, None), ("TRAIN", None, split), ("HOLDOUT", split, None)):
        m = report.trade_metrics(res["trades"], res["curve"], cap, t0, t1)
        print(f"{name:8} {report.fmt(m)}")
    m = report.trade_metrics(res["trades"], res["curve"], cap)
    print(json.dumps({k: m.get(k) for k in ("calibration", "by", "pnl_by_month", "outcomes")}, indent=1))


if __name__ == "__main__":
    main()
