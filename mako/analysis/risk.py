"""Position sizing, leverage and loss limits for one trade plan.

Sizing is fractional Kelly on the risk taken at the stop, then fitted into the
user's margin and leverage limits and Kraken's per-contract rules. The
leverage is chosen so the (isolated-margin) liquidation price sits well
beyond the stop, so the stop gets hit first.
"""

from __future__ import annotations

import math

from ..config import Settings

STOP_SLIPPAGE = 0.0005  # extra 0.05% assumed when a stop-market order fills
LIQ_BUFFER = 1.6  # liquidation distance must be at least 1.6x the stop distance


def _round_tick(px: float, tick: float) -> float:
    if not tick or tick <= 0:
        return px
    return round(round(px / tick) * tick, 10)


def funding_drag(sgn: int, funding_hourly: float | None, hours: float) -> float:
    """Expected funding paid (+) or received (-) as a fraction of notional.

    Funding is extrapolated conservatively: adverse funding is charged for the
    whole hold (capped at 2%), favourable funding is only credited for up to
    8 hours (capped at 0.3%) because extreme rates revert quickly.
    """
    paid_per_h = sgn * (funding_hourly or 0.0)
    if paid_per_h >= 0:
        return min(paid_per_h * hours, 0.02)
    return max(paid_per_h * min(hours, 8.0), -0.003)


def expected_r(p_win: float, p_loss: float, p_to: float, r_to: float, rr: float, cost_r: float) -> float:
    return p_win * rr - p_loss + p_to * r_to - cost_r


