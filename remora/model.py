"""The decision model: point-in-time features -> trade plans -> sizing -> ranking -> book.

Pure functions with no network access. Used by the historical replay (backtest/), which is
where the weekday scanner was evaluated; the live app no longer runs it (see docs/backtest-results.md).
"""

from __future__ import annotations

import math
import time

import numpy as np

from dataclasses import dataclass, field

from .analysis import calibration as cal_mod
from .analysis import edge as edge_mod
from .analysis import risk, setups
from .analysis import weekend as weekend_mod
from .config import Settings


@dataclass
class Params:
    """Model knobs. Defaults are what the live scanner runs; the backtest loop varies them.

    Defaults were set by the one-year replay (docs/backtest-results.md). The "was" notes
    give the original values, which the replay measured as worse.
    """

    use_edge: bool = False  # P(win) from the outcome calibration / edge model (the scanner turns it on)
    tilt_pos: float = 0.03  # quant tilt per unit of positioning score
    tilt_news: float = 0.0  # was 0.03: headline tone did not predict direction (event study, 24k events)
    w_emp: float = 1.0  # blend weights when AI probabilities exist (was 0.5 / 0.3 / 0.2):
    w_llm: float = 0.0  # Gemini's P(win) scored worse than the quant estimate on 300 replayed
    w_dec: float = 0.0  # holdout scans, and any weight on it raised the error. Decision model: unvalidated.
    ai_clip: float = 0.2  # AI may move P(win) at most this far from the quant estimate
    min_r_action: float = 0.03  # expected R needed to be actionable
    min_r_trade: float = 0.08  # expected R needed for the Trade tier
    min_p_trade: float = 0.0  # P(win) needed for the Trade tier
    min_ev_frac: float = 0.002  # EV (share of capital) needed for the Trade tier
    kelly_fraction: float | None = None  # overrides the risk profile (config.RISK_PROFILES) when set
    max_risk_pct: float | None = None
    # Breakout and momentum lost in 8 of 9 train months; 1h plans lost 0.22R per trade on costs.
    allowed_setups: tuple = ("trend_pullback", "mean_reversion", "baseline")
    allowed_tfs: tuple = ("4h",)
    # Bracket override per timeframe: {"1h": [ks, kt, hold_bars], ...}. The setup's own backtest
    # (native bracket) stays a feature; P(win) for the new bracket must come from the edge model.
    # 2 ATR stop / 6 ATR target (3:1), up to 30 x 4h bars. In the replay this bracket gave the
    # most big winners (about 1 pick in 10 reached 2R+) at close to break-even overall.
    geometry: dict | None = field(default_factory=lambda: {"4h": [2.0, 6.0, 30]})
    # Always return the best positions available: when fewer than max_positions plans clear the
    # Trade bar, the best remaining ones become "pick" calls, sized at a fixed small risk.
    picks: bool = True
    pick_risk_pct: float = 0.005  # share of capital lost at the stop on a pick (unproven edge: kept small)
    weekend: bool = False  # weekend reversal inside the replay; the live app runs it separately (weekend_scan.py)
    edge: object = field(default=None, repr=False)

    def edge_model(self):
        """The outcome model behind P(win): the replay-fitted calibration table when present,
        else the logistic edge model, else None (raw shrunk backtest rates)."""
        if self.use_edge and self.edge is None:
            cal = cal_mod.Calibration()
            rk = edge_mod.Ranker()
            if cal.ok and rk.ok:
                self.edge = edge_mod.Combined(cal, rk)
            else:
                self.edge = cal if cal.ok else edge_mod.Edge()
        return self.edge if self.use_edge and self.edge is not None and self.edge.ok else None

    def risk_override(self) -> dict | None:
        if self.kelly_fraction is None and self.max_risk_pct is None:
            return None
        return {k: v for k, v in (("kelly_fraction", self.kelly_fraction), ("max_risk_pct", self.max_risk_pct)) if v is not None}


DEFAULT = Params()
LEGACY = dict(tilt_news=0.03, w_emp=0.5, w_llm=0.3, w_dec=0.2, kelly_fraction=0.5, max_risk_pct=0.10,  # old growth profile
              allowed_setups=("trend_pullback", "breakout", "momentum", "mean_reversion", "baseline"),
              allowed_tfs=("1h", "4h"), geometry=None, picks=False)  # the original model, for replays


