"""Walk-forward replay of the Perpetuals crash recommender (crash/perp_scoring.py).

At each decision time T the live scorer is fed only what existed at T:

- candles sliced to the bars closed before T (same 300 x 4h / 200 x 1d / 168 x 1h windows
  the live scan downloads), so the per-contract crash backtests, the pooled base rates and
  every technical feature are point-in-time;
- Kraken funding: the last hourly rate published before T;
- Fear & Greed: the value published the day before T.

What the replay cannot reproduce (and therefore leaves neutral): cross-venue OI / long-short
/ taker data (only 30 days of history exist), news and AI, VIX/equity-crash macro (the
sub-regime is classified from BTC and Fear & Greed only) and Nasdaq fundamentals for
equity perps. CoinGecko rank/FDV comes from one snapshot taken at sync time (a mild
look-ahead on the fundamentals pillar; FDV/market-cap ratios drift slowly).

Both the LONG and the SHORT plan are simulated forward on 1h bars for every contract, so
alternative selection rules can be evaluated offline without re-running the scorer:
entry at T at the last close, stop-first when stop and target share a bar, gaps fill at the
bar open, funding is charged from the real hourly history, timeout exits at the close.
It also records the maximum adverse excursion over the whole hold, so the replay can say
how often a position *without* its stop would have been liquidated at the plan leverage.
"""

from __future__ import annotations

import json
import math
import os
import pickle
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from typing import Any

import numpy as np

from ..analysis import calibration as cal_mod
from ..analysis import edge as edge_mod
from ..analysis import positioning, setups, technical
from ..config import Settings
from .. import model as core_model
from ..crash import macro as macro_mod
from ..crash import perp_scoring
from ..sources import market as market_src
from . import history

OUT_DIR = history.DATA_DIR / "backtest"
RES = {"1h": 3600, "4h": 14400, "1d": 86400}
WINDOW = {"4h": 300, "1d": 200, "1h": 168}
FIELDS = history.FIELDS

FEATURES = (
    "ret_24h", "ret_3d", "ret_7d", "ret_14d", "ret_30d", "ret_90d", "dd_from_peak", "dd_30d",
    "rebound_from_low_7d_pct", "crash_retrace_pct", "pos_in_range", "z_5d", "z_24h", "rsi_1d",
    "rsi2_1d", "rsi_4h", "rsi_1h", "atr_4h_pct", "atr_1d_pct", "tail_up_48h_pct", "tail_dn_48h_pct",
    "ann_vol_30d", "ann_vol_14d", "vol_expansion_ratio", "vs_ema20_4h_atr", "vs_sma50_1d_pct",
    "vs_sma200_1d_pct", "bb_pos_4h", "vol_ratio_4h", "vol_ratio_1d", "beta_bench", "rel_7d_bench",
    "rel_24h_bench",
)

# ---------------------------------------------------------------- data (per process)

_D: dict[str, Any] = {}


def _load_all() -> None:
    if _D:
        return
    insts = history.load_instruments()
    cand, fund = {}, {}
    for i in insts:
        ks = {tf: history.load_candles(i["symbol"], tf) for tf in ("1h", "4h", "1d")}
        if ks["4h"] is None or ks["1h"] is None or not len(ks["4h"]["t"]):
            continue
        cand[i["symbol"]] = ks
        fund[i["symbol"]] = history.load_funding(i["symbol"])
    cg_path = history.HIST_DIR / "cg_snapshot.json"
    _D["insts"] = [i for i in insts if i["symbol"] in cand]
    _D["cand"] = cand
    _D["fund"] = fund
    _D["fng"] = history.load_fear_greed()
    _D["cg"] = json.loads(cg_path.read_text()) if cg_path.exists() else {}


def _slice(k: dict | None, T: float, tf: str, n: int) -> dict:
    """The last n bars that had fully closed at T."""
    if k is None or not len(k["t"]):
        return {f: np.array([]) for f in FIELDS}
    idx = int(np.searchsorted(k["t"], T - RES[tf], side="right"))
    lo = max(0, idx - n)
    return {f: k[f][lo:idx] for f in FIELDS}


