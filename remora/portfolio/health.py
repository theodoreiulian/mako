"""Portfolio health scoring, hold/close/set-stop/rotate recommendations & Crash Dips replacement engine."""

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


def _spot_analysis_is_crypto(analysis: dict) -> bool:
    return "crash_metrics" in analysis or "pos" in analysis or "plans" in analysis


def evaluate_spot_position(
    pos: dict[str, Any],
    analysis: dict[str, Any] | None,
    macro: dict[str, Any] | None,
    portfolio_ctx: dict[str, Any],
) -> dict[str, Any]:
    """Compute Spot position health score, hold/close/trim/rotate recommendation, and rationale."""
    atype = pos.get("asset_type", "crypto")
    diag = (macro or {}).get("diagnosis") or {}
    vix_close = ((macro or {}).get("vix") or {}).get("close") or 22.0
    target_cash_pct = float(diag.get("cash_reserve_pct", 0.20)) * 100.0
    cash_pct = float(portfolio_ctx.get("cash_pct") or 0.0)
    weight = float(pos.get("weight_pct") or 0.0)
    pnl_pct = pos.get("unrealized_pnl_pct")

    if atype in ("fiat", "stablecoin"):
        excess = cash_pct > target_cash_pct + 8.0 and (pos.get("value_eur") or 0.0) >= 50.0
        action = "deploy_excess" if excess else "reserve"
        action_label = "DEPLOY EXCESS" if excess else "CASH RESERVE"
        score = 82.0 if excess else 92.0
        reasons = [f"Zero volatility dry powder ({weight:.1f}% of Spot portfolio)."]
        risks = []
        if excess:
            next_step = (
                f"Spot dry powder is {cash_pct:.0f}% vs {target_cash_pct:.0f}% macro target — "
                "consider deploying excess in staggered tranches into top Crash Dips Strong Buy candidates."
            )
            risks.append(f"Cash reserve exceeds macro regime target ({target_cash_pct:.0f}%) by {cash_pct - target_cash_pct:.0f}%.")
        else:
            next_step = f"Keep as crash buffer alongside {target_cash_pct:.0f}% macro dry-powder guideline."
        return {
            "health_score": score,
            "health_status": "healthy",
            "thesis_score": 90.0,
            "execution_score": score,
            "sub_scores": {"setup": 90.0, "safety": 98.0, "technical": 85.0, "portfolio_fit": score},
            "action": action,
            "action_label": action_label,
            "urgency": "low",
            "summary": next_step,
            "reasons_to_hold": reasons,
            "risks_and_warnings": risks,
            "next_step": next_step,
            "needs_replacement": False,
        }

    # Fallback when full Crash Dips / research analysis hasn't been run yet
    if not analysis:
        fit = 78.0
        risks = []
        if weight > 35.0:
            fit -= 28.0
            risks.append(f"High single-asset concentration ({weight:.1f}% of Spot portfolio).")
        elif weight > 25.0:
            fit -= 15.0
            risks.append(f"Elevated single-asset weight ({weight:.1f}% of Spot portfolio).")
        if pnl_pct is not None and pnl_pct < -20.0:
            fit -= 12.0
            risks.append(f"Sitting on {pnl_pct:.1f}% unrealized drawdown without a fresh thesis check.")
        score = round(_clip(0.55 * 55.0 + 0.45 * fit), 1)
        action = "trim" if weight >= 32.0 else "hold"
        action_label = "TRIM / REBALANCE" if action == "trim" else "ANALYZE / HOLD"
        return {
            "health_score": score,
            "health_status": health_status_for(score),
            "thesis_score": 55.0,
            "execution_score": round(_clip(fit), 1),
            "sub_scores": {"setup": 55.0, "safety": 60.0, "technical": 55.0, "portfolio_fit": round(_clip(fit), 1)},
            "action": action,
            "action_label": action_label,
            "urgency": "medium" if action == "trim" else "low",
            "summary": "Live balance synced; click Analyze Portfolio to run full 6/7-pillar Crash Dips fundamentals & technical audit.",
            "reasons_to_hold": ["Held on Spot with 0x leverage and zero liquidation risk."],
            "risks_and_warnings": risks or ["Full Crash Dips analysis pending for this asset."],
            "next_step": "Run Analyze Portfolio (or inspect in Crash Dips) to score hold vs replacement options.",
            "needs_replacement": False,
        }

    is_crypto_model = _spot_analysis_is_crypto(analysis)
    pillars = analysis.get("pillars") or {}
    cat = analysis.get("catalysts") or {}
    inst = analysis.get("inst") or {}
    nar = analysis.get("narrative") or {}
    red_flags = cat.get("red_flags") or []
    bull_cues = cat.get("bull_cues") or []

    setup_score = float(analysis.get("score") or 50.0)

    if is_crypto_model:
        # Crypto Spot held long-only
        long_pen = float(cat.get("long_penalty") or 0.0)
        long_bon = float(cat.get("long_bonus") or 0.0)
        safety_score = _clip(85.0 - long_pen + long_bon * 0.5)
        t_obj = pillars.get("technical") or {}
        tech_score = float(t_obj.get("score") if isinstance(t_obj, dict) else 50.0)
        cm = analysis.get("crash_metrics") or {}
        rsi = cm.get("rsi_1d") or cm.get("rsi_4h")
        dd = cm.get("dd_from_peak")
        vs_sma200 = cm.get("vs_sma200_1d_pct")
        tier = analysis.get("tier") or "watch"
        upside_mean = None
        is_impaired = long_pen >= 24.0
        is_leveraged = False
        sector = analysis.get("group") or "Crypto"
        sp = None
        bt = {}
    else:
        safety_score = float(pillars.get("safety") or 60.0)
        tech_score = float(pillars.get("technical") or 50.0)
        tech = analysis.get("tech") or {}
        bt = analysis.get("dip_backtest") or {}
        if (bt.get("win_20d") or 0) >= 0.60:
            tech_score = _clip(tech_score + 5.0)
        tier = analysis.get("tier") or "avoid"
        vm = analysis.get("valuation_metrics") or {}
        upside_mean = vm.get("upside_mean_pct")
        is_impaired = bool(cat.get("has_structural_impairment"))
        is_leveraged = bool(inst.get("is_leveraged"))
        rsi = tech.get("rsi14")
        dd = tech.get("dd_52w")
        vs_sma200 = tech.get("vs_sma200")
        if rsi is not None and rsi >= 72.0:
            tech_score = _clip(tech_score - 12.0)
        # Do not double-penalize healthy Crash Dips dip buys simply for trading >25% below 200-SMA
        if vs_sma200 is not None and vs_sma200 < -25.0 and (is_impaired or tier not in ("strong_buy", "accumulate")):
            tech_score = _clip(tech_score - 8.0)
        sector = (analysis.get("summary") or {}).get("sector") or ("ETF" if inst.get("is_etf") else "Other")
        sp = analysis.get("spot_plan")

    if is_impaired:
        safety_score = min(safety_score, 35.0)
    if is_leveraged and vix_close >= 25.0:
        safety_score = min(safety_score, 22.0)

    # Sub-score 4: Portfolio Fit (concentration, drawdown trap, weekend basis, sector cap)
    fit_score = 92.0
    if weight > 40.0:
        fit_score -= 32.0
    elif weight > 25.0:
        fit_score -= 18.0
    elif weight > 18.0:
        fit_score -= 8.0

    sec_weight = float((portfolio_ctx.get("sector_weights") or {}).get(sector) or 0.0)
    if sec_weight > 40.0 and sector not in ("Other", "ETF"):
        fit_score -= 12.0

    if pnl_pct is not None:
        if pnl_pct <= -25.0 and setup_score < 54.0:
            fit_score -= 14.0
        elif pnl_pct >= 20.0 and rsi is not None and rsi >= 68.0:
            fit_score -= 10.0

    basis = analysis.get("weekend_basis_pct")
    if basis is not None and basis >= 2.0:
        fit_score -= 8.0
    fit_score = _clip(fit_score)

    health_score = round(
        _clip(0.50 * setup_score + 0.25 * safety_score + 0.10 * tech_score + 0.15 * fit_score),
        1,
    )

    # Explicit Hold / Close / Rotate / Trim / Hold & Add verdict
    if (is_impaired and tier in ("avoid", "no_edge")) or (is_leveraged and vix_close >= 26.0) or health_score < 38.0:
        action, action_label, urgency = "close", "CLOSE / EXIT", "critical"
    elif health_score < 56.0 or (tier in ("avoid", "speculative", "no_edge") and setup_score < 55.0):
        action, action_label, urgency = "rotate", "ROTATE / REPLACE", "high"
    elif (
        weight >= 30.0
        or (rsi is not None and rsi >= 72.0 and (pnl_pct or 0.0) >= 15.0)
        or (upside_mean is not None and upside_mean < -5.0)
    ):
        action, action_label, urgency = "trim", "TRIM / REBALANCE", "medium"
    elif (
        tier in ("strong_buy", "strong_trade")
        and health_score >= 72.0
        and weight <= 22.0
        and not is_impaired
    ):
        action, action_label, urgency = "hold_add", "HOLD & ADD", "low"
    else:
        action, action_label, urgency = "hold", "HOLD", "low"

    # Enforce Action-to-Status coherence
    if action == "close":
        health_score = min(health_score, 37.0)
    elif action == "rotate":
        health_score = min(health_score, 54.0)
    elif action == "hold_add" and not is_impaired and weight <= 22.0 and setup_score >= 70.0:
        health_score = max(health_score, 74.0)
    health_score = round(_clip(health_score), 1)
    status = health_status_for(health_score)

    reasons: list[str] = []
    risks: list[str] = []

    if setup_score >= 68.0:
        reasons.append(f"Strong Crash Dips composite score ({setup_score:.1f}/100, {tier.replace('_', ' ')}).")
    elif setup_score >= 56.0:
        reasons.append(f"Constructive Crash Dips score ({setup_score:.1f}/100).")
    if upside_mean is not None and upside_mean >= 15.0:
        reasons.append(f"Wall Street consensus implies {upside_mean:+.1f}% upside to mean target.")
    if bt.get("win_20d") is not None and bt["win_20d"] >= 0.58:
        reasons.append(f"Empirical 20d post-dip bounce win rate is {bt['win_20d'] * 100:.0f}% (med {bt.get('med_20d_pct', 0):+.1f}%).")
    for pt in (nar.get("bull_points") or [])[:2]:
        reasons.append(pt)
    for bc in bull_cues[:1]:
        reasons.append(f"{bc['label']}: {bc.get('detail', '')[:110]}")

    for rf in red_flags[:3]:
        risks.append(f"{rf['label']}: {rf.get('detail', '')[:110]}")
    if weight > 25.0:
        risks.append(f"Concentration risk: represents {weight:.1f}% of Spot portfolio (target ≤20–25%).")
    if sec_weight > 40.0 and sector not in ("Other", "ETF"):
        risks.append(f"Sector concentration: {sector} is {sec_weight:.1f}% of Spot portfolio (>40% cap).")
    if upside_mean is not None and upside_mean < 0:
        risks.append(f"Trading {abs(upside_mean):.1f}% above Wall Street mean price target.")
    if not risks:
        for pt in (nar.get("bear_points") or [])[:2]:
            risks.append(pt)

    if action == "close":
        next_step = (
            f"Exit on liquidity/rallies — {analysis.get('tier_reason') or 'structural/decay risks outweigh upside'}. "
            "Review Crash Dips replacement candidates below."
        )
    elif action == "rotate":
        next_step = (
            f"Consider rotating into a higher-conviction Crash Dips candidate (current score {setup_score:.1f}/100, tier {tier.replace('_', ' ')})."
        )
    elif action == "trim":
        next_step = (
            f"Trim 25–40% to bring weight below 25% or lock gains (RSI {rsi if rsi is not None else 'n/a'}). "
            "Redeploy trimmed proceeds into top unheld Crash Dips dips."
        )
    elif action == "hold_add" and sp:
        t2 = (sp.get("tranches") or [None, None])[1]
        t3 = (sp.get("tranches") or [None, None, None])[2]
        lvl_txt = (
            f"Stage resting dip-add bids near T2 ${t2['price']} / T3 ${t3['price']}; "
            if (t2 and t3)
            else ""
        )
        next_step = f"Hold core position. {lvl_txt}Recovery target ${sp.get('target')} (invalidation ref ${sp.get('invalidation')})."
    elif sp:
        next_step = f"Hold spot position with recovery target ${sp.get('target')} and invalidation reference ${sp.get('invalidation')}."
    else:
        next_step = "Hold position; monitor technicals and upcoming macro catalysts."

    summary_txt = f"{action_label}: {pos['display']} scores {health_score:.0f}/100 health"
    if dd is not None:
        summary_txt += f" ({dd:.1f}% off peak"
        if rsi is not None:
            summary_txt += f", RSI {rsi:.1f}"
        summary_txt += ")"
    summary_txt += "."

    return {
        "health_score": health_score,
        "health_status": status,
        "thesis_score": round(_clip(setup_score), 1),
        "execution_score": round(_clip(fit_score), 1),
        "sub_scores": {
            "setup": round(_clip(setup_score), 1),
            "safety": round(_clip(safety_score), 1),
            "technical": round(_clip(tech_score), 1),
            "portfolio_fit": round(_clip(fit_score), 1),
        },
        "action": action,
        "action_label": action_label,
        "urgency": urgency,
        "summary": summary_txt,
        "reasons_to_hold": reasons[:4],
        "risks_and_warnings": risks[:4],
        "next_step": next_step,
        "needs_replacement": action in ("close", "rotate"),
    }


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

