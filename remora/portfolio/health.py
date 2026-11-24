"""Perp position health scoring, hold/close/set-stop/rotate recommendations & Perpetuals-scan replacement engine."""

from __future__ import annotations

from typing import Any


def _clip(x: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, float(x)))


def health_status_for(score: float) -> str:
    if score >= 72.0:
        return "healthy"
    if score >= 55.0:
        return "watch"
    if score >= 38.0:
        return "at_risk"
    return "critical"


def evaluate_deriv_position(
    pos: dict[str, Any],
    analysis: dict[str, Any] | None,
    macro: dict[str, Any] | None,
    portfolio_ctx: dict[str, Any],
) -> dict[str, Any]:
    """Side-aware Derivatives position health audit, protective stop check, and hold/close call."""
    user_side = (pos.get("side") or "long").lower()
    opp_side = "short" if user_side == "long" else "long"
    sgn = 1 if user_side == "long" else -1
    mark = float(pos.get("mark_price") or pos.get("entry_price") or 0.0)
    has_stop = bool(pos.get("has_stop_loss"))
    dist_liq = pos.get("dist_to_liq_pct")
    lev = float(pos.get("leverage") or 1.0)
    roe = float(pos.get("roe_pct") or 0.0)
    hold_h = pos.get("hold_hours")
    f8 = pos.get("funding_8h_pct")
    daily_fund = float(pos.get("est_daily_funding_eur") or 0.0)

    plans = (analysis or {}).get("plans") or {}
    user_plan = plans.get(user_side)
    opp_plan = plans.get(opp_side)
    stop_pct = float((user_plan or {}).get("stop_pct") or 0.0)
    safe_lev = float((user_plan or {}).get("leverage") or 5.0)

    # Risk & Safety sub-score (single-tier penalties — no double-counting across stop/liq/clearance)
    safety_score = 96.0
    risks: list[str] = []
    reasons: list[str] = []

    if not has_stop:
        if dist_liq is not None and dist_liq < 12.0:
            safety_score -= 30.0
            risks.append(
                f"NO STOP-LOSS ORDER DETECTED with tight liquidation ({dist_liq:.1f}% away) — uncapped liquidation exposure."
            )
        else:
            safety_score -= 24.0
            risks.append("NO STOP-LOSS ORDER DETECTED on Kraken Futures — position faces uncapped downside risk.")
    else:
        reasons.append(f"Protected by active stop-loss at {pos.get('stop_loss_price')} ({pos.get('dist_to_stop_pct')}% away).")

    req_clearance = stop_pct * 1.4 if stop_pct > 0 else 15.0
    if dist_liq is not None:
        if dist_liq < 6.0 or (stop_pct > 0 and dist_liq < stop_pct):
            safety_score -= 48.0
            if stop_pct > 0 and dist_liq < stop_pct:
                risks.append(
                    f"CRITICAL: Liquidation ({dist_liq:.1f}% at {pos.get('est_liquidation')}) sits inside recommended {stop_pct:.1f}% stop distance."
                )
            else:
                risks.append(f"CRITICAL: Liquidation only {dist_liq:.1f}% away ({pos.get('est_liquidation')}).")
        elif dist_liq < 10.0 or (stop_pct > 0 and dist_liq < stop_pct * 1.2):
            safety_score -= 30.0
            risks.append(f"Tight liquidation distance ({dist_liq:.1f}% away at {pos.get('est_liquidation')}).")
        elif dist_liq < max(15.0, req_clearance):
            safety_score -= 14.0
            if stop_pct > 0 and dist_liq < req_clearance:
                risks.append(
                    f"Liquidation ({dist_liq:.1f}%) sits inside recommended 1.4× stop clearance ({stop_pct:.1f}%)."
                )
            else:
                risks.append(f"Moderate liquidation buffer ({dist_liq:.1f}% away).")
        else:
            reasons.append(f"Healthy liquidation buffer ({dist_liq:.1f}% away at {pos.get('est_liquidation')}).")

    if analysis and user_plan and lev > safe_lev * 1.35:
        safety_score -= 12.0
        risks.append(f"Effective leverage ({lev:.1f}x) exceeds volatility-adjusted safe cap ({safe_lev:.1f}x).")

    # Carry health sub-score (15%)
    signed_f8 = sgn * (f8 or 0.0)  # >0 = user pays
    if f8 is None:
        carry_score = 72.0
    elif daily_fund > 0 or signed_f8 < -0.005:
        carry_score = min(96.0, 82.0 + abs(signed_f8) * 300.0)
        reasons.append(f"Earning favourable funding carry ({f8:+.4f}%/8h ≈ {daily_fund:+.2f} €/day).")
    elif signed_f8 <= 0.02:
        carry_score = 76.0
    elif signed_f8 <= 0.04:
        carry_score = 52.0
        risks.append(f"Paying moderate funding ({f8:+.4f}%/8h ≈ {daily_fund:+.2f} €/day).")
    elif signed_f8 <= 0.06:
        carry_score = 34.0
        risks.append(f"Adverse funding drag ({f8:+.4f}%/8h ≈ {daily_fund:+.2f} €/day).")
    else:
        carry_score = 18.0
        risks.append(f"Severe funding bleed ({f8:+.4f}%/8h ≈ {daily_fund:+.2f} €/day).")

    if analysis:
        pos_mod = analysis.get("pos") or {}
        cross_f8 = pos_mod.get("cross_funding_8h_pct")
        if user_side == "short" and cross_f8 is not None and cross_f8 <= -0.15:
            carry_score = min(carry_score, 58.0)
            risks.append(
                f"Global cross-exchange funding is negative ({cross_f8:+.3f}%/8h) — shorts face squeeze pressure."
            )
        elif user_side == "long" and cross_f8 is not None and cross_f8 >= 0.15:
            carry_score = min(carry_score, 58.0)
            risks.append(
                f"Global cross-exchange funding is crowded positive ({cross_f8:+.3f}%/8h) — long squeeze pressure."
            )

    if not analysis:
        safety_score = _clip(safety_score)
        edge_score = 55.0
        struct_score = 55.0
        health_score = round(_clip(0.40 * edge_score + 0.25 * safety_score + 0.20 * struct_score + 0.15 * carry_score), 1)
        if dist_liq is not None and dist_liq < 6.0:
            action, action_label, urgency = "close", "CLOSE", "critical"
        elif (dist_liq is not None and dist_liq < 12.0) or safety_score < 35.0:
            action, action_label, urgency = "reduce", "DE-LEVERAGE / REDUCE", "high"
        elif not has_stop:
            action, action_label, urgency = "set_stop", "HOLD · SET STOP", "medium"
        else:
            action, action_label, urgency = "hold", "HOLD", "low"
        if action == "close":
            health_score = min(health_score, 37.0)
        elif action == "reduce":
            health_score = min(health_score, 54.0)
        elif action == "set_stop":
            health_score = min(health_score, 71.0)
        health_score = round(_clip(health_score), 1)
        thesis_score = round(_clip(0.60 * edge_score + 0.25 * struct_score + 0.15 * carry_score), 1)
        return {
            "health_score": health_score,
            "health_status": health_status_for(health_score),
            "thesis_score": thesis_score,
            "execution_score": round(safety_score, 1),
            "sub_scores": {
                "edge_alignment": edge_score,
                "risk_safety": round(safety_score, 1),
                "carry_health": round(_clip(carry_score), 1),
                "market_structure": struct_score,
            },
            "action": action,
            "action_label": action_label,
            "urgency": urgency,
            "flip_opportunity": False,
            "recommended_stop": None,
            "recommended_target": None,
            "user_side_plan": None,
            "opp_side_plan": None,
            "summary": "Live perpetual position synced; run Analyze Portfolio for full 7-pillar Crash Dips directional verdict.",
            "reasons_to_hold": reasons[:4],
            "risks_and_warnings": risks[:4],
            "next_step": "Click Analyze Portfolio to evaluate directional thesis, exact stop/target levels & replacements.",
            "needs_replacement": action in ("close", "reduce"),
        }

    rec_side = analysis.get("recommended_side") or "none"
    best_side = analysis.get("best_side") or "none"
    tier = analysis.get("tier") or "watch"
    user_er = user_plan.get("expected_r") if user_plan else None
    opp_er = opp_plan.get("expected_r") if opp_plan else None
    tech = analysis.get("tech") or {}
    cat = analysis.get("catalysts") or {}
    pillars = analysis.get("pillars") or {}
    flags = analysis.get("flags") or []
    has_severe_risk = bool(cat.get("has_tail_event")) or any(
        any(tok in str(fl).lower() for tok in ("spread", "volatility", "squeeze", "liquidity", "open interest", "exploit", "halt", "suspended"))
        for fl in flags
    )

    # 1. Edge Alignment (40%)
    if rec_side == user_side:
        base_edge = 86.0 if tier == "strong_trade" else 80.0
        edge_score = _clip(base_edge + _clip((user_er or 0.1) * 35.0, 0.0, 12.0))
        reasons.append(
            f"Aligned with Crash Dips active {user_side.upper()} signal "
            f"({tier.replace('_', ' ')}, E[R] {user_er:+.2f}R)."
        )
    elif rec_side == opp_side:
        edge_score = max(12.0, 34.0 - _clip((opp_er or 0.1) * 60.0, 0.0, 22.0))
        risks.append(
            f"CONFLICT: Crash Dips actively recommends the OPPOSITE side ({opp_side.upper()}, "
            f"E[R] {opp_er:+.2f}R vs your {user_side.upper()} {user_er if user_er is not None else 'n/a'}R)."
        )
    elif best_side == user_side and (user_er is not None and user_er >= -0.02):
        if tier in ("watch", "no_edge") and has_severe_risk:
            edge_score = _clip(56.0 + _clip(user_er * 35.0, -8.0, 0.0))
            risks.append(
                f"Crash Dips capped this setup at {tier.replace('_', ' ').upper()}: {analysis.get('tier_reason') or 'elevated execution or tail risk'}."
            )
        else:
            edge_score = _clip(62.0 + _clip(user_er * 65.0, -6.0, 12.0))
            reasons.append(f"Direction leans {user_side.upper()} (best side in Crash Dips model, E[R] {user_er:+.2f}R).")
    elif user_er is not None and user_er >= -0.05:
        edge_score = 50.0
    else:
        edge_score = max(18.0, 42.0 + _clip((user_er or -0.1) * 80.0, -24.0, 0.0))
        if user_er is not None:
            risks.append(f"Negative model expectancy for {user_side.upper()} ({user_er:+.2f}R after costs & funding).")

    safety_score = _clip(safety_score)

    # 4. Market Structure & Catalysts (20%) — strategy-coherent for counter-trend setups
    t_sc = float(tech.get("trend_score") or 0.0) * sgn
    m_sc = float(tech.get("momentum_score") or 0.0) * sgn
    base_struct = 60.0 + 18.0 * t_sc + 14.0 * m_sc
    if pillars and all(k in pillars for k in ("dislocation", "fundamentals", "catalysts")):
        p_dis = float((pillars.get("dislocation") or {}).get("bias") or 0.0) * sgn
        p_fnd = float((pillars.get("fundamentals") or {}).get("bias") or 0.0) * sgn
        p_cat = float((pillars.get("catalysts") or {}).get("bias") or 0.0) * sgn
        pillar_struct = 54.0 + 20.0 * p_dis + 14.0 * p_fnd + 12.0 * p_cat
        struct_score = 0.55 * pillar_struct + 0.45 * base_struct
    else:
        struct_score = base_struct

    strat = (user_plan or {}).get("strategy") or ""
    if rec_side == user_side and strat in ("capitulation_bounce", "mean_reversion", "relief_fade", "crowded_fade"):
        # Do not penalize active counter-trend Crash Dips signals for exploiting crash stretches
        struct_score = max(struct_score, 66.0 if tier == "strong_trade" else 62.0)

    if cat.get("has_tail_event"):
        struct_score -= 20.0
        risks.append("Active security exploit, trading halt, or insolvency tail risk.")
    elif cat.get("event_risk") == "high":
        struct_score -= 12.0
        risks.append("High binary event / catalyst risk inside swing window.")
    if user_side == "long" and (cat.get("long_penalty") or 0.0) >= 24.0:
        struct_score -= 18.0
        for rf in (cat.get("red_flags") or [])[:2]:
            risks.append(f"{rf['label']}: {rf.get('detail', '')[:100]}")
    struct_score = _clip(struct_score)

    thesis_score = round(_clip(0.60 * edge_score + 0.25 * struct_score + 0.15 * carry_score), 1)
    execution_score = round(safety_score, 1)
    health_score = round(
        _clip(0.40 * edge_score + 0.25 * safety_score + 0.20 * struct_score + 0.15 * carry_score),
        1,
    )
    flip_opportunity = bool(rec_side == opp_side and opp_er is not None and opp_er >= 0.08)

    # Recommended stop & target anchored around live mark price
    rec_stop = rec_target = None
    if user_plan and mark > 0:
        spct = float(user_plan.get("stop_pct") or 4.0) / 100.0
        tpct = float(user_plan.get("target_pct") or 10.0) / 100.0
        m_stop = user_plan.get("stop")
        m_tgt = user_plan.get("target")
        rec_stop = m_stop if (m_stop and sgn * (mark - m_stop) > 0) else round(mark * (1.0 - sgn * spct), 6)
        rec_target = m_tgt if (m_tgt and sgn * (m_tgt - mark) > 0) else round(mark * (1.0 + sgn * tpct), 6)

    max_hold_h = float((user_plan or {}).get("max_hold_h") or 120.0)

    # Action verdict priority
    if (
        (dist_liq is not None and dist_liq < 6.0)
        or flip_opportunity
        or health_score < 38.0
        or (user_er is not None and user_er < -0.12 and edge_score < 45.0)
    ):
        action = "close"
        action_label = f"CLOSE (FLIP {opp_side.upper()})" if flip_opportunity else "CLOSE"
        urgency = "critical"
    elif health_score < 54.0 and (user_er is None or user_er < 0.0 or has_severe_risk):
        action, action_label, urgency = "close_rotate", "CLOSE & ROTATE", "high"
    elif (
        (dist_liq is not None and dist_liq < 12.0)
        or (stop_pct > 0 and dist_liq is not None and dist_liq < stop_pct)
        or lev > max(safe_lev * 1.4, 8.0)
        or safety_score < 35.0
    ):
        action, action_label, urgency = "reduce", "DE-LEVERAGE / REDUCE", "high"
    elif not has_stop and health_score >= 50.0:
        action, action_label, urgency = "set_stop", "HOLD · SET STOP", "medium"
    elif roe >= 25.0 or (hold_h is not None and hold_h > max_hold_h * 0.85):
        action, action_label, urgency = "tighten_tp", "TIGHTEN STOP / TAKE PARTIAL", "low"
    else:
        action, action_label, urgency = "hold", "HOLD", "low"

    # Strict Action-to-Status Coherence Bounds
    if action == "close":
        health_score = min(health_score, 37.0)
    elif action in ("close_rotate", "reduce") or safety_score < 35.0:
        health_score = min(health_score, 54.0)
    elif action == "set_stop":
        health_score = min(health_score, 71.0)
    elif action in ("hold", "tighten_tp") and rec_side == user_side and safety_score >= 80.0 and not cat.get("has_tail_event"):
        health_score = max(health_score, 76.0)
    health_score = round(_clip(health_score), 1)
    status = health_status_for(health_score)

    if action == "close":
        if flip_opportunity:
            next_step = (
                f"Close {user_side.upper()} position immediately — Crash Dips signals strong {opp_side.upper()} "
                f"({opp_er:+.2f}R, EV {opp_plan.get('ev_eur', 0):+.2f} €) or rotate into a higher-EV perp below."
            )
        else:
            next_step = "Close position to cap downside risk / invalidation and reallocate margin into higher-conviction setups."
    elif action == "close_rotate":
        next_step = f"Edge has deteriorated ({user_er:+.2f}R) — close and rotate margin into top Perps Crash Dips picks below."
    elif action == "reduce":
        next_step = f"Trim size or add collateral to widen liquidation buffer (>15%) and align toward {safe_lev:.1f}x safe leverage."
    elif action == "set_stop":
        next_step = (
            f"Direction remains intact, but place a reduce-only stop-loss near {rec_stop} "
            f"(target {rec_target}) immediately on Kraken Futures."
        )
    elif action == "tighten_tp":
        next_step = (
            f"Position is extended ({roe:+.1f}% ROE"
            + (f", held {hold_h:.0f}h" if hold_h is not None else "")
            + f") — trail stop-loss closer to lock profits toward {rec_target or 'target'}."
        )
    else:
        next_step = f"Hold {user_side.upper()} position; monitor stop at {pos.get('stop_loss_price') or rec_stop} and target {rec_target}."

    if thesis_score >= 70.0 and execution_score < 50.0:
        summary_txt = (
            f"{action_label}: {pos['display']} {user_side.upper()} ({lev:.1f}x) health {health_score:.0f}/100 "
            f"— thesis {thesis_score:.0f}/100, execution/risk {execution_score:.0f}/100"
        )
    elif thesis_score < 55.0 and execution_score >= 70.0:
        summary_txt = (
            f"{action_label}: {pos['display']} {user_side.upper()} ({lev:.1f}x) health {health_score:.0f}/100 "
            f"— setup/edge degraded ({thesis_score:.0f}/100)"
        )
    else:
        summary_txt = f"{action_label}: {pos['display']} {user_side.upper()} ({lev:.1f}x) health {health_score:.0f}/100"
        if user_er is not None:
            summary_txt += f" · model E[R] {user_er:+.2f}R"
    summary_txt += "."

    return {
        "health_score": health_score,
        "health_status": status,
        "thesis_score": thesis_score,
        "execution_score": execution_score,
        "sub_scores": {
            "edge_alignment": round(_clip(edge_score), 1),
            "risk_safety": round(safety_score, 1),
            "carry_health": round(_clip(carry_score), 1),
            "market_structure": round(struct_score, 1),
        },
        "action": action,
        "action_label": action_label,
        "urgency": urgency,
        "flip_opportunity": flip_opportunity,
        "recommended_stop": rec_stop,
        "recommended_target": rec_target,
        "user_side_plan": user_plan,
        "opp_side_plan": opp_plan,
        "summary": summary_txt,
        "reasons_to_hold": reasons[:4],
        "risks_and_warnings": risks[:4],
        "next_step": next_step,
        "needs_replacement": action in ("close", "close_rotate"),
    }