def _funding_at(fd: dict | None, T: float) -> float | None:
    if not fd or not len(fd["t"]):
        return None
    i = int(np.searchsorted(fd["t"], T, side="right")) - 1
    if i < 0 or T - fd["t"][i] > 3 * 3600:
        return None
    return float(fd["r"][i])


def _funding_avg_24h_pct(fd: dict | None, T: float) -> float | None:
    if not fd or not len(fd["t"]):
        return None
    t, r = fd["t"], fd["r"]
    i1 = int(np.searchsorted(t, T, side="right"))
    i0 = int(np.searchsorted(t, T - 24 * 3600, side="left"))
    if i1 - i0 < 4:
        return None
    return float(np.mean(r[i0:i1]) * 8.0 * 100.0)


def _spread_for(vol_usd: float) -> float:
    if vol_usd >= 10e6:
        return 0.0003
    if vol_usd >= 1e6:
        return 0.0008
    if vol_usd >= 150e3:
        return 0.0015
    return 0.004


# ---------------------------------------------------------------- forward simulation

def simulate(k1h: dict, fd: dict | None, T: float, side: str, plan: dict, taker_fee: float, spread: float) -> dict | None:
    """Play one plan forward on 1h bars from T. Returns None if the future is not available yet."""
    t = k1h["t"]
    i0 = int(np.searchsorted(t, T, side="left"))
    hold = int(round(plan["max_hold_h"]))
    if i0 + hold > len(t):
        return None
    sgn = 1 if side == "long" else -1
    e, st, tg, lq = plan["entry"], plan["stop"], plan["target"], plan["liquidation"]
    stop_frac = abs(st / e - 1)
    if stop_frac <= 0:
        return None
    o, h, l, c = k1h["o"], k1h["h"], k1h["l"], k1h["c"]
    status, exit_px, bars = "timeout", float(c[i0 + hold - 1]), hold
    mae = mfe = 0.0
    for j in range(i0, i0 + hold):
        adv = (1 - l[j] / e) if sgn > 0 else (h[j] / e - 1)
        fav = (h[j] / e - 1) if sgn > 0 else (1 - l[j] / e)
        mae, mfe = max(mae, adv), max(mfe, fav)
        if status != "timeout":
            continue
        hit_s = (l[j] <= st) if sgn > 0 else (h[j] >= st)
        hit_t = (h[j] >= tg) if sgn > 0 else (l[j] <= tg)
        if hit_s:
            gap = (o[j] <= st) if sgn > 0 else (o[j] >= st)
            status, exit_px, bars = "stop", float(o[j] if gap else st), j - i0 + 1
        elif hit_t:
            status, exit_px, bars = "target", float(tg), j - i0 + 1
    # Excursion for the whole hold even after the bracket closed: what a stop-less trade suffered.
    paid = 0.0
    if fd is not None and len(fd["t"]):
        m = (fd["t"] >= T) & (fd["t"] < T + bars * 3600)
        paid = float(sgn * fd["r"][m].sum())
    pnl_frac = sgn * (exit_px / e - 1) - 2 * taker_fee - spread - paid
    liq_frac = abs(lq / e - 1) if lq else 1.0
    return {
        "status": status,
        "r": round(pnl_frac / stop_frac, 3),
        "pnl_pct": round(pnl_frac * 100, 3),
        "bars": bars,
        "mae_pct": round(mae * 100, 2),
        "mfe_pct": round(mfe * 100, 2),
        "liq_nostop": bool(mae >= liq_frac),
        "funding_paid_pct": round(paid * 100, 4),
    }


# ---------------------------------------------------------------- one decision time

