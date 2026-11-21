"""Point-in-time replay of the Remora model over the archived history.

For each decision time T (a "historical scan"):
  1. Every contract's candles are cut to bars that had fully closed by T, using the
     same look-back the live scan downloads (672x15m, 1900x1h, 1200x4h, 400x1d).
  2. Technicals and setup backtests run exactly as live (phase 1, cached per symbol).
  3. Funding at T comes from Kraken's funding history; news and social items are the
     ones whose `ts_avail` is <= T, matched to tickers with the live Matcher.
  4. model.build_plans / finalize / rank / portfolio produce the recommendations,
     sized against the equity the account would have had at T.
  5. Every plan (both sides, every ticker, picked or not) is then scored against what
     the market actually did afterwards on 15m bars: stop or target first (a same-bar
     touch counts as the stop), gaps through the stop fill at the open, liquidation caps
     the loss at the margin, and real funding is charged for the hours held.

Positions picked at T are held until their exit and their P&L is only booked when they
close, so later decisions never see a result before it happened.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import logging
import math
import os
import pickle
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field, replace
from types import SimpleNamespace

import numpy as np

from .. import model
from ..analysis import positioning, sentiment, setups, technical
from ..config import DATA_DIR, Settings
from ..sources import kraken
from ..sources import news as live_news
from . import history as H

log = logging.getLogger("remora.backtest.replay")

CANDLE_SPECS = {"15m": 672, "1h": 1900, "4h": 1200, "1d": 400}
OUT_DIR = DATA_DIR / "backtest"
CACHE_DIR = OUT_DIR / "cache"
NEWS_WINDOW_H = 72
EURUSD = 1.1  # only used for contract rounding and the liquidity check
DEFAULT_SPREAD = {"crypto": 0.0008, "stablecoin": 0.0004, "stock": 0.0012, "index": 0.0006, "commodity": 0.0008,
                  "forex": 0.0004, "pre_ipo": 0.004}


# ------------------------------------------------------------------ market data
class Market:
    def __init__(self, symbols: list[str] | None = None):
        self.instruments = {d["symbol"]: d for d in H.load_instruments()}
        if symbols:
            self.instruments = {k: v for k, v in self.instruments.items() if k in symbols}
        self.candles: dict[str, dict] = {}
        self.funding: dict[str, dict] = {}
        for sym in list(self.instruments):
            c = {tf: H.load_candles(sym, tf) for tf in CANDLE_SPECS}
            c = {tf: k for tf, k in c.items() if k is not None and len(k["t"])}
            if "1h" not in c or "15m" not in c:
                del self.instruments[sym]
                continue
            self.candles[sym] = c
            fd = H.load_funding(sym)
            if fd is not None and len(fd["t"]):
                self.funding[sym] = fd
        self.spread = _spreads(self.instruments)

    def window(self, sym: str, T: float, specs: dict = CANDLE_SPECS) -> dict:
        out = {}
        for tf, n in specs.items():
            k = self.candles[sym].get(tf)
            if k is None:
                continue
            i = int(np.searchsorted(k["t"] + H.RES[tf], T, side="right"))
            if i <= 0:
                continue
            out[tf] = {f: k[f][max(0, i - n):i] for f in H.FIELDS}
        return out

    def funding_at(self, sym: str, T: float) -> float | None:
        fd = self.funding.get(sym)
        if not fd:
            return None
        i = int(np.searchsorted(fd["t"], T, side="right")) - 1
        if i < 0 or T - fd["t"][i] > 3 * 3600:
            return None
        return float(fd["r"][i])

    def funding_paid(self, sym: str, sgn: int, t0: float, t1: float) -> float:
        """Funding paid (+) or received (-) as a fraction of notional while held in (t0, t1]."""
        fd = self.funding.get(sym)
        if not fd:
            return 0.0
        a, b = np.searchsorted(fd["t"], [t0, t1], side="right")
        return float(sgn * fd["r"][a:b].sum())


def _spreads(instruments: dict) -> dict[str, float]:
    p = H.HIST_DIR / "spreads.json"
    snap = json.loads(p.read_text()) if p.exists() else {}
    out = {}
    for sym, d in instruments.items():
        s = snap.get(sym)
        # A single snapshot is noisy: floor it at the class default.
        out[sym] = max(s or 0.0, DEFAULT_SPREAD.get(d["asset_class"], 0.001))
    return out


async def snapshot_spreads() -> dict:
    from ..net import Fetcher

    f = Fetcher()
    try:
        tk = await kraken.get_tickers(f)
    finally:
        await f.close()
    out = {}
    for sym, t in tk.items():
        bid, ask = float(t.get("bid") or 0), float(t.get("ask") or 0)
        if bid and ask:
            out[sym] = (ask - bid) / ((ask + bid) / 2)
    (H.HIST_DIR / "spreads.json").write_text(json.dumps(out))
    return out


# ------------------------------------------------------------------ phase 1: quant per symbol
def _code_hash(*objs) -> str:
    h = hashlib.sha1()
    for o in objs:
        h.update(inspect.getsource(o).encode())
    return h.hexdigest()[:10]


def _phase1_symbol(args) -> tuple[str, dict]:
    sym, times, cost_frac = args
    mk = Market([sym])
    out = {}
    if sym not in mk.candles:
        return sym, out
    for T in times:
        w = mk.window(sym, T)
        if "1h" not in w or len(w["1h"]["c"]) < 30:
            continue
        try:
            out[T] = {"tech": technical.analyze(w), "bt": setups.evaluate(w, cost_frac)}
        except Exception as exc:  # noqa: BLE001
            out[T] = {"error": str(exc)}
    return sym, out


def phase1(mk: Market, times: list[float], settings: Settings, workers: int | None = None, progress=print) -> dict:
    key = _code_hash(technical, setups) + hashlib.sha1(json.dumps([times[0], times[-1], len(times)]).encode()).hexdigest()[:8]
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    res: dict = {}
    todo = []
    for sym in mk.candles:
        p = CACHE_DIR / f"p1_{key}_{sym}.pkl"
        if p.exists():
            res[sym] = pickle.loads(p.read_bytes())
        else:
            todo.append(sym)
    if todo:
        progress(f"[replay] phase 1: technicals + setup backtests for {len(todo)} contracts x {len(times)} scans")
        t0 = time.time()
        with ProcessPoolExecutor(max_workers=workers or max(1, (os.cpu_count() or 2) - 1)) as ex:
            jobs = [(sym, times, 2 * settings.taker_fee + mk.spread[sym]) for sym in todo]
            for i, (sym, out) in enumerate(ex.map(_phase1_symbol, jobs), 1):
                (CACHE_DIR / f"p1_{key}_{sym}.pkl").write_bytes(pickle.dumps(out))
                res[sym] = out
                if i % 20 == 0 or i == len(todo):
                    progress(f"[replay] phase 1: {i}/{len(todo)} contracts ({time.time() - t0:.0f}s)")
    return res


# ------------------------------------------------------------------ news / social index
class NewsIndex:
    """Per-symbol, time-sorted news items as the live scan would have seen them."""

    def __init__(self, mk: Market):
        from . import newsarchive as NA

        self.by_sym: dict[str, list[dict]] = {s: [] for s in mk.instruments}
        self.social: dict[str, tuple[np.ndarray, np.ndarray]] = {}
        self.sources: dict[str, int] = {}
        if not NA.DB.exists():
            return
        cache = CACHE_DIR / "news_index.pkl"
        stamp = os.path.getmtime(NA.DB)
        if cache.exists():
            obj = pickle.loads(cache.read_bytes())
            if obj.get("stamp") == stamp and set(obj["by_sym"]) >= set(self.by_sym):
                self.by_sym, self.social, self.sources = obj["by_sym"], obj["social"], obj["sources"]
                return
        c = NA.conn()
        rows = c.execute("SELECT url, source, kind, ts_pub, ts_avail, title, summary, query_symbol FROM items").fetchall()
        matchers = {s: live_news.Matcher(SimpleNamespace(**d), None) for s, d in mk.instruments.items()}
        for url, src, kind, tp, ta, title, summ, qs in rows:
            src_label = src.split(":", 1)[1] if src.startswith(("Google News:", "CoinDesk:", "BeInCrypto:")) else src.split(":")[0]
            self.sources[src.split(":")[0]] = self.sources.get(src.split(":")[0], 0) + 1
            text = f"{title} {summ or ''}"
            item = {"title": title, "summary": summ or "", "ts": tp, "avail": ta, "kind": kind, "source": src_label,
                    "lex": sentiment.headline_score(text), "tags": sentiment.event_tags(text)}
            if qs:
                if qs in self.by_sym:
                    self.by_sym[qs].append(item)
                continue
            for s, m in matchers.items():
                if m.hits(text):
                    self.by_sym[s].append(item)
        for s in self.by_sym:
            self.by_sym[s].sort(key=lambda x: x["avail"])
        for sym, t1, posts, eng in c.execute("SELECT symbol, t1, posts, engagement FROM social ORDER BY t1"):
            self.social.setdefault(sym, ([], []))
            self.social[sym][0].append(t1)
            self.social[sym][1].append((posts, eng))
        self.social = {k: (np.array(v[0]), np.array(v[1])) for k, v in self.social.items()}
        cache.write_bytes(pickle.dumps({"stamp": stamp, "by_sym": self.by_sym, "social": self.social, "sources": self.sources}))

    def at(self, sym: str, T: float) -> list[dict]:
        items = self.by_sym.get(sym) or []
        lo = T - NEWS_WINDOW_H * 3600
        # binary search on avail
        a, b = 0, len(items)
        while a < b:
            m = (a + b) // 2
            if items[m]["avail"] <= T:
                a = m + 1
            else:
                b = m
        sel = [x for x in items[max(0, a - 400):a] if x["ts"] >= lo]
        seen, out = set(), []
        for it in sorted(sel, key=lambda x: -x["ts"]):
            k = "".join(ch for ch in it["title"].lower() if ch.isalnum())[:70]
            if k in seen:
                continue
            seen.add(k)
            out.append(it)
        return out[:30]

    def social_at(self, sym: str, T: float) -> dict | None:
        s = self.social.get(sym)
        if not s:
            return None
        i = int(np.searchsorted(s[0], T, side="right")) - 1
        if i < 0 or T - s[0][i] > 36 * 3600:
            return None
        return {"posts_48h": int(s[1][i][0]), "engagement_48h": int(s[1][i][1])}


# ------------------------------------------------------------------ outcomes
def score_plan(mk: Market, sym: str, plan: dict, T: float, settings: Settings, slip: float = 0.0005) -> dict:
    """What actually happened to a plan opened at T (15m bars, conservative fills)."""
    k = mk.candles[sym]["15m"]
    side = plan["side"]
    sgn = 1 if side == "long" else -1
    entry, stop, tgt = plan["entry"], plan["stop"], plan["target"]
    lev = plan.get("leverage") or 1.0
    deadline = T + plan["max_hold_h"] * 3600
    a = int(np.searchsorted(k["t"], T, side="left"))
    b = int(np.searchsorted(k["t"], deadline, side="left"))
    if b <= a or a >= len(k["t"]):
        return {"status": "no_data"}
    o, h, l, c, t = k["o"][a:b], k["h"][a:b], k["l"][a:b], k["c"][a:b], k["t"][a:b]
    if sgn > 0:
        hs, ht = l <= stop, h >= tgt
    else:
        hs, ht = h >= stop, l <= tgt
    big = len(t) + 1
    fs = int(np.argmax(hs)) if hs.any() else big
    ft = int(np.argmax(ht)) if ht.any() else big
    if fs <= ft and fs < big:
        i = fs
        gap = (o[i] <= stop) if sgn > 0 else (o[i] >= stop)
        px = o[i] if gap else stop * (1 - sgn * slip)
        status, exit_t = "stopped", t[i] + 900
    elif ft < big:
        i = ft
        gap = (o[i] >= tgt) if sgn > 0 else (o[i] <= tgt)
        px = o[i] if gap else tgt
        status, exit_t = "target", t[i] + 900
    else:
        i = len(t) - 1
        px = c[i]
        status, exit_t = "timeout", t[i] + 900
        if exit_t < deadline and k["t"][-1] < deadline:
            status = "open"  # history ends before the deadline
    gross = sgn * (px / entry - 1)
    liq_frac = max(0.0, 1.0 / lev - (plan.get("_mm") or 0.0)) if lev else 1.0
    liquidated = gross <= -liq_frac
    if liquidated:
        gross = -1.0 / lev
    fees = 2 * settings.taker_fee + plan.get("_spread", 0.0)
    fund = mk.funding_paid(sym, sgn, T, exit_t)
    net = gross - fees - fund
    stop_frac = plan["stop_pct"] / 100
    hi, lo = float(h[: i + 1].max()), float(l[: i + 1].min())
    mfe = hi / entry - 1 if sgn > 0 else 1 - lo / entry
    mae = lo / entry - 1 if sgn > 0 else 1 - hi / entry
    return {
        "status": "liquidated" if liquidated else status,
        "exit_t": float(exit_t),
        "exit_px": float(px),
        "hold_h": round((exit_t - T) / 3600, 2),
        "ret_gross": float(gross),
        "ret_net": float(net),
        "funding_paid": float(fund),
        "r": float(net / stop_frac) if stop_frac else 0.0,
        "mfe": float(mfe),
        "mae": float(mae),
        "win": status == "target",
    }


# ------------------------------------------------------------------ the replay
@dataclass
class ReplayConfig:
    start: str = "2025-11-20"
    end: str = "2026-11-14"
    cadence_h: int = 12
    first_hour: int = 0
    symbols: list[str] | None = None
    use_news: bool = True
    settings: Settings = field(default_factory=Settings)
    params: dict = field(default_factory=dict)  # model.Params overrides
    label: str = "run"
    extra_weekly: tuple = ((6, 21),)  # extra scans at (weekday, UTC hour): Sunday 21:00 for the weekend rule


def base_schedule(cfg: ReplayConfig) -> list[float]:
    t0 = H.ts(cfg.start) + cfg.first_hour * 3600
    t1 = H.ts(cfg.end)
    return [float(t) for t in range(t0, t1, cfg.cadence_h * 3600)]


def schedule(cfg: ReplayConfig) -> list[float]:
    """Regular scans plus the extra weekly ones (those reuse the last quant snapshot)."""
    from datetime import datetime, timezone

    times = set(base_schedule(cfg))
    t0, t1 = H.ts(cfg.start), H.ts(cfg.end)
    for t in range(t0, t1, 3600):
        d = datetime.fromtimestamp(t, timezone.utc)
        if (d.weekday(), d.hour) in cfg.extra_weekly:
            times.add(float(t))
    return sorted(times)


def _ticker_state(mk: Market, sym: str, T: float, w: dict) -> dict:
    k15 = w.get("15m") or w["1h"]
    price = float(k15["c"][-1])
    k1 = w["1h"]
    n24 = min(24, len(k1["c"]))
    vol_usd = float((k1["v"][-n24:] * k1["c"][-n24:]).sum())
    prev = float(k1["c"][-n24 - 1]) if len(k1["c"]) > n24 else float(k1["o"][-n24])
    rate = mk.funding_at(sym, T)
    return {
        "price": price, "mark": price, "last": price, "bid": price, "ask": price,
        "spread_frac": mk.spread[sym], "volume_usd": vol_usd,
        "change24h": (price / prev - 1) * 100 if prev else 0.0,
        "open_interest": 0.0, "suspended": False, "_funding": rate,
    }


def build_universe(mk: Market, p1: dict, news: NewsIndex | None, T: float, cfg: ReplayConfig) -> list[dict]:
    """The list of per-ticker records a live scan would have built at T (quant layer only)."""
    out = []
    for sym, inst_d in mk.instruments.items():
        snaps = p1.get(sym) or {}
        snap = snaps.get(T)
        if snap is None:  # extra scan between cached ones: reuse the latest snapshot (at most 12h old)
            prev = [k for k in snaps if T - 12 * 3600 <= k < T]
            snap = snaps[max(prev)] if prev else None
        if not snap or "error" in snap:
            continue
        w = mk.window(sym, T, {"15m": 2, "1h": 200})
        if "1h" not in w:
            continue
        inst = kraken.Instrument(**inst_d)
        tk = _ticker_state(mk, sym, T, w)
        raw = {"markPrice": tk["price"], "relativeFundingRate": tk["_funding"], "openInterest": 0, "indexPrice": tk["price"]}
        t = {
            "symbol": sym, "display": "BTC" if inst.base.upper() == "XBT" else inst.base.upper(), "base": inst.base,
            "name": inst.name_hint, "inst": inst_d, "_inst": inst, "tk": tk, "errors": [],
            "tech": snap["tech"], "_bt": snap["bt"], "_candles": {"1h": w["1h"]},
            "pos": positioning.analyze(raw, {"venues": []}, tk["change24h"]), "fundamentals": {}, "_now": T,
        }
        if news is not None and cfg.use_news:
            items = news.at(sym, T)
            t["news"] = items
            t["news_score_lex"] = sentiment.aggregate(items, now=T)["score"] if items else 0.0
            t["social"] = news.social_at(sym, T)
        else:
            t["news"], t["news_score_lex"], t["social"] = [], 0.0, None
        out.append(t)
    return out


def run(cfg: ReplayConfig, mk: Market | None = None, p1: dict | None = None, news: NewsIndex | None = None,
        progress=print, keep_candidates: bool = True, edge=None) -> dict:
    s0 = cfg.settings
    mk = mk or Market(cfg.symbols)
    times = schedule(cfg)
    p1 = p1 if p1 is not None else phase1(mk, base_schedule(cfg), s0, progress=progress)
    if news is None and cfg.use_news:
        news = NewsIndex(mk)
    params = model.Params(**cfg.params)
    if edge is not None:
        params.use_edge, params.edge = True, edge

    fng = H.load_fear_greed()
    equity = s0.capital_eur
    open_pos: list[dict] = []
    trades: list[dict] = []
    candidates: list[dict] = []
    curve: list[tuple[float, float]] = []
    t_start = time.time()
    for n_scan, T in enumerate(times):
        # Book positions that closed before this scan.
        still = []
        for p in open_pos:
            if p["out"]["exit_t"] <= T:
                equity += p["pnl_eur"]
            else:
                still.append(p)
        open_pos = still
        curve.append((T, equity))
        if equity < s0.margin_min_eur:
            continue
        settings = replace(s0, capital_eur=equity)
        if edge is not None:
            edge.set_time(T)
        T_list = build_universe(mk, p1, news, T, cfg)
        if not T_list:
            continue
        pooled = setups.pool([t["_bt"] for t in T_list])
        ctx = market_ctx(T_list, fng, T)
        for t in T_list:
            t["_ctx"] = ctx
        for t in T_list:
            try:
                model.build_plans(t, pooled, settings, EURUSD, params=params)
            except Exception as exc:  # noqa: BLE001
                t["plans"] = {}
                t["errors"].append(str(exc))
            model.finalize(t, settings, EURUSD, params=params)
        ranked = model.rank(T_list, settings if params.picks else None)

        # Score every candidate plan: this is the calibration dataset.
        if keep_candidates:
            for t in T_list:
                for side, sp in (t.get("sized") or {}).items():
                    sp["_spread"] = t["tk"]["spread_frac"]
                    sp["_mm"] = t["_inst"].maint_margin
                    out = score_plan(mk, t["symbol"], sp, T, settings)
                    if out["status"] in ("no_data", "open"):
                        continue
                    candidates.append(_cand_row(t, side, sp, out, T))

        # Pick the book like the live scan does, minus what is already open.
        busy = {p["symbol"] for p in open_pos}
        used_margin = sum(p["margin_eur"] for p in open_pos)
        avail = [t for t in ranked if t["symbol"] not in busy]
        n_open = sum(1 for p in open_pos if p.get("setup") != "weekend_reversal")
        book = model.portfolio(avail, settings, used_margin=used_margin,
                               open_risk=sum(p["max_loss_eur"] for p in open_pos), open_positions=n_open)
        for pos in book["positions"]:
            t = next(x for x in avail if x["symbol"] == pos["symbol"])
            plan = dict(t["final"]["plan"])
            plan["_spread"] = t["tk"]["spread_frac"]
            plan["_mm"] = t["_inst"].maint_margin
            out = score_plan(mk, t["symbol"], plan, T, settings)
            if out["status"] in ("no_data", "open"):
                continue
            pnl = plan["notional_eur"] * out["ret_net"]
            pnl = max(pnl, -plan["margin_eur"] - plan["notional_eur"] * 2 * settings.taker_fee)
            rec = {
                "symbol": t["symbol"], "display": t["display"], "asset_class": t["inst"]["asset_class"], "T": T,
                "side": plan["side"], "setup": plan.get("setup"), "tf": plan.get("tf"),
                "entry": plan["entry"], "stop": plan["stop"], "target": plan["target"],
                "leverage": plan["leverage"], "margin_eur": plan["margin_eur"], "notional_eur": plan["notional_eur"],
                "max_loss_eur": plan["max_loss_eur"], "equity_at_entry": equity,
                "pred_p_win": plan["p_win"], "pred_r": plan["expected_r"], "pred_ev_eur": plan["ev_eur"],
                "pred_gain_at_target_eur": plan["profit_at_target_eur"], "pred_hold_h": plan["exp_hold_h"],
                "max_hold_h": plan["max_hold_h"],
                "out": out, "pnl_eur": pnl,
            }
            trades.append(rec)
            open_pos.append(rec)
        if progress and (n_scan % 60 == 0 or n_scan == len(times) - 1):
            progress(f"[replay {cfg.label}] scan {n_scan + 1}/{len(times)}  equity {equity:,.0f} EUR  "
                     f"trades {len(trades)}  ({time.time() - t_start:.0f}s)")
    for p in open_pos:
        equity += p["pnl_eur"]
    curve.append((times[-1] + cfg.cadence_h * 3600, equity))
    return {"config": {"start": cfg.start, "end": cfg.end, "cadence_h": cfg.cadence_h, "label": cfg.label,
                       "params": cfg.params, "settings": s0.to_dict()},
            "trades": trades, "candidates": candidates, "curve": curve, "final_equity": equity,
            "news_sources": news.sources if news else {}}


market_ctx = model.market_ctx


def _cand_row(t: dict, side: str, sp: dict, out: dict, T: float) -> dict:
    row = model.edge_row(t, side, sp)
    row.update({
        "symbol": t["symbol"], "T": T, "tier": (t.get("final") or {}).get("tier"),
        "chosen_side": (t.get("final") or {}).get("best_side") == side,
        "p_win": sp["p_win"], "expected_r": sp["expected_r"], "max_hold_h": sp["max_hold_h"],
        "cost_r": (sp.get("cost_pct") or 0) / max(1e-9, sp.get("stop_pct") or 1), "p_edge": sp.get("p_edge"),
        "p_timeout": sp.get("p_timeout"), "p_loss": sp.get("p_loss"), "liq_pct": sp.get("liq_pct"),
        "leverage": sp.get("leverage"),
        "news_tags": sorted({g for it in (t.get("news") or []) for g in it.get("tags", [])}),
        "entry": sp["entry"], "ks": sp.get("ks"), "kt": sp.get("kt"),
        "out": out["status"], "r": out["r"], "ret_net": out["ret_net"], "hold_h": out["hold_h"],
        "mfe": out["mfe"], "mae": out["mae"], "win": out["win"],
    })
    return row


def save(result: dict, name: str) -> str:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    p = OUT_DIR / f"{name}.pkl"
    p.write_bytes(pickle.dumps(result))
    return str(p)


def _isfinite(x) -> bool:
    return isinstance(x, (int, float)) and math.isfinite(x)