def build_plans(t: dict, pooled: dict, settings: Settings, eurusd: float, params: Params | None = None) -> None:
    P = params or DEFAULT
    bt = {tf: d for tf, d in (t.get("_bt") or {}).items() if tf in P.allowed_tfs}
    inst = t["_inst"]
    price = t["tk"]["price"] or (t.get("tech") or {}).get("price")
    t["plans"], t["active_setups"] = {}, []
    if not price:
        t["errors"].append("no live price")
        return
    for tf, d in bt.items():
        for spec in setups.SETUPS:
            if spec.name == "baseline":
                continue
            for side in ("long", "short"):
                st = d.get(f"{spec.name}:{side}") or {}
                if st.get("active"):
                    sh = setups.shrunk(st, pooled.get(tf, {}).get(f"{spec.name}:{side}"))
                    t["active_setups"].append({"tf": tf, "setup": spec.name, "label": spec.label, "side": side,
                                               "n": st.get("n", 0), "win_rate": sh["win_rate"], "expectancy_r": sh["expectancy_r"]})
    pos_score = (t.get("pos") or {}).get("score") or 0.0
    news_score = t.get("news_score_lex") or 0.0
    for side in ("long", "short"):
        best = None
        for tf, d in bt.items():
            if d.get("_atr") is None:
                continue
            for spec in setups.SETUPS:
                st = d.get(f"{spec.name}:{side}") or {}
                if spec.name not in P.allowed_setups:
                    continue
                if spec.name != "baseline" and not st.get("active"):
                    continue
                sh = setups.shrunk(st, pooled.get(tf, {}).get(f"{spec.name}:{side}"),
                                   "baseline" if spec.name == "baseline" else "setup")
                cand = (sh["expectancy_r"], tf, spec, sh)
                if best is None or cand[0] > best[0]:
                    best = cand
        if best is None:
            # Too little 1h/4h history: fall back to the 15m/1d ATR and the pooled 1h base rate.
            snaps = (t.get("tech") or {}).get("timeframes") or {}
            snap = snaps.get("1h") or snaps.get("15m") or snaps.get("4h") or snaps.get("1d")
            if not snap or not snap.get("atr"):
                continue
            scale = {"15m": 2.0, "1h": 1.0, "4h": 0.5, "1d": 0.2}
            tf_used = next(k for k in ("1h", "15m", "4h", "1d") if k in snaps)
            atr = snap["atr"] * scale[tf_used]
            spec = setups.SPEC["baseline"]
            sh = setups.shrunk({"n": 0}, pooled.get("1h", {}).get(f"baseline:{side}"), "baseline")
            tf = "1h"
            t["errors"].append("short price history: plan uses market-wide base rates")
        else:
            _, tf, spec, sh = best
            atr = bt[tf]["_atr"]
        hold = spec.hold[tf]
        ks, kt = spec.ks, spec.kt
        if P.geometry and tf in P.geometry:
            ks, kt, hold = P.geometry[tf]
        h_per_bar = setups.TF_HOURS[tf]
        exp_bars = sh.get("median_bars_win") or sh.get("median_bars") or hold / 2
        sgn = 1 if side == "long" else -1
        tilt = float(np.clip(P.tilt_pos * pos_score * sgn + P.tilt_news * news_score * sgn, -0.06, 0.06))
        p_emp = {"win": sh["win_rate"], "loss": sh["loss_rate"], "timeout": sh["timeout_rate"], "r_timeout": sh["avg_r_timeout"]}
        p_quant = reweight(p_emp, sh["win_rate"] + tilt)
        plan = risk.plan(
            side=side, entry=price, atr=atr, ks=ks, kt=kt,
            max_hold_h=hold * h_per_bar, exp_hold_h=min(hold, exp_bars) * h_per_bar,
            probs=p_quant, inst=inst, spread_frac=t["tk"]["spread_frac"],
            funding_hourly=(t.get("pos") or {}).get("kraken_funding_hourly"),
            settings=settings, eurusd=eurusd, risk_cfg=P.risk_override(),
        )
        plan.update({
            "tf": tf, "setup": spec.name, "setup_label": spec.label, "atr": atr, "ks": ks, "kt": kt,
            "hold_bars": hold, "bt_n": sh["n"], "bt_weight_own": sh["weight_own"],
            "p_emp_win": round(sh["win_rate"], 3), "p_emp_loss": round(sh["loss_rate"], 3),
            "p_emp_timeout": round(sh["timeout_rate"], 3), "r_timeout": sh["avg_r_timeout"],
            "e_emp_r": round(sh["expectancy_r"], 3), "p_quant_win": round(p_quant["win"], 3),
            "quant_tilt": round(tilt, 3),
        })
        t["plans"][side] = plan


