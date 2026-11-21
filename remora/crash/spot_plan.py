"""Spot-only Kraken xStocks 3-tranche DCA execution planner & diversified crash-dip portfolio builder.

Zero leverage, zero liquidation, zero funding rate — built specifically for buying spot xStocks
during high-VIX crash capitulation with CTA & FOMC event risk ahead.
"""

from __future__ import annotations

import numpy as np


def build_spot_plan(
    bundle: dict,
    scored: dict,
    macro: dict,
    spot_capital_eur: float,
    spot_fee_pct: float,
    eurusd: float,
) -> dict | None:
    """Build a 3-tranche staggered spot entry plan, recovery target, and invalidation floor."""
    tech = bundle.get("tech") or {}
    inst = bundle["inst"]
    price = tech.get("price") or bundle.get("underlying_close") or inst.get("kraken_mid")
    if not price or price <= 0:
        return None

    atr = tech.get("atr14") or price * 0.03
    atr = float(np.clip(atr, price * 0.01, price * 0.08))
    supports = tech.get("support") or []
    diag = macro.get("diagnosis") or {}
    weights = diag.get("tranche_weights") or [0.40, 0.35, 0.25]

    # Tranche 1: current market / Monday open limit (if Kraken weekend mark has >1% premium, anchor to underlying close)
    t1_px = price
    # Tranche 2: pullback into CTA air pocket (~1.25 ATR lower or nearest support within 3%-9%)
    t2_raw = price - 1.25 * atr
    near_sup = [s for s in supports if 0.90 * price <= s <= 0.975 * price]
    t2_px = near_sup[0] if near_sup else t2_raw
    t2_px = min(t2_px, price * 0.97)

    # Tranche 3: deep panic / FOMC shock (~2.5 ATR lower or deeper support within 8%-18%)
    t3_raw = price - 2.5 * atr
    deep_sup = [s for s in supports if 0.80 * price <= s <= t2_px * 0.975]
    t3_px = deep_sup[0] if deep_sup else t3_raw
    t3_px = min(t3_px, t2_px * 0.955)

    avg_entry = weights[0] * t1_px + weights[1] * t2_px + weights[2] * t3_px

    # Structural invalidation / mental stop reference (spot: no forced liquidation, capital-preservation level)
    stop_px = round(max(t3_px * 0.93, avg_entry - 2.6 * atr), 2)
    stop_pct = round((1.0 - stop_px / avg_entry) * 100.0, 1)

    # Medium-term recovery target (30-90 trading days):
    # Blend technical rebound toward 50d SMA / 65% of crash retrace + discounted analyst consensus target.
    cands = []
    peak52 = tech.get("peak_52w")
    sma50 = tech.get("sma50")
    tgt_mean = (scored.get("valuation_metrics") or {}).get("target_mean")
    if sma50 and sma50 > price * 1.04:
        cands.append(sma50)
    if peak52 and peak52 > price * 1.06:
        # 60% retracement of crash drawdown
        cands.append(price + 0.60 * (peak52 - price))
    if tgt_mean and tgt_mean > price * 1.06:
        # Haircut Street consensus by 12% for conservative spot swing target
        cands.append(price + 0.85 * (tgt_mean - price))
    if not cands:
        cands = [avg_entry * 1.15]
    target_px = round(float(np.median(cands)), 2)
    # Keep target realistic: at least +8% and at most +55% above avg entry
    target_px = round(float(np.clip(target_px, avg_entry * 1.08, avg_entry * 1.55)), 2)
    upside_pct = round((target_px / avg_entry - 1.0) * 100.0, 1)

    # Costs: 2x spot fee (entry + exit) + Kraken spread
    spread_frac = (inst.get("kraken_spread_pct") or 0.25) / 100.0
    roundtrip_cost_pct = round((2.0 * spot_fee_pct + spread_frac) * 100.0, 2)

    # Recovery probability estimate from shrunk empirical 20d dip-bounce + quality/safety tilt
    bt = scored.get("dip_backtest") or {}
    p_base = float(bt.get("win_20d", 0.58))
    pillars = scored.get("pillars") or {}
    tilt = (
        (pillars.get("quality", 55) - 55) * 0.0020
        + (pillars.get("valuation", 55) - 55) * 0.0018
        + (pillars.get("safety", 70) - 70) * 0.0025
    )
    p_recover = round(float(np.clip(p_base + tilt, 0.22, 0.82)), 3)

    net_up = max(0.0, upside_pct - roundtrip_cost_pct)
    net_dn = stop_pct + roundtrip_cost_pct
    rr = round(net_up / net_dn, 2) if net_dn > 0 else 1.0
    ev_pct = round(p_recover * net_up - (1.0 - p_recover) * net_dn, 2)

    # Suggested per-position spot allocation based on tier & score
    tier = scored.get("tier")
    if tier == "strong_buy":
        alloc_share = 0.20 if scored["score"] >= 76 else 0.16
    elif tier == "accumulate":
        alloc_share = 0.12
    elif tier == "speculative":
        alloc_share = 0.07
    elif tier == "defensive":
        alloc_share = 0.10
    else:
        alloc_share = 0.0

    alloc_eur = round(spot_capital_eur * alloc_share, 2)
    alloc_usd = alloc_eur * eurusd
    qty_est = round(alloc_usd / avg_entry, 4) if avg_entry > 0 else 0.0
    tranches = [
        {
            "label": "Tranche 1 · Now / Open",
            "pct": int(round(weights[0] * 100)),
            "price": round(t1_px, 2),
            "eur": round(alloc_eur * weights[0], 2),
            "trigger": "Immediate oversold entry (use limit near Friday close if weekend premium >1%)",
        },
        {
            "label": "Tranche 2 · CTA Pullback",
            "pct": int(round(weights[1] * 100)),
            "price": round(t2_px, 2),
            "eur": round(alloc_eur * weights[1], 2),
            "trigger": f"Resting limit {((t2_px / price) - 1) * 100:.1f}% below current for CTA selling wave",
        },
        {
            "label": "Tranche 3 · FOMC / Deep Support",
            "pct": int(round(weights[2] * 100)),
            "price": round(t3_px, 2),
            "eur": round(alloc_eur * weights[2], 2),
            "trigger": f"Dry powder {((t3_px / price) - 1) * 100:.1f}% below current into Dec 8–9 FOMC",
        },
    ]

    return {
        "entry_now": round(t1_px, 2),
        "avg_entry": round(avg_entry, 2),
        "target": target_px,
        "invalidation": stop_px,
        "upside_pct": upside_pct,
        "downside_to_stop_pct": stop_pct,
        "rr": rr,
        "p_recover": p_recover,
        "ev_pct": ev_pct,
        "ev_eur": round(alloc_eur * ev_pct / 100.0, 2),
        "roundtrip_cost_pct": roundtrip_cost_pct,
        "alloc_eur": alloc_eur,
        "alloc_pct": round(alloc_share * 100.0, 1),
        "qty_est": qty_est,
        "max_loss_at_stop_eur": round(alloc_eur * net_dn / 100.0, 2),
        "profit_at_target_eur": round(alloc_eur * net_up / 100.0, 2),
        "horizon": "30–90 trading days (spot)",
        "tranches": tranches,
    }