def _bundle(inst: dict, T: float, btc_c1d: np.ndarray | None, settings: Settings, use_cg: bool = False) -> dict | None:
    ks = _D["cand"][inst["symbol"]]
    cnds = {tf: _slice(ks[tf], T, tf, WINDOW[tf]) for tf in ("4h", "1d", "1h")}
    if len(cnds["4h"]["c"]) < 60 or len(cnds["1h"]["c"]) < 24:
        return None
    if T - cnds["1h"]["t"][-1] > 3 * 3600:  # contract not trading at T
        return None
    c1h = cnds["1h"]
    price = float(c1h["c"][-1])
    vol_usd = float(np.sum(c1h["v"][-24:]) * price)
    spread = _spread_for(vol_usd)
    chg24 = round((price / float(c1h["c"][-25]) - 1) * 100, 2) if len(c1h["c"]) > 24 else None
    tk = {"price": price, "bid": None, "ask": None, "mark": price, "index": price, "spread_frac": spread,
          "volume_usd": round(vol_usd, 2), "change24h": chg24, "suspended": False}
    eac = perp_scoring.effective_asset_class(inst)
    cm = perp_scoring.compute_perp_crash_metrics(cnds, tk, inst, btc_c1d if eac not in ("stock", "index") else None)
    tech = technical.analyze(cnds)
    cost = 2.0 * settings.taker_fee + spread
    fd = _D["fund"].get(inst["symbol"])
    f_h = _funding_at(fd, T)
    f24_pct = _funding_avg_24h_pct(fd, T)
    pos = positioning.analyze({"relativeFundingRate": f_h, "markPrice": price, "indexPrice": price}, {"venues": []}, chg24)
    if f24_pct is not None:
        pos["funding_8h_24h_avg_pct"] = round(f24_pct, 4)
    cg = market_src.coingecko_for(_D["cg"], inst["base"]) if (use_cg and inst.get("asset_class") == "crypto") else None
    return {
        "symbol": inst["symbol"], "display": inst["base"].upper(), "name": inst.get("name_hint") or inst["base"],
        "group": perp_scoring.perp_group_name(inst), "effective_asset_class": eac, "inst": inst, "tk": tk,
        "_candles": cnds, "crash_metrics": cm, "tech": tech, "pos": pos, "cg": cg, "dl": None,
        "equity_score": {}, "_crash_bt": perp_scoring.backtest_crash_perp(cnds, cost),
        "_bt": setups.evaluate(cnds, cost), "news": [], "errors": [],
    }