# ---------- Crash Dips Replacement Engine ----------

def find_deriv_replacements(
    pos: dict[str, Any],
    open_perp_symbols: set[str],
    perp_scan_results: list[dict[str, Any]],
    net_exposure_eur: float,
    limit: int = 3,
) -> list[dict[str, Any]]:
    """Suggest higher-expectancy Kraken Perpetual replacements from Crash Dips Perps mode."""
    cur_sym = (pos.get("symbol") or "").upper()
    cur_group = ((pos.get("analysis") or {}).get("group")) or ""
    cur_score = float(((pos.get("analysis") or {}).get("score")) or 50.0)
    cur_er = float((((pos.get("health") or {}).get("user_side_plan") or {}).get("expected_r")) or -0.05)

    cands: list[tuple[float, dict[str, Any]]] = []
    for item in perp_scan_results or []:
        sym = (item.get("symbol") or "").upper()
        if not sym or sym == cur_sym or sym in open_perp_symbols:
            continue
        if item.get("tier") not in ("strong_trade", "tactical_trade"):
            continue
        side = item.get("recommended_side")
        if side not in ("long", "short"):
            continue
        inst = item.get("inst") or {}
        if not inst.get("region_ok", True):
            continue
        p = item.get("recommended_plan") or {}
        if not p or (p.get("ev_eur") or 0) <= 0:
            continue

        sc = float(item.get("score") or 0.0)
        er = float(p.get("expected_r") or 0.0)
        rank_score = sc + (er - cur_er) * 90.0 + (p.get("ev_eur") or 0.0) * 0.5

        if (net_exposure_eur > 200.0 and side == "short") or (net_exposure_eur < -200.0 and side == "long"):
            match_type = "Portfolio Hedge"
            rank_score += 10.0
        elif cur_group and item.get("group") == cur_group:
            match_type = "Same-Group Upgrade"
            rank_score += 6.0
        else:
            match_type = f"Top {side.upper()} Setup"

        rationale = (
            f"{side.upper()} {item.get('archetype') or ''} · Score {sc:.0f}/100 · "
            f"E[R] {er:+.2f}R (EV {p.get('ev_eur', 0):+.2f} € @ {p.get('leverage')}x)"
        )
        cands.append((
            rank_score,
            {
                "symbol": sym,
                "display": item.get("display") or sym,
                "name": item.get("name") or sym,
                "mode": "perps",
                "side": side,
                "tier": item.get("tier"),
                "score": round(sc, 1),
                "score_delta": round(sc - cur_score, 1),
                "expected_r": round(er, 3),
                "ev_eur": p.get("ev_eur"),
                "margin_eur": p.get("margin_eur"),
                "leverage": p.get("leverage"),
                "p_win": p.get("p_win"),
                "rr": p.get("rr"),
                "match_type": match_type,
                "rationale": rationale,
            },
        ))

    cands.sort(key=lambda x: -x[0])
    return [c[1] for c in cands[:limit]]