def finalize(t: dict, settings: Settings, eurusd: float, params: Params | None = None) -> None:
    """Blend probabilities, size both sides, pick the side with the higher expected value."""
    P = params or DEFAULT
    em = P.edge_model()
    inst = t["_inst"]
    plans = t.get("plans") or {}
    llm = t.get("llm") or {}
    dec = t.get("decision") or {}
    deep = t.get("deep") or {}
    sized = {}
    for side, p in plans.items():
        p_emp = p["p_emp_win"]
        p_base = p["p_quant_win"]
        p_edge = None
        base_probs = {"win": p["p_emp_win"], "loss": p["p_emp_loss"], "timeout": p["p_emp_timeout"], "r_timeout": p["r_timeout"]}
        if em is not None:
            row = edge_row(t, side, p)
            p_edge = em.p_win(row)
            if p_edge is not None:
                p_emp = p_base = p_edge
                full = em.probs(row) if hasattr(em, "probs") else None
                if full:
                    base_probs = full
        p_llm = llm.get(f"p_{side}")
        p_dec = dec.get(f"p_{side}")
        parts = [(p_emp, P.w_emp)]
        if isinstance(p_llm, (int, float)) and P.w_llm > 0:
            parts.append((float(np.clip(p_llm, 0.03, 0.92)), P.w_llm))
        if isinstance(p_dec, (int, float)) and P.w_dec > 0:
            parts.append((float(np.clip(p_dec, 0.03, 0.92)), P.w_dec))
        if len(parts) == 1:
            p_win = p_base
        else:
            wsum = sum(w for _, w in parts)
            p_win = sum(v * w for v, w in parts) / wsum
            p_win = float(np.clip(p_win, p_emp - P.ai_clip, p_emp + P.ai_clip))
        if deep and t.get("final", {}).get("side") == side:
            p_win = float(np.clip(p_win + deep.get("p_adjust", 0.0), 0.02, 0.95))
        probs = reweight(base_probs, p_win)
        hold_h = p["exp_hold_h"]
        if base_probs.get("hold_h"):  # realised average hold of plans like this one
            hold_h = float(min(p["max_hold_h"], base_probs["hold_h"]))
        if llm.get("preferred_side") == side and isinstance(llm.get("hold_hours"), (int, float)) and llm["hold_hours"] > 0:
            hold_h = float(min(p["max_hold_h"], max(1.0, llm["hold_hours"])))
        sp = risk.plan(
            side=side, entry=p["entry"], atr=p["atr"], ks=p["ks"], kt=p["kt"], max_hold_h=p["max_hold_h"],
            exp_hold_h=hold_h, probs=probs, inst=inst, spread_frac=t["tk"]["spread_frac"],
            funding_hourly=(t.get("pos") or {}).get("kraken_funding_hourly"), settings=settings, eurusd=eurusd,
            risk_cfg=P.risk_override(), e_r_cap=base_probs.get("r_cap"),
        )
        sp["p_edge"] = round(p_edge, 3) if p_edge is not None else None
        sp["r_rank"] = base_probs.get("r_cap") if em is not None else None
        sp.update({k: p[k] for k in ("tf", "setup", "setup_label", "p_emp_win", "bt_n", "bt_weight_own", "e_emp_r", "quant_tilt",
                                   "ks", "kt", "atr", "hold_bars")})
        sp["p_llm"] = p_llm
        sp["p_decision"] = p_dec
        sized[side] = sp
    t["sized"] = sized
    flags: list[str] = []
    if not sized:
        t["final"] = {"tier": "no_edge", "side": "none", "actionable": False, "plan": None, "ev_eur": -1e9, "score": 0,
                      "reasons": ["Analysis incomplete: " + "; ".join(t["errors"][:2])], "flags": []}
        return
    best_side = max(sized, key=lambda k: sized[k]["expected_r"] if em is not None else sized[k]["ev_eur"])
    plan = sized[best_side]
    ev = plan["ev_eur"]
    penalty = 1.0
    if deep.get("event_risk") == "high":
        penalty *= 0.5
        flags.append("Live web check: high event risk inside the holding window")
    elif llm.get("event_risk") == "high":
        penalty *= 0.75
        flags.append("High asset-specific event risk inside the holding window")
    if dec.get("major_negative", 0) and dec["major_negative"] > 0.6 and best_side == "long":
        penalty *= 0.6
        flags.append("Decision model flags a serious negative event")
    vol = t["tk"]["volume_usd"]
    illiquid = vol < settings.min_volume_usd or plan["notional_usd"] > 0.02 * vol
    if illiquid:
        flags.append(f"Too illiquid for this size: 24h volume ${vol:,.0f}")
    if inst.asset_class == "stablecoin":
        penalty *= 0.2
        flags.append("Stablecoin: tiny moves, low edge")
    earn = (t.get("fundamentals") or {}).get("earnings")
    if earn and earn["days_away"] * 24 <= plan["max_hold_h"] + 24:
        flags.append(f"Earnings on {earn['date']}: inside or close to the holding window")
    if inst.asset_class in ("stock", "index") and plan["max_hold_h"] > 24:
        flags.append("Underlying stock market closes nights/weekends: gap risk on reopen")
    if not inst.region_ok:
        flags.append("Not tradeable on your Kraken platform/region")
    if t["tk"].get("suspended"):
        flags.append("Market suspended")
    if not (t.get("tech") or {}).get("ok"):
        flags.append("Insufficient price history")
    llm_side = llm.get("preferred_side")
    adj_ev = ev * penalty if ev > 0 else ev
    actionable = (
        adj_ev > 0.05
        and plan["expected_r"] > P.min_r_action
        and inst.region_ok
        and not illiquid
        and not t["tk"].get("suspended")
        and (t.get("tech") or {}).get("ok", False)
        and not (llm_side == "none" and plan["expected_r"] < 0.12)
    )
    tier = "no_edge"
    if actionable:
        strong = (plan["expected_r"] >= P.min_r_trade and adj_ev >= P.min_ev_frac * settings.capital_eur
                  and plan["p_win"] >= P.min_p_trade)
        tier = "trade" if strong else "watch"
    elif adj_ev > 0 and plan["expected_r"] > P.min_r_action and inst.region_ok and not illiquid:
        tier = "watch"
    if llm_side and llm_side != "none" and llm_side != best_side:
        flags.append(f"AI preferred {llm_side.upper()}, but the {best_side.upper()} plan has the higher expected value")
    t["final"] = {
        "tier": tier,
        "side": best_side if actionable else "none",
        "best_side": best_side,
        "actionable": bool(actionable),
        "plan": plan,
        "ev_eur": round(adj_ev, 2),
        "penalty": round(penalty, 2),
        "flags": flags + plan["flags"],
        "score": attractiveness(adj_ev, settings.capital_eur, plan["expected_r"]),
    }
    t.pop("_pick", None)
    if P.weekend and _weekend_trade(t, settings, eurusd, P):
        return
    if P.picks and tier != "trade" and inst.region_ok and not t["tk"].get("suspended") \
            and (t.get("tech") or {}).get("ok", False) and inst.asset_class != "stablecoin" \
            and vol >= settings.min_volume_usd:
        p = plans[best_side]
        base = {"win": plan["p_win"], "loss": plan["p_loss"], "timeout": plan["p_timeout"], "r_timeout": p["r_timeout"]}
        pk = risk.plan(
            side=best_side, entry=p["entry"], atr=p["atr"], ks=p["ks"], kt=p["kt"], max_hold_h=p["max_hold_h"],
            exp_hold_h=plan["exp_hold_h"], probs=base, inst=inst, spread_frac=t["tk"]["spread_frac"],
            funding_hourly=(t.get("pos") or {}).get("kraken_funding_hourly"), settings=settings, eurusd=eurusd,
            e_r_override=plan["expected_r"],  # same number the expected-R and profit columns show
            risk_frac_override=P.pick_risk_pct,
        )
        if pk["notional_usd"] <= 0.02 * vol and not any("too low" in f for f in pk["flags"]):
            pk.update({k: plan[k] for k in ("tf", "setup", "setup_label", "p_emp_win", "bt_n", "bt_weight_own", "e_emp_r",
                                             "quant_tilt", "ks", "kt", "atr", "hold_bars", "p_llm", "p_decision", "p_edge")})
            t["_pick"] = {"plan": pk, "penalty": penalty, "flags": flags}