def _regime(T: float, btc_c1d: np.ndarray | None) -> dict:
    fng_hist = _D["fng"]
    day = int(T // 86400 * 86400) - 86400
    fng_v = fng_hist.get(day) or fng_hist.get(day - 86400)
    btc7 = btc24 = None
    if btc_c1d is not None and len(btc_c1d) > 7:
        btc7 = (float(btc_c1d[-1]) / float(btc_c1d[-8]) - 1) * 100
        btc24 = (float(btc_c1d[-1]) / float(btc_c1d[-2]) - 1) * 100
    macro = {"vix": {"close": 20.0}, "diagnosis": {"severity_score": 0}, "benchmarks": {}, "fng": {"value": fng_v}}
    macro["perp_regime"] = macro_mod.classify_perp_sub_regime(
        macro, {"value": fng_v}, {"contracts": {"PF_XBTUSD": {"chg_24h_pct": btc24}}}, btc_7d_pct=btc7)
    return macro


def run_time(T: float, settings_d: dict, use_cg: bool = False) -> list[dict]:
    _load_all()
    settings = Settings(**settings_d)
    btc = _D["cand"].get("PF_XBTUSD")
    btc_c1d = _slice(btc["1d"], T, "1d", 200)["c"] if btc else None
    macro = _regime(T, btc_c1d)
    bundles = [b for b in (_bundle(i, T, btc_c1d, settings, use_cg=use_cg) for i in _D["insts"]) if b]
    if len(bundles) < 10:
        return []
    pooled_crash = perp_scoring.pool_crash_perp_backtests([b["_crash_bt"] for b in bundles])
    pooled_setups = setups.pool([b["_bt"] for b in bundles])
    mctx = perp_scoring.compute_perp_market_ctx(bundles, _D["fng"], T)
    cal, rk = cal_mod.Calibration(), edge_mod.Ranker()
    for b in bundles:
        b["catalysts"] = perp_scoring.detect_perp_catalysts(b["inst"], [], cg=b["cg"], dl=None)
        b.update(perp_scoring.score_and_plan_perp(b, macro, mctx, pooled_crash, pooled_setups, cal, rk, settings, 1.08))

    bundles.sort(key=perp_scoring.perp_sort_key)
    for i, b in enumerate(bundles, 1):
        b["rank"] = i
    book = {p["symbol"] for p in perp_scoring.build_perp_portfolio(bundles, settings)["positions"]}

    rows = []
    for b in bundles:
        if not b["crash_metrics"].get("ok") or not b.get("plans"):
            continue
        ks = _D["cand"][b["symbol"]]
        fd = _D["fund"].get(b["symbol"])
        outs = {}
        for side, pl in b["plans"].items():
            sim = simulate(ks["1h"], fd, T, side, pl, settings.taker_fee, b["tk"]["spread_frac"])
            if sim is None:
                continue
            outs[side] = {**sim, "expected_r": pl["expected_r"], "p_win": pl["p_win"], "align": pl.get("align_score"),
                          "strategy": pl.get("strategy"), "stop_pct": pl["stop_pct"], "target_pct": pl["target_pct"],
                          "liq_pct": pl["liq_pct"], "leverage": pl["leverage"], "max_hold_h": pl["max_hold_h"],
                          "ev_eur": pl["ev_eur"], "max_loss_eur": pl["max_loss_eur"], "margin_eur": pl["margin_eur"]}
        if not outs:
            continue
        cm = b["crash_metrics"]
        rows.append({
            "T": T, "symbol": b["symbol"], "display": b["display"], "group": b["group"], "eac": b["effective_asset_class"],
            "tier": b["tier"], "rec": b["recommended_side"], "best": b["best_side"], "score": b["score"], "rank": b["rank"],
            "in_book": b["symbol"] in book, "regime": macro["perp_regime"]["sub_regime"], "flags": b.get("flags") or [],
            "pillars": {k: v["bias"] for k, v in b["pillars"].items()}, "exec": b["pillars"]["execution"]["score"],
            "f8": b["pos"].get("kraken_funding_8h_pct"), "pos_score": b["pos"].get("score"),
            "trend": b["tech"].get("trend_score"), "mom": b["tech"].get("momentum_score"),
            "vol_usd": b["tk"]["volume_usd"], **{f: cm.get(f) for f in FEATURES}, "out": outs,
        })
    return rows


# ---------------------------------------------------------------- driver

def decision_times(start: str, end: str, hour_utc: int = 16, cadence_h: int = 24) -> list[float]:
    t0 = history.ts(start) + hour_utc * 3600
    t1 = history.ts(end)
    return [float(t) for t in range(t0, t1, cadence_h * 3600)]


def run(label: str, start: str = "2025-12-01", end: str = "2026-11-19", cadence_h: int = 24,
        settings: Settings | None = None, workers: int | None = None, use_cg: bool = False, progress=print) -> dict:
    settings = settings or Settings()
    times = decision_times(start, end, cadence_h=cadence_h)
    rows: list[dict] = []
    t_start = time.time()
    workers = workers or max(1, (os.cpu_count() or 2) - 1)
    with ProcessPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(run_time, T, settings.to_dict(), use_cg) for T in times]
        for n, fu in enumerate(futs, 1):
            rows.extend(fu.result())
            if n % 20 == 0 or n == len(futs):
                progress(f"[perp-replay] {n}/{len(futs)} decision times, {len(rows)} rows, {time.time() - t_start:.0f}s")
    res = {"label": label, "config": {"start": start, "end": end, "cadence_h": cadence_h, "use_cg": use_cg, "settings": settings.to_dict()},
           "created": datetime.now(timezone.utc).isoformat(), "rows": rows}
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / f"perps_{label}.pkl").write_bytes(pickle.dumps(res))
    return res