def build_spot_portfolio(ranked: list[dict], macro: dict, spot_capital_eur: float) -> dict:
    """Build a diversified, sector-capped Kraken xStocks spot dip-buying basket with VIX-regime cash reserve."""
    diag = macro.get("diagnosis") or {}
    cash_reserve_pct = float(diag.get("cash_reserve_pct", 0.20))
    deployable = spot_capital_eur * (1.0 - cash_reserve_pct)
    max_per_sector = deployable * 0.40  # prevent stacking 100% into semis
    max_positions = 6

    chosen: list[dict] = []
    skipped: list[dict] = []
    used = 0.0
    by_sector: dict[str, float] = {}

    for item in ranked:
        if len(chosen) >= max_positions:
            break
        tier = item.get("tier")
        plan = item.get("spot_plan")
        inst = item.get("inst") or {}
        if tier not in ("strong_buy", "accumulate") or not plan or plan["alloc_eur"] <= 0 or plan.get("ev_pct", 0) <= 0:
            continue
        if inst.get("tradability") == "not_on_kraken":
            skipped.append({"ticker": item["underlying"], "reason": "not listed on Kraken xStocks"})
            continue

        sec = (item.get("summary") or {}).get("sector") or ("ETF" if inst.get("is_etf") else "Other")
        want = min(plan["alloc_eur"], deployable - used)
        if want < max(20.0, spot_capital_eur * 0.05):
            continue
        if by_sector.get(sec, 0.0) + want > max_per_sector + 1e-6:
            avail_sec = max(0.0, max_per_sector - by_sector.get(sec, 0.0))
            if avail_sec < max(25.0, spot_capital_eur * 0.06):
                skipped.append({"ticker": item["underlying"], "reason": f"sector cap ({sec} >= 40% of deployed)"})
                continue
            want = round(avail_sec, 2)

        t1_eur = round(want * (plan["tranches"][0]["pct"] / 100.0), 2)
        chosen.append({
            "underlying": item["underlying"],
            "xstock": item["xstock"],
            "name": item["name"],
            "tier": tier,
            "archetype": item["archetype"],
            "sector": sec,
            "score": item["score"],
            "alloc_eur": round(want, 2),
            "alloc_pct": round(want / spot_capital_eur * 100.0, 1),
            "tranche1_eur": t1_eur,
            "resting_eur": round(want - t1_eur, 2),
            "ev_eur": round(want * plan["ev_pct"] / 100.0, 2),
            "upside_pct": plan["upside_pct"],
            "tradability": inst.get("tradability"),
        })
        used += want
        by_sector[sec] = by_sector.get(sec, 0.0) + want

    t1_total = round(sum(p["tranche1_eur"] for p in chosen), 2)
    resting_total = round(sum(p["resting_eur"] for p in chosen), 2)
    cash_reserve = round(spot_capital_eur - used, 2)
    return {
        "capital_eur": round(spot_capital_eur, 2),
        "target_cash_reserve_pct": round(cash_reserve_pct * 100.0, 0),
        "deployed_eur": round(used, 2),
        "tranche1_now_eur": t1_total,
        "resting_limits_eur": resting_total,
        "cash_reserve_eur": cash_reserve,
        "total_ev_eur": round(sum(p["ev_eur"] for p in chosen), 2),
        "positions": chosen,
        "skipped": skipped[:8],
    }