# ---------- Portfolio-Level Health Audit ----------

def summarize_portfolio_health(
    deriv_data: dict[str, Any] | None,
    macro: dict[str, Any] | None,
    perp_scan_results: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compute account-wide health score, margin/stop/beta alerts and top replacement swaps."""
    deriv_pos = (deriv_data or {}).get("positions") or []
    deriv_acct = (deriv_data or {}).get("account") or {}

    # Notional-weighted position health
    deriv_notional = sum(p.get("notional_eur") or 0.0 for p in deriv_pos)
    if deriv_pos and deriv_notional > 0:
        overall_health = round(
            sum((p.get("notional_eur") or 0.0) * ((p.get("health") or {}).get("health_score") or 60.0) for p in deriv_pos)
            / deriv_notional,
            1,
        )
    elif (deriv_data or {}).get("connected"):
        overall_health = 90.0  # flat with collateral ready
    else:
        overall_health = 0.0

    # Action counts
    counts = {
        "hold": 0,
        "hold_add": 0,
        "watch_trim": 0,
        "close_rotate": 0,
        "set_stop": 0,
        "missing_stops": sum(1 for p in deriv_pos if not p.get("has_stop_loss")),
    }
    for p in deriv_pos:
        act = (p.get("health") or {}).get("action") or "hold"
        if act == "hold":
            counts["hold"] += 1
        elif act == "hold_add":
            counts["hold_add"] += 1
        elif act in ("trim", "reduce", "tighten_tp"):
            counts["watch_trim"] += 1
        elif act == "set_stop":
            counts["set_stop"] += 1
        elif act in ("close", "rotate", "close_rotate"):
            counts["close_rotate"] += 1

    # Account-wide risk alerts
    alerts: list[dict[str, str]] = []
    if counts["missing_stops"] > 0:
        syms = ", ".join(p["display"] for p in deriv_pos if not p.get("has_stop_loss"))
        alerts.append({
            "severity": "critical" if (deriv_acct.get("margin_utilization_pct") or 0) > 50 else "high",
            "venue": "derivatives",
            "symbol": syms,
            "title": f"{counts['missing_stops']} open perpetual position(s) without a stop-loss ({syms})",
            "detail": "Set reduce-only stop-loss orders on Kraken Futures at the recommended invalidation levels.",
        })

    m_util = float(deriv_acct.get("margin_utilization_pct") or 0.0)
    if m_util >= 80.0:
        alerts.append({
            "severity": "critical",
            "venue": "derivatives",
            "symbol": "MARGIN",
            "title": f"Critical Derivatives margin utilization ({m_util:.0f}%)",
            "detail": "De-leverage or close weakest positions immediately to protect against cross-margin liquidation.",
        })
    elif m_util >= 60.0:
        alerts.append({
            "severity": "high",
            "venue": "derivatives",
            "symbol": "MARGIN",
            "title": f"Elevated Derivatives margin utilization ({m_util:.0f}%)",
            "detail": "Maintain higher available margin buffer during high-VIX volatility.",
        })

    if len(deriv_pos) >= 3:
        lc = deriv_acct.get("long_count", 0)
        sc = deriv_acct.get("short_count", 0)
        if lc == len(deriv_pos) or sc == len(deriv_pos):
            sd_lbl = "LONG" if lc == len(deriv_pos) else "SHORT"
            alerts.append({
                "severity": "medium",
                "venue": "derivatives",
                "symbol": "BETA",
                "title": f"All {len(deriv_pos)} open perpetuals are {sd_lbl}",
                "detail": "Book carries unhedged directional beta; consider an opposite-side hedge from the Perpetuals scan.",
            })

    # Top replacement swaps from the Perpetuals scan
    top_swaps: list[dict[str, Any]] = []
    for p in deriv_pos:
        h = p.get("health") or {}
        reps = p.get("replacements") or []
        if not reps:
            continue
        if h.get("action") in ("close", "rotate", "close_rotate") or (h.get("health_score") or 100) < 62.0:
            top_swaps.append({
                "venue": "derivatives",
                "current_symbol": p.get("symbol"),
                "current_display": p.get("display"),
                "current_side": p.get("side"),
                "current_health": h.get("health_score"),
                "current_action": h.get("action_label"),
                "current_value_eur": p.get("notional_eur") or 0.0,
                "replacement": reps[0],
            })
    top_swaps.sort(key=lambda s: (s.get("current_health") or 100.0))

    return {
        "overall_health_score": overall_health,
        "overall_health_status": health_status_for(overall_health) if deriv_pos else "healthy",
        "deriv_health_score": overall_health if (deriv_data or {}).get("connected") else None,
        "action_counts": counts,
        "alerts": alerts,
        "top_swaps": top_swaps[:5],
    }