def _weekend_trade(t: dict, settings: Settings, eurusd: float, P: "Params") -> bool:
    """Weekend reversal inside a replay (the live app runs it separately: remora/weekend_scan.py)."""
    inst = t["_inst"]
    now = t.get("_now") or time.time()
    sig = weekend_mod.signal(t, now)
    if not sig or not inst.region_ok or t["tk"].get("suspended"):
        return False
    plan = weekend_mod.build_plan(t, sig["side"], abs(sig["move"]), sig["exit"], now, settings, eurusd, P.risk_override())
    if not plan or not plan["liquid"]:
        return False
    plan.update({"atr": plan["entry"] * abs(sig["move"]), "ks": weekend_mod.STOP_MULT, "kt": 2 * weekend_mod.STOP_MULT,
                 "hold_bars": None, "p_emp_win": weekend_mod.P_WIN, "bt_n": 193, "bt_weight_own": None,
                 "e_emp_r": plan["expected_r"], "quant_tilt": 0.0, "fri_close_px": sig["fri_close_px"]})
    t["sized"] = {**(t.get("sized") or {}), sig["side"]: plan}
    t["final"] = {
        "tier": "trade", "side": sig["side"], "best_side": sig["side"], "actionable": True, "plan": plan,
        "ev_eur": round(plan["ev_eur"], 2), "penalty": 1.0, "flags": plan["flags"],
        "score": attractiveness(plan["ev_eur"], settings.capital_eur, plan["expected_r"]),
    }
    return True