def load(label: str) -> dict:
    return pickle.loads((OUT_DIR / f"perps_{label}.pkl").read_bytes())


# ---------------------------------------------------------------- report

def _agg(xs: list[dict]) -> dict:
    if not xs:
        return {"n": 0}
    from collections import defaultdict
    r = np.array([x["r"] for x in xs])
    mae = np.array([x["mae_pct"] for x in xs])
    by_day = defaultdict(list)
    by_month = defaultdict(list)
    for x in xs:
        T = x["row"]["T"]
        by_day[int(T // 86400)].append(x["r"])
    for d, vals in by_day.items():
        m = datetime.fromtimestamp(d * 86400, timezone.utc).strftime("%Y-%m")
        by_month[m].append(float(np.mean(vals)))
    day_r = np.array([float(np.mean(v)) for _, v in sorted(by_day.items())])
    span_yrs = max(1 / 12, (max(by_day) - min(by_day) + 1) / 365.25) if len(by_day) > 1 else 1 / 12
    sh = (float(day_r.mean()) / (float(day_r.std()) + 1e-9)) * math.sqrt(len(day_r) / span_yrs)
    eq = np.cumprod(1.0 + 0.015 * day_r)
    max_dd = float((eq / np.maximum.accumulate(eq) - 1.0).min() * 100.0)
    m_pos = sum(1 for v in by_month.values() if float(np.mean(v)) > 0)
    return {
        "n": len(xs), "days": len(day_r), "day_r": round(float(day_r.mean()), 3),
        "avg_r": round(float(r.mean()), 3), "med_r": round(float(np.median(r)), 3),
        "sharpe": round(sh, 2), "max_dd_pct": round(max_dd, 1), "m_pos": f"{m_pos}/{len(by_month)}",
        "win": round(float(np.mean([x["status"] == "target" for x in xs])), 3),
        "stop": round(float(np.mean([x["status"] == "stop" for x in xs])), 3),
        "green": round(float(np.mean(r > 0)), 3), "worst_r": round(float(r.min()), 2),
        "mae95_pct": round(float(np.percentile(mae, 95)), 1),
        "mae20": round(float(np.mean(mae >= 20.0)), 3),
        "liq_nostop": round(float(np.mean([x["liq_nostop"] for x in xs])), 4),
        "pred_r": round(float(np.mean([x["expected_r"] for x in xs])), 3),
    }


def picks(rows: list[dict], which: str = "rec") -> list[dict]:
    """Realised outcome of each recommended (strong/tactical) side, or of the portfolio book."""
    out = []
    for row in rows:
        if which == "book" and not row["in_book"]:
            continue
        sd = row["rec"]
        if sd not in ("long", "short") or sd not in row["out"]:
            continue
        out.append({**row["out"][sd], "row": row, "side": sd})
    return out


def report(res: dict, split: str = "2026-08-01") -> dict:
    rows = res["rows"]
    sp = history.ts(split)
    out: dict = {}
    for name, sel in (("ALL", lambda r: True), ("TRAIN", lambda r: r["T"] < sp), ("HOLDOUT", lambda r: r["T"] >= sp)):
        rr = [r for r in rows if sel(r)]
        rec = picks(rr, "rec")
        book = picks(rr, "book")
        out[name] = {
            "recommended": _agg(rec),
            "book": _agg(book),
            "rank1": _agg([p for p in rec if p["row"]["rank"] == 1]),
            "rec_long": _agg([p for p in rec if p["side"] == "long"]),
            "rec_short": _agg([p for p in rec if p["side"] == "short"]),
            "strong": _agg([p for p in rec if p["row"]["tier"] == "strong_trade"]),
            "by_strategy": {s: _agg([p for p in rec if p["strategy"] == s]) for s in sorted({p["strategy"] for p in rec})},
        }
    return out
