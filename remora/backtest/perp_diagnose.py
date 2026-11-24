"""Diagnose where the perp recommender's picks win and lose, or compare two replay labels."""
import sys
import numpy as np
from remora.backtest import perp_replay as pr, history

labels = sys.argv[1:] or ["base"]
SPLIT = history.ts("2026-08-01")

if len(labels) >= 2:
    print(f"=== HEAD-TO-HEAD COMPARISON: {' vs '.join(labels)} ===")
    for lbl in labels:
        rep = pr.report(pr.load(lbl))
        print(f"\n--- {lbl} ---")
        for sp_nm in ("ALL", "TRAIN", "HOLDOUT"):
            d = rep[sp_nm]
            for seg in ("book", "rank1", "strong", "recommended", "rec_long", "rec_short"):
                s = d[seg]
                if not s.get("n"):
                    print(f"  {sp_nm:7s} {seg:12s}: n=0")
                else:
                    print(
                        f"  {sp_nm:7s} {seg:12s}: days={s['days']:3d} n={s['n']:5d} "
                        f"dayR={s['day_r']:+.3f} avgR={s['avg_r']:+.3f} predR={s['pred_r']:+.3f} "
                        f"Sh={s['sharpe']:+.2f} m+={s['m_pos']:4s} DD={s['max_dd_pct']:+.1f}% "
                        f"win={s['win']:.2f} st={s['stop']:.2f} mae95={s['mae95_pct']:.1f}% "
                        f"mae20={s['mae20']:.3f} liq={s['liq_nostop']:.4f}"
                    )
    sys.exit(0)

label = labels[0]
res = pr.load(label)
rows = res["rows"]


def agg(xs):
    if not xs:
        return "n=0"
    r = np.array([x["r"] for x in xs])
    stop = np.mean([x["status"] == "stop" for x in xs])
    liq = np.mean([x["liq_nostop"] for x in xs])
    return f"n={len(xs):5d} avgR={r.mean():+.3f} medR={np.median(r):+.2f} green={np.mean(r>0):.2f} stop={stop:.2f} liqNoStop={liq:.3f} predR={np.mean([x['expected_r'] for x in xs]):+.3f}"


def all_side(side, sel=lambda row: True):
    return [{**row["out"][side], "row": row} for row in rows if side in row["out"] and sel(row)]


rec = pr.picks(rows, "rec")
print(f"== {label}: rows={len(rows)}  times={len({r['T'] for r in rows})}")
for nm, s in (("ALL", lambda p: True), ("TRAIN", lambda p: p["row"]["T"] < SPLIT), ("HOLD", lambda p: p["row"]["T"] >= SPLIT)):
    xs = [p for p in rec if s(p)]
    print(f"{nm:5s} rec   {agg(xs)}")
    print(f"{nm:5s}  long {agg([p for p in xs if p['side']=='long'])}")
    print(f"{nm:5s}  short{agg([p for p in xs if p['side']=='short'])}")
    bk = [p for p in pr.picks(rows, 'book') if s(p)]
    print(f"{nm:5s} book  {agg(bk)}")

print("\n-- recommended by strategy")
for st in sorted({p["strategy"] for p in rec}):
    print(f"  {st:22s} {agg([p for p in rec if p['strategy']==st])}")
print("\n-- recommended by tier/side")
for t in ("strong_trade", "tactical_trade"):
    for sd in ("long", "short"):
        print(f"  {t:15s} {sd:5s} {agg([p for p in rec if p['row']['tier']==t and p['side']==sd])}")
print("\n-- recommended by regime")
for g in sorted({p["row"]["regime"] for p in rec}):
    print(f"  {g:22s} {agg([p for p in rec if p['row']['regime']==g])}")
print("\n-- recommended by group")
for g in sorted({p["row"]["group"] for p in rec}):
    print(f"  {g:22s} {agg([p for p in rec if p['row']['group']==g])}")


def buckets(xs, feat, edges, title):
    print(f"\n-- {title}: by {feat}")
    for lo, hi in zip(edges[:-1], edges[1:]):
        sel = [x for x in xs if x["row"].get(feat) is not None and lo <= x["row"][feat] < hi]
        print(f"  [{lo:>7}, {hi:>7})  {agg(sel)}")


recS = [p for p in rec if p["side"] == "short"]
recL = [p for p in rec if p["side"] == "long"]
allS = all_side("short")
allL = all_side("long")
for feat, edges in (
    ("pos_in_range", [-50, 5, 15, 30, 50, 101]),
    ("dd_from_peak", [-100, -70, -55, -40, -25, -10, 1]),
    ("rsi_1d", [0, 25, 30, 35, 45, 55, 101]),
    ("rsi2_1d", [0, 5, 10, 20, 50, 101]),
    ("rsi_4h", [0, 30, 40, 50, 60, 101]),
    ("z_5d", [-9, -2, -1.5, -1, 0, 1, 9]),
    ("ret_7d", [-100, -25, -15, -8, 0, 8, 1000]),
    ("ret_30d", [-100, -40, -25, -10, 0, 1000]),
    ("rebound_from_low_7d_pct", [0, 2, 5, 10, 20, 1000]),
    ("vs_ema20_4h_atr", [-20, -2, -1, 0, 1, 2, 20]),
    ("vs_sma50_1d_pct", [-100, -35, -20, -10, 0, 1000]),
    ("crash_retrace_pct", [-1, 10, 25, 50, 75, 101]),
    ("ann_vol_30d", [0, 50, 80, 110, 150, 1000]),
    ("f8", [-9, -0.01, 0.0, 0.01, 0.03, 9]),
):
    buckets(recS, feat, edges, "REC SHORTS")
    buckets(allS, feat, edges, "ALL SHORT PLANS")
for feat, edges in (("pos_in_range", [-50, 5, 15, 30, 50, 101]), ("rsi_1d", [0, 25, 30, 35, 45, 55, 101]), ("ret_7d", [-100, -25, -15, -8, 0, 8, 1000]), ("dd_from_peak", [-100, -70, -55, -40, -25, -10, 1])):
    buckets(recL, feat, edges, "REC LONGS")
    buckets(allL, feat, edges, "ALL LONG PLANS")

print("\n-- leverage vs adverse excursion of recommended picks (stop-less liquidation risk)")
mae = np.array([p["mae_pct"] for p in rec])
for lev in (2, 3, 5, 7, 10):
    liq_d = (1 / lev - 0.02) * 100
    print(f"  {lev:>2}x (liq ~{liq_d:.0f}% away): {np.mean(mae >= liq_d)*100:.1f}% of picks would be liquidated without a stop")
print("  MAE pct quantiles:", np.percentile(mae, [50, 75, 90, 95, 99]).round(1))
print("\n-- worst recommended picks")
for p in sorted(rec, key=lambda p: p["mae_pct"])[-15:]:
    r = p["row"]
    print(f"  {history.datetime.fromtimestamp(r['T'], history.timezone.utc):%Y-%m-%d %H} {r['display']:8s} {p['side']:5s} {p['strategy']:20s} R={p['r']:+.2f} MAE={p['mae_pct']}% dd={r['dd_from_peak']} pir={r['pos_in_range']} rsi1d={r['rsi_1d']} ret7={r['ret_7d']}")
