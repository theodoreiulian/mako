"""Turn funding, open interest and long/short data into a positioning read.

Score > 0 means positioning favours longs (e.g. crowded shorts that can be
squeezed, or fresh longs confirming an up-move). Score < 0 favours shorts.
"""

from __future__ import annotations

import numpy as np


def analyze(ticker: dict, derivs: dict, price_chg_24h: float | None) -> dict:
    notes: list[str] = []
    parts: list[float] = []

    mark = float(ticker.get("markPrice") or ticker.get("last") or 0)
    k_rate = ticker.get("relativeFundingRate")
    k_pred = ticker.get("relativeFundingRatePrediction")
    k_rate = float(k_rate) if k_rate is not None else None
    k_pred = float(k_pred) if k_pred is not None else None

    venue_rates = []
    for v in ("binance", "bybit", "hyperliquid"):
        r = (derivs.get(v) or {}).get("funding_hourly")
        if r is not None:
            venue_rates.append(r)
    cross = float(np.mean(venue_rates)) if venue_rates else None
    ref = cross if cross is not None else k_rate
    out: dict = {
        "kraken_funding_hourly": k_rate,
        "kraken_funding_8h_pct": round(k_rate * 8 * 100, 4) if k_rate is not None else None,
        "kraken_funding_apr_pct": round(k_rate * 24 * 365 * 100, 1) if k_rate is not None else None,
        "kraken_predicted_8h_pct": round(k_pred * 8 * 100, 4) if k_pred is not None else None,
        "cross_funding_8h_pct": round(cross * 8 * 100, 4) if cross is not None else None,
        "venues": derivs.get("venues", []),
    }
    if ref is not None:
        f8 = ref * 8
        if f8 > 0.0005:
            parts.append(-min(1.0, (f8 - 0.0003) / 0.001))
            notes.append(f"Longs paying high funding ({f8 * 100:.3f}%/8h): crowded long, squeeze-down risk")
        elif f8 < -0.0002:
            parts.append(min(1.0, (-f8) / 0.0006))
            notes.append(f"Negative funding ({f8 * 100:.3f}%/8h): shorts crowded, short-squeeze potential")
        else:
            parts.append(0.0)

    oi_k = float(ticker.get("openInterest") or 0) * mark
    out["oi_usd_kraken"] = round(oi_k)
    total_oi = oi_k + sum((derivs.get(v) or {}).get("oi_usd") or 0 for v in ("binance", "bybit", "hyperliquid"))
    out["oi_usd_total"] = round(total_oi)

    b = derivs.get("binance") or {}
    oi_chg = b.get("oi_change_24h_pct")
    out["oi_change_24h_pct"] = round(oi_chg, 2) if oi_chg is not None else None
    out["oi_change_4h_pct"] = round(b["oi_change_4h_pct"], 2) if b.get("oi_change_4h_pct") is not None else None
    if oi_chg is not None and price_chg_24h is not None:
        if price_chg_24h > 1 and oi_chg > 3:
            parts.append(0.4)
            notes.append("Price up with rising OI: new longs entering (trend confirmation)")
        elif price_chg_24h > 1 and oi_chg < -3:
            parts.append(-0.1)
            notes.append("Price up while OI falls: short covering, weaker rally")
        elif price_chg_24h < -1 and oi_chg > 3:
            parts.append(-0.4)
            notes.append("Price down with rising OI: new shorts pressing")
        elif price_chg_24h < -1 and oi_chg < -3:
            parts.append(0.15)
            notes.append("Price down while OI falls: long liquidations, selling may be exhausting")

    ls = b.get("ls_ratio_accounts") or (derivs.get("bybit") or {}).get("ls_ratio_accounts")
    out["ls_ratio_accounts"] = round(ls, 2) if ls else None
    out["long_accounts_pct"] = round(b.get("long_accounts_pct") or (derivs.get("bybit") or {}).get("long_accounts_pct") or 0, 1) or None
    if ls:
        if ls >= 2.5:
            parts.append(-0.5)
            notes.append(f"Retail heavily long (L/S accounts {ls:.2f}): contrarian bearish")
        elif ls <= 0.8:
            parts.append(0.5)
            notes.append(f"Retail net short (L/S accounts {ls:.2f}): contrarian bullish")
    top = b.get("ls_ratio_top_positions")
    out["ls_ratio_top_positions"] = round(top, 2) if top else None
    if top and ls:
        if top > ls * 1.15:
            parts.append(0.3)
            notes.append("Top traders more long than retail")
        elif top < ls / 1.15:
            parts.append(-0.3)
            notes.append("Top traders more short than retail")
    taker = b.get("taker_buy_sell_6h")
    out["taker_buy_sell_6h"] = round(taker, 3) if taker else None
    if taker:
        if taker > 1.1:
            parts.append(0.25)
            notes.append(f"Aggressive buying (taker buy/sell {taker:.2f} over 6h)")
        elif taker < 0.9:
            parts.append(-0.25)
            notes.append(f"Aggressive selling (taker buy/sell {taker:.2f} over 6h)")

    idx = float(ticker.get("indexPrice") or 0)
    if idx and mark:
        prem = (mark / idx - 1) * 100
        out["premium_pct"] = round(prem, 3)
        if abs(prem) > 0.3:
            notes.append(f"Kraken mark {'above' if prem > 0 else 'below'} index by {abs(prem):.2f}%")

    out["score"] = round(float(np.clip(np.sum(parts) / max(1.5, len(parts) * 0.6), -1, 1)), 2) if parts else 0.0
    out["notes"] = notes
    return out