def promote_picks(T: list[dict], settings: Settings) -> int:
    """Make sure every scan returns positions: top up the Trade calls with the best remaining
    plans (highest expected R, after penalties) until there are max_positions of them."""
    n_trade = sum(1 for t in T if (t.get("final") or {}).get("tier") == "trade")
    need = max(0, settings.max_positions - n_trade)
    cands = [t for t in T if t.get("_pick")]
    cands.sort(key=lambda t: -(t["_pick"]["plan"]["expected_r"] * (t["_pick"]["penalty"] if t["_pick"]["plan"]["expected_r"] > 0 else 1)))
    positive = [t for t in cands if t["_pick"]["plan"]["expected_r"] > 0]
    # Only positive-expectancy picks; if there are none, still show the single best one, flagged.
    chosen = positive[:need] if positive else cands[:min(need, 1)]
    for t in chosen:
        pk = t["_pick"]
        plan = pk["plan"]
        if plan["expected_r"] > 0:
            note = (f"Best available: ranked by the replay-fitted model (expected {plan['expected_r']:+.2f}R, about "
                    f"break-even on average in the replay); sized to lose {plan['risk_pct_of_capital']}% of capital at the stop")
        else:
            note = (f"Nothing has a positive expectancy this scan; this is the least bad plan (expected "
                    f"{plan['expected_r']:+.2f}R). Skipping it is the better bet.")
        t["final"].update({
            "tier": "pick", "side": plan["side"], "best_side": plan["side"], "actionable": True, "plan": plan,
            "ev_eur": round(plan["ev_eur"], 2), "flags": [note] + pk["flags"] + plan["flags"],
            "score": attractiveness(plan["ev_eur"], settings.capital_eur, plan["expected_r"]),
        })
    cands = chosen
    return min(need, len(cands))