def find_spot_replacements(
    pos: dict[str, Any],
    held_underlyings: set[str],
    spot_scan_results: list[dict[str, Any]],
    perp_scan_results: list[dict[str, Any]],
    sector_weights: dict[str, float],
    limit: int = 3,
) -> list[dict[str, Any]]:
    """Suggest stronger Spot replacements from Crash Dips Spot & Perps analyses."""
    atype = pos.get("asset_type", "crypto")
    if atype in ("fiat", "stablecoin"):
        return []

    cur_u = (pos.get("underlying") or pos.get("asset") or "").upper()
    cur_score = float(((pos.get("analysis") or {}).get("score")) or 50.0)
    cur_sector = (((pos.get("analysis") or {}).get("summary") or {}).get("sector")) or ""
    cur_sec_wt = float(sector_weights.get(cur_sector, 0.0))

    cands: list[tuple[float, dict[str, Any]]] = []

    if atype == "xstock":
        for item in spot_scan_results or []:
            u = (item.get("underlying") or "").upper()
            if not u or u == cur_u or u in held_underlyings:
                continue
            tier = item.get("tier")
            inst = item.get("inst") or {}
            if tier not in ("strong_buy", "accumulate") or inst.get("tradability") == "not_on_kraken":
                continue
            if (item.get("catalysts") or {}).get("has_structural_impairment"):
                continue

            sc = float(item.get("score") or 0.0)
            cand_sec = (item.get("summary") or {}).get("sector") or "Other"
            cand_sec_wt = float(sector_weights.get(cand_sec, 0.0))
            sp = item.get("spot_plan") or {}
            bt = item.get("dip_backtest") or {}
            vm = item.get("valuation_metrics") or {}

            rank_score = sc + (sc - cur_score) * 0.5
            if cand_sec == cur_sector and cur_sec_wt <= 40.0:
                match_type = "Same-Sector Upgrade"
                rank_score += 8.0
            elif cur_sec_wt > 40.0 and cand_sec != cur_sector and cand_sec_wt < 25.0:
                match_type = "Diversification Upgrade"
                rank_score += 10.0
            elif cand_sec_wt < 25.0:
                match_type = "Quality Crash Dip"
                rank_score += 4.0
            else:
                match_type = "Crash Dips Top Pick"

            if inst.get("tradability") == "online_24_7":
                rank_score += 4.0
            if (sp.get("ev_pct") or 0) > 0:
                rank_score += min(6.0, sp["ev_pct"] * 0.5)

            rationale = (
                f"{item.get('archetype') or 'Quality Dip'} · Dip Score {sc:.0f}/100 "
                f"({sc - cur_score:+.0f} vs {cur_u})"
            )
            if vm.get("upside_mean_pct") is not None:
                rationale += f" · Street upside {vm['upside_mean_pct']:+.1f}%"
            if bt.get("win_20d") is not None:
                rationale += f" · 20d bounce {bt['win_20d'] * 100:.0f}%"

            cands.append((
                rank_score,
                {
                    "symbol": item.get("xstock") or u,
                    "xstock": item.get("xstock"),
                    "underlying": u,
                    "name": item.get("name") or u,
                    "mode": "spot",
                    "tier": tier,
                    "score": round(sc, 1),
                    "score_delta": round(sc - cur_score, 1),
                    "match_type": match_type,
                    "sector": cand_sec,
                    "tradability": inst.get("tradability"),
                    "price": (item.get("tech") or {}).get("price") or inst.get("kraken_mid"),
                    "upside_pct": sp.get("upside_pct") or vm.get("upside_mean_pct"),
                    "ev_pct": sp.get("ev_pct"),
                    "bounce_20d": round(bt["win_20d"] * 100.0, 0) if bt.get("win_20d") is not None else None,
                    "rationale": rationale,
                },
            ))
    else:
        # Crypto / commodity spot replacement from Perps Crash Dips LONG leaders
        for item in perp_scan_results or []:
            if item.get("effective_asset_class") != "crypto":
                continue
            disp = (item.get("display") or "").upper()
            if not disp or disp == cur_u or disp in held_underlyings:
                continue
            if item.get("tier") not in ("strong_trade", "tactical_trade", "watch"):
                continue
            if item.get("best_side") != "long":
                continue
            if ((item.get("catalysts") or {}).get("long_penalty") or 0) >= 24.0:
                continue

            sc = float(item.get("score") or 0.0)
            lp = (item.get("plans") or {}).get("long") or {}
            cm = item.get("crash_metrics") or {}
            cg = item.get("cg") or {}
            rank_score = sc + (sc - cur_score) * 0.4 + ((lp.get("expected_r") or 0) * 35.0)
            if (cg.get("rank") or 999) <= 20:
                rank_score += 8.0

            rationale = f"{item.get('archetype') or 'Crypto Long'} · Score {sc:.0f}/100"
            if cg.get("rank"):
                rationale += f" · MCap #{cg['rank']}"
            if cm.get("ret_7d") is not None:
                rationale += f" · 7d {cm['ret_7d']:+.1f}%"

            cands.append((
                rank_score,
                {
                    "symbol": item.get("symbol"),
                    "xstock": disp,
                    "underlying": disp,
                    "name": item.get("name") or disp,
                    "mode": "perps",
                    "tier": item.get("tier"),
                    "score": round(sc, 1),
                    "score_delta": round(sc - cur_score, 1),
                    "match_type": "Crypto Quality Long",
                    "sector": item.get("group") or "Crypto",
                    "price": cm.get("price"),
                    "upside_pct": lp.get("target_pct"),
                    "ev_pct": round((lp.get("expected_r") or 0) * 10.0, 1),
                    "bounce_20d": round(lp["p_green"] * 100.0, 0) if lp.get("p_green") is not None else None,
                    "rationale": rationale,
                },
            ))

        # Also offer top Spot xStocks quality dips as cross-asset diversification upgrades
        if len(cands) < limit:
            for item in (spot_scan_results or [])[:8]:
                u = (item.get("underlying") or "").upper()
                if not u or u in held_underlyings or item.get("tier") != "strong_buy":
                    continue
                if (item.get("inst") or {}).get("tradability") == "not_on_kraken":
                    continue
                sc = float(item.get("score") or 0.0)
                sp = item.get("spot_plan") or {}
                cands.append((
                    sc - 4.0,
                    {
                        "symbol": item.get("xstock") or u,
                        "xstock": item.get("xstock"),
                        "underlying": u,
                        "name": item.get("name") or u,
                        "mode": "spot",
                        "tier": item.get("tier"),
                        "score": round(sc, 1),
                        "score_delta": round(sc - cur_score, 1),
                        "match_type": "Cross-Asset Equity Dip",
                        "sector": (item.get("summary") or {}).get("sector") or "Equity",
                        "price": (item.get("tech") or {}).get("price"),
                        "upside_pct": sp.get("upside_pct"),
                        "ev_pct": sp.get("ev_pct"),
                        "bounce_20d": None,
                        "rationale": f"Spot xStock Strong Buy ({sc:.0f}/100) · Target +{sp.get('upside_pct', 0):.1f}%",
                    },
                ))

    cands.sort(key=lambda x: -x[0])
    return [c[1] for c in cands[:limit]]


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
    spot_data: dict[str, Any] | None,
    deriv_data: dict[str, Any] | None,
    macro: dict[str, Any] | None,
    spot_scan_results: list[dict[str, Any]],
    perp_scan_results: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compute portfolio-wide health score, concentration/risk alerts, top swaps & idle cash ideas."""
    spot_pos = (spot_data or {}).get("positions") or []
    spot_sum = (spot_data or {}).get("summary") or {}
    deriv_pos = (deriv_data or {}).get("positions") or []
    deriv_acct = (deriv_data or {}).get("account") or {}

    # Weighted Spot health
    spot_val = float(spot_sum.get("total_value_eur") or 0.0)
    spot_w_sum = sum((p.get("value_eur") or 0.0) * ((p.get("health") or {}).get("health_score") or 70.0) for p in spot_pos)
    spot_health = round(spot_w_sum / spot_val, 1) if spot_val > 0 else None

    # Weighted Derivatives health
    deriv_notional = sum(p.get("notional_eur") or 0.0 for p in deriv_pos)
    deriv_eq = float(deriv_acct.get("margin_equity_eur") or 0.0)
    if deriv_pos and deriv_notional > 0:
        deriv_health = round(
            sum((p.get("notional_eur") or 0.0) * ((p.get("health") or {}).get("health_score") or 60.0) for p in deriv_pos)
            / deriv_notional,
            1,
        )
    elif (deriv_data or {}).get("connected"):
        deriv_health = 90.0  # flat with collateral ready
    else:
        deriv_health = None

    # Combined total health
    if spot_health is not None and deriv_health is not None:
        tot_wt = max(spot_val, 1.0) + max(deriv_eq, 1.0)
        overall_health = round((spot_health * max(spot_val, 1.0) + deriv_health * max(deriv_eq, 1.0)) / tot_wt, 1)
    elif spot_health is not None:
        overall_health = spot_health
    elif deriv_health is not None:
        overall_health = deriv_health
    else:
        overall_health = 0.0

    # Action counts
    all_positions = [p for p in spot_pos if p.get("asset_type") not in ("fiat", "stablecoin")] + deriv_pos
    counts = {
        "hold": 0,
        "hold_add": 0,
        "watch_trim": 0,
        "close_rotate": 0,
        "set_stop": 0,
        "missing_stops": sum(1 for p in deriv_pos if not p.get("has_stop_loss")),
    }
    for p in all_positions:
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

    # Sector breakdown across Spot holdings
    sector_vals: dict[str, float] = {}
    for p in spot_pos:
        if p.get("asset_type") in ("fiat", "stablecoin"):
            sec = "Cash / Stablecoins"
        elif p.get("asset_type") in ("crypto", "commodity"):
            sec = "Crypto & Gold"
        else:
            sec = ((p.get("analysis") or {}).get("summary") or {}).get("sector") or "Equities / ETFs"
        sector_vals[sec] = sector_vals.get(sec, 0.0) + (p.get("value_eur") or 0.0)
    sector_breakdown = [
        {"sector": k, "value_eur": round(v, 2), "weight_pct": round(v / spot_val * 100.0, 1) if spot_val > 0 else 0.0}
        for k, v in sorted(sector_vals.items(), key=lambda kv: -kv[1])
    ]

    # Portfolio-wide risk alerts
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
                "detail": "Book carries unhedged directional beta; consider a Crash Dips opposite-side hedge.",
            })

    for sb in sector_breakdown:
        if sb["sector"] not in ("Cash / Stablecoins", "Crypto & Gold") and sb["weight_pct"] > 40.0:
            alerts.append({
                "severity": "high",
                "venue": "spot",
                "symbol": sb["sector"],
                "title": f"Sector concentration: {sb['sector']} is {sb['weight_pct']:.0f}% of Spot (>40% cap)",
                "detail": "Consider rotating weaker holdings in this sector into uncorrelated Crash Dips opportunities.",
            })

    for p in spot_pos:
        if p.get("asset_type") not in ("fiat", "stablecoin") and (p.get("weight_pct") or 0) >= 30.0:
            alerts.append({
                "severity": "medium",
                "venue": "spot",
                "symbol": p["display"],
                "title": f"Single-position concentration: {p['display']} is {p['weight_pct']:.1f}% of Spot",
                "detail": "Size exceeds 25% guideline; trim on strength or diversify.",
            })

    diag = (macro or {}).get("diagnosis") or {}
    target_cash_pct = float(diag.get("cash_reserve_pct", 0.20)) * 100.0
    spot_cash_pct = float(spot_sum.get("cash_pct") or 0.0)
    spot_cash_eur = float(spot_sum.get("cash_value_eur") or 0.0)
    if (spot_data or {}).get("connected") and spot_val >= 50.0 and spot_cash_pct < max(5.0, target_cash_pct - 10.0):
        alerts.append({
            "severity": "medium",
            "venue": "spot",
            "symbol": "CASH",
            "title": f"Low dry powder ({spot_cash_pct:.0f}% cash vs {target_cash_pct:.0f}% macro target)",
            "detail": "Keep extra cash reserve for staggered T2/T3 dip buying during CTA/FOMC volatility.",
        })

    # Top Crash Dips Replacement Swaps across both venues
    top_swaps: list[dict[str, Any]] = []
    for p in all_positions:
        h = p.get("health") or {}
        reps = p.get("replacements") or []
        if not reps:
            continue
        if h.get("action") in ("close", "rotate", "close_rotate") or (h.get("health_score") or 100) < 62.0:
            best_rep = reps[0]
            top_swaps.append({
                "venue": p.get("venue"),
                "current_symbol": p.get("symbol") or p.get("asset"),
                "current_display": p.get("display"),
                "current_side": p.get("side"),
                "current_health": h.get("health_score"),
                "current_action": h.get("action_label"),
                "current_value_eur": p.get("value_eur") or p.get("notional_eur") or 0.0,
                "replacement": best_rep,
            })
    top_swaps.sort(key=lambda s: (s.get("current_health") or 100.0))

    # Idle Cash Deployment Ideas when dry powder exceeds macro regime reserve
    idle_cash_ideas: list[dict[str, Any]] = []
    excess_cash_eur = max(0.0, spot_cash_eur - spot_val * (target_cash_pct / 100.0))
    if spot_cash_pct > target_cash_pct + 5.0 and excess_cash_eur >= 40.0 and spot_scan_results:
        held_u = {(p.get("underlying") or p.get("asset") or "").upper() for p in spot_pos}
        top_buys = [
            it for it in spot_scan_results
            if it.get("tier") in ("strong_buy", "accumulate")
            and (it.get("inst") or {}).get("tradability") != "not_on_kraken"
            and (it.get("underlying") or "").upper() not in held_u
            and not (it.get("catalysts") or {}).get("has_structural_impairment")
        ][:3]
        if top_buys:
            per_pick = round(excess_cash_eur / len(top_buys), 2)
            for it in top_buys:
                sp = it.get("spot_plan") or {}
                idle_cash_ideas.append({
                    "underlying": it.get("underlying"),
                    "xstock": it.get("xstock"),
                    "name": it.get("name"),
                    "tier": it.get("tier"),
                    "score": it.get("score"),
                    "suggested_eur": per_pick,
                    "entry_now": sp.get("entry_now"),
                    "target": sp.get("target"),
                    "upside_pct": sp.get("upside_pct"),
                    "ev_pct": sp.get("ev_pct"),
                })

    return {
        "overall_health_score": overall_health,
        "overall_health_status": health_status_for(overall_health) if (spot_pos or deriv_pos) else "healthy",
        "spot_health_score": spot_health,
        "deriv_health_score": deriv_health,
        "action_counts": counts,
        "sector_breakdown": sector_breakdown,
        "alerts": alerts,
        "top_swaps": top_swaps[:5],
        "idle_cash_ideas": idle_cash_ideas,
        "excess_cash_eur": round(excess_cash_eur, 2),
        "target_cash_pct": round(target_cash_pct, 0),
    }