def plan(
    *,
    side: str,
    entry: float,
    atr: float,
    ks: float,
    kt: float,
    max_hold_h: float,
    exp_hold_h: float,
    probs: dict,
    inst,
    spread_frac: float,
    funding_hourly: float | None,
    settings: Settings,
    eurusd: float,
    risk_cfg: dict | None = None,
    e_r_cap: float | None = None,
    e_r_override: float | None = None,
    risk_frac_override: float | None = None,
    liq_buffer: float = LIQ_BUFFER,
    max_leverage_override: float | None = None,
) -> dict:
    sgn = 1 if side == "long" else -1
    s = ks * atr / entry  # stop distance (fraction of price)
    t = kt * atr / entry  # target distance
    fees_rt = 2 * settings.taker_fee
    funding_cost = funding_drag(sgn, funding_hourly, exp_hold_h)  # >0 = we pay
    cost_frac = fees_rt + spread_frac + funding_cost
    rr = t / s
    cost_r = cost_frac / s
    p_win, p_loss = probs["win"], probs["loss"]
    p_to, r_to = probs.get("timeout", 0.0), probs.get("r_timeout", 0.0)
    e_r = max(-3.0, expected_r(p_win, p_loss, p_to, r_to, rr, cost_r))
    if e_r_cap is not None:  # never expect more than plans like this one actually realised
        e_r = min(e_r, e_r_cap)
    if e_r_override is not None:  # a strategy with its own measured expectancy (weekend reversal, ranked picks)
        e_r = e_r_override

    risk_cfg = {**settings.risk(), **(risk_cfg or {})}
    kelly = max(0.0, e_r) / rr  # fraction of capital to lose at the stop
    risk_frac = min(risk_cfg["kelly_fraction"] * kelly, risk_cfg["max_risk_pct"])
    if risk_frac_override is not None:  # fixed-risk sizing (picks without a proven edge)
        risk_frac = min(risk_frac_override, risk_cfg["max_risk_pct"])
    capital = settings.capital_eur
    risk_eur_target = risk_frac * capital

    loss_per_notional = s + fees_rt + spread_frac + STOP_SLIPPAGE + max(0.0, funding_cost)
    flags: list[str] = []
    if s < 0.0025:
        flags.append("Volatility too low: fees and spread eat most of any move")
        kelly = risk_frac = risk_eur_target = 0.0

    # Leverage: keep liquidation well beyond the stop.
    mm = inst.maint_margin
    lev_safe = 1.0 / (liq_buffer * s + mm + 0.002)
    lev_cap = min(settings.leverage_max, inst.max_leverage, lev_safe)
    if max_leverage_override is not None:
        lev_cap = min(lev_cap, max(settings.leverage_min, max_leverage_override))
    if lev_cap < settings.leverage_min:
        flags.append(f"Stop is wide ({s * 100:.1f}%): even {settings.leverage_min:g}x puts liquidation close")
        lev_cap = settings.leverage_min
    leverage = max(settings.leverage_min, math.floor(lev_cap * 2) / 2)

    notional = risk_eur_target / loss_per_notional if risk_eur_target > 0 else 0.0
    margin = notional / leverage if leverage else 0.0
    max_margin = min(settings.margin_max_eur, capital * settings.max_portfolio_margin_pct)

    if margin > max_margin:
        margin = max_margin
        notional = margin * leverage
        flags.append("Size capped by your max margin")
    if margin < settings.margin_min_eur:
        # Keep the notional the Kelly maths asked for by lowering leverage.
        margin = settings.margin_min_eur
        if notional > 0:
            leverage = max(settings.leverage_min, notional / margin)
        else:
            leverage = settings.leverage_min
        leverage = math.floor(leverage * 2) / 2 or settings.leverage_min
        leverage = max(leverage, settings.leverage_min)
        if margin * leverage > notional * 1.05:
            flags.append("Minimum position (min margin x min leverage) is larger than the Kelly size")
        notional = margin * leverage

    # Contract rounding.
    qty = notional * eurusd / entry
    if inst.min_qty > 0:
        qty = math.floor(qty / inst.min_qty) * inst.min_qty
        if qty < inst.min_qty:
            qty = inst.min_qty
            flags.append("Raised to the minimum order size")
    qty = round(qty, 10)
    notional = qty * entry / eurusd
    margin = notional / leverage

    stop_px = _round_tick(entry * (1 - sgn * s), inst.tick_size)
    target_px = _round_tick(entry * (1 + sgn * t), inst.tick_size)
    liq_dist = max(0.0, 1.0 / leverage - mm)
    liq_px = _round_tick(entry * (1 - sgn * liq_dist), inst.tick_size)

    planned_loss = notional * loss_per_notional
    profit_at_target = notional * (t - fees_rt - spread_frac - funding_cost)
    ev_eur = e_r * notional * (s + STOP_SLIPPAGE)  # E[R] times the money risked per R
    if capital > 0 and planned_loss > capital * risk_cfg["max_risk_pct"] * 1.35:
        flags.append(
            f"Minimum position risks {planned_loss / capital * 100:.1f}% of capital "
            f"(above {risk_cfg['max_risk_pct'] * 100:.0f}% profile cap)"
        )

    return {
        "side": side,
        "entry": entry,
        "stop": stop_px,
        "target": target_px,
        "liquidation": liq_px,
        "stop_pct": round(s * 100, 3),
        "target_pct": round(t * 100, 3),
        "liq_pct": round(liq_dist * 100, 2),
        "liq_buffer_ratio": round(liq_dist / s, 2) if s > 0 else None,
        "rr": round(rr, 2),
        "leverage": round(leverage, 2),
        "margin_eur": round(margin, 2),
        "notional_eur": round(notional, 2),
        "notional_usd": round(notional * eurusd, 2),
        "qty": qty,
        "max_loss_eur": round(planned_loss, 2),
        "worst_case_loss_eur": round(margin + notional * fees_rt, 2),
        "profit_at_target_eur": round(profit_at_target, 2),
        "roi_at_target_pct": round(profit_at_target / margin * 100, 1) if margin else None,
        "expected_roi_pct": round(ev_eur / margin * 100, 2) if margin else None,
        "loss_at_stop_pct_of_margin": round(planned_loss / margin * 100, 1) if margin else None,
        "expected_r": round(e_r, 3),
        "ev_eur": round(ev_eur, 2),
        "ev_pct_of_capital": round(ev_eur / capital * 100, 2),
        "kelly_risk_pct": round(kelly * 100, 2),
        "risk_pct_of_capital": round(planned_loss / capital * 100, 2),
        "cost_pct": round(cost_frac * 100, 3),
        "funding_cost_pct": round(funding_cost * 100, 4),
        "max_hold_h": round(max_hold_h, 1),
        "exp_hold_h": round(exp_hold_h, 1),
        "p_win": round(p_win, 3),
        "p_loss": round(p_loss, 3),
        "p_timeout": round(p_to, 3),
        "flags": flags,
    }