def market_ctx(T_list: list[dict], fng: dict | int | None, T: float | None = None) -> dict:
    """Market-wide state plus cross-sectional ranks (0 = weakest, 1 = strongest) for the edge model.

    fng: either the current Fear & Greed value, or a {day_ts: value} history (then the
    value published for the previous day is used, which is what was known at T).
    """
    btc = next((t for t in T_list if t["symbol"] in ("PF_XBTUSD", "PI_XBTUSD")), None)
    bt = (btc or {}).get("tech") or {}
    if isinstance(fng, dict) and T is not None:
        day = int(T // 86400 * 86400) - 86400
        fng_v = fng.get(day) or fng.get(day - 86400)
    else:
        fng_v = fng if isinstance(fng, (int, float)) else None
    ctx = {"btc_trend": bt.get("trend_score"), "btc_mom": bt.get("momentum_score"),
           "btc_ret_7d": (bt.get("returns") or {}).get("7d"), "btc_ret_1d": (bt.get("returns") or {}).get("1d"),
           "fng": fng_v, "ranks": {}}
    getters = {
        "ret_7d": lambda t: (t["tech"].get("returns") or {}).get("7d"),
        "ret_30d": lambda t: (t["tech"].get("returns") or {}).get("30d"),
        "ret_1d": lambda t: (t["tech"].get("returns") or {}).get("1d"),
        "funding": lambda t: (t.get("pos") or {}).get("kraken_funding_8h_pct"),
    }
    for key, get in getters.items():
        vals = [(t["symbol"], get(t)) for t in T_list if (t.get("tech") or {}).get("ok")]
        vals = [(s_, v) for s_, v in vals if isinstance(v, (int, float))]
        if len(vals) > 5:
            order = sorted(vals, key=lambda kv: kv[1])
            for i, (s_, _) in enumerate(order):
                ctx["ranks"].setdefault(s_, {})[key] = i / (len(order) - 1)
    return ctx


def edge_row(t: dict, side: str, plan: dict) -> dict:
    """The point-in-time feature record the edge model scores (same in replay and live)."""
    tech = t.get("tech") or {}
    tf = tech.get("timeframes") or {}
    pos = t.get("pos") or {}
    soc = t.get("social") or {}
    ctx = t.get("_ctx") or {}
    rk = (ctx.get("ranks") or {}).get(t["symbol"], {})
    soc_posts = soc.get("posts_48h") if "posts_48h" in soc else (soc.get("bluesky") or {}).get("posts_48h")
    return {
        "side": side, "asset_class": t["inst"]["asset_class"], "setup": plan.get("setup"), "tf": plan.get("tf"),
        "p_emp_win": plan.get("p_emp_win"), "rr": plan.get("rr"), "stop_pct": plan.get("stop_pct"),
        "bt_n": plan.get("bt_n"), "weight_own": plan.get("bt_weight_own"),
        "trend": tech.get("trend_score"), "momentum": tech.get("momentum_score"), "tf_agree": tech.get("tf_agreement"),
        "rsi_1h": (tf.get("1h") or {}).get("rsi"), "rsi_4h": (tf.get("4h") or {}).get("rsi"),
        "rsi_1d": (tf.get("1d") or {}).get("rsi"), "adx_4h": (tf.get("4h") or {}).get("adx"),
        "trend_1d": (tf.get("1d") or {}).get("trend_score"), "trend_4h": (tf.get("4h") or {}).get("trend_score"),
        "trend_1h": (tf.get("1h") or {}).get("trend_score"),
        "dist_e20_4h": (tf.get("4h") or {}).get("dist_ema20_atr"), "bbw_pct_4h": (tf.get("4h") or {}).get("bb_width_pctile"),
        "ret_1d": (tech.get("returns") or {}).get("1d"), "ret_7d": (tech.get("returns") or {}).get("7d"),
        "ret_30d": (tech.get("returns") or {}).get("30d"), "rv_30d": tech.get("realized_vol_30d"),
        "funding_8h": pos.get("kraken_funding_8h_pct"), "pos_score": pos.get("score"),
        "news_n": len(t.get("news") or []), "news_lex": t.get("news_score_lex"), "social_posts": soc_posts,
        "vol_usd": t["tk"]["volume_usd"],
        "btc_trend": ctx.get("btc_trend"), "btc_mom": ctx.get("btc_mom"), "btc_ret_7d": ctx.get("btc_ret_7d"),
        "btc_ret_1d": ctx.get("btc_ret_1d"), "fng": ctx.get("fng"),
        "rk_ret_7d": rk.get("ret_7d"), "rk_ret_30d": rk.get("ret_30d"), "rk_ret_1d": rk.get("ret_1d"),
        "rk_funding": rk.get("funding"),
    }


def rank(T: list[dict], settings: Settings | None = None) -> list[dict]:
    """Order the scan. With settings, picks are promoted first so a scan always has positions."""
    if settings is not None:
        promote_picks(T, settings)
    order = {"trade": 0, "pick": 1, "watch": 2, "no_edge": 3}

    def key(t):
        f = t["final"]
        p = f["plan"] or {}
        if f.get("tier") == "pick":
            return (1, -p.get("expected_r", -9), -f["ev_eur"])
        return (order.get(f.get("tier", "no_edge"), 3), -f["ev_eur"], -p.get("expected_r", -9))

    ranked = sorted(T, key=key)
    for i, t in enumerate(ranked, 1):
        t["final"]["rank"] = i
    return ranked


def portfolio(ranked: list[dict], settings: Settings, used_margin: float = 0.0, open_risk: float = 0.0,
              open_positions: int = 0) -> dict:
    """Pick the book. `used_margin` / `open_risk` account for positions already open."""
    s = settings
    budget = s.capital_eur * s.max_portfolio_margin_pct
    max_total_risk = s.capital_eur * 0.30
    chosen, used, risk_sum, skipped = [], used_margin, open_risk, []
    rets = {}
    for t in ranked:
        k = (t.get("_candles") or {}).get("1h")
        if k is not None and len(k["c"]) > 170:
            rets[t["symbol"]] = np.diff(np.log(k["c"][-169:]))
    for t in ranked:
        f = t["final"]
        if f.get("tier") not in ("trade", "pick"):
            continue
        p = f["plan"]
        weekend = p.get("setup") == "weekend_reversal"
        # Weekend reversals are short (Sunday to Monday open) and have their own capacity:
        # only margin and the portfolio loss cap limit them.
        if not weekend and sum(1 for c in chosen if not c.get("weekend")) + open_positions >= s.max_positions:
            continue
        if used + p["margin_eur"] > budget + 1e-6:
            skipped.append({"symbol": t["symbol"], "reason": "not enough free margin"})
            continue
        if risk_sum + p["max_loss_eur"] > max_total_risk:
            skipped.append({"symbol": t["symbol"], "reason": "portfolio loss cap (30% of capital) reached"})
            continue
        corr_with = None
        for c in chosen:
            a, b = rets.get(t["symbol"]), rets.get(c["symbol"])
            if a is not None and b is not None and len(a) == len(b):
                r = float(np.corrcoef(a, b)[0, 1])
                same_dir = c["side"] == p["side"]
                if same_dir and r > 0.8:
                    corr_with = (c["symbol"], r)
                    break
        if corr_with:
            skipped.append({"symbol": t["symbol"], "reason": f"{corr_with[1]:.2f} correlated with {corr_with[0]} (same bet)"})
            continue
        chosen.append({"symbol": t["symbol"], "display": t["display"], "side": p["side"], "margin_eur": p["margin_eur"],
                       "weekend": weekend, "tier": f.get("tier"),
                       "leverage": p["leverage"], "max_loss_eur": p["max_loss_eur"], "ev_eur": f["ev_eur"]})
        used += p["margin_eur"]
        risk_sum += p["max_loss_eur"]
    return {
        "positions": chosen,
        "margin_used_eur": round(used, 2),
        "margin_budget_eur": round(budget, 2),
        "total_max_loss_eur": round(risk_sum, 2),
        "total_ev_eur": round(sum(c["ev_eur"] for c in chosen), 2),
        "skipped": skipped[:8],
    }


def reweight(p: dict, p_win: float) -> dict:
    """Set P(win) and spread the remainder over loss/timeout in their original proportion."""
    p_win = float(np.clip(p_win, 0.01, 0.97))
    rest = p.get("loss", 0) + p.get("timeout", 0)
    share_loss = p["loss"] / rest if rest > 0 else 1.0
    remaining = 1 - p_win
    return {"win": p_win, "loss": remaining * share_loss, "timeout": remaining * (1 - share_loss),
            "r_timeout": p.get("r_timeout", 0.0)}


def attractiveness(ev_eur: float, capital: float, e_r: float) -> int:
    x = ev_eur / (0.02 * capital)
    return int(round(max(0.0, min(100.0, 50 + 50 * math.tanh(x)))))
