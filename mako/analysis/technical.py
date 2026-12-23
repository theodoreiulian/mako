"""Multi-timeframe technical picture for one instrument."""

from __future__ import annotations

import numpy as np

from . import indicators as ind

TF_WEIGHTS = {"15m": 0.10, "1h": 0.25, "4h": 0.35, "1d": 0.30}


def _r(x, n=4):
    return None if x is None or (isinstance(x, float) and np.isnan(x)) else round(float(x), n)


def snapshot(k: dict) -> dict | None:
    c, h, l, v = k["c"], k["h"], k["l"], k["v"]
    n = len(c)
    if n < 30:
        return None
    price = c[-1]
    e20, e50, e200 = ind.ema(c, 20), ind.ema(c, 50), ind.ema(c, 200)
    rsi = ind.rsi(c, 14)
    _, _, hist = ind.macd(c)
    adx, pdi, mdi = ind.adx(h, l, c, 14)
    atr = ind.atr(h, l, c, 14)
    mid, up, lo = ind.bollinger(c, 20, 2.0)
    width = (up - lo) / mid
    st = ind.supertrend(h, l, c, 10, 3.0)
    vol_avg = ind.sma(v, 20)
    obv = ind.obv(c, v)
    dc_hi, dc_lo = ind.rolling_max(h, 20), ind.rolling_min(l, 20)

    a = ind.last(atr) or 0.0
    last_e20, last_e50, last_e200 = ind.last(e20), ind.last(e50), ind.last(e200)

    # Trend score in [-1, 1]: price/EMA stack, supertrend, directional index.
    votes = []
    if last_e20:
        votes.append(1 if price > last_e20 else -1)
    if last_e20 and last_e50:
        votes.append(1 if last_e20 > last_e50 else -1)
    if last_e50 and last_e200:
        votes.append(1 if last_e50 > last_e200 else -1)
    if st[-1]:
        votes.append(int(st[-1]))
    p, m = ind.last(pdi), ind.last(mdi)
    if p is not None and m is not None:
        votes.append(1 if p > m else -1)
    trend = float(np.mean(votes)) if votes else 0.0
    adx_v = ind.last(adx)
    strength = min(1.0, (adx_v or 15) / 40)

    r = ind.last(rsi)
    h_now = ind.last(hist)
    h_prev = float(hist[-4]) if n > 4 and not np.isnan(hist[-4]) else None
    roc = lambda k_: (price / c[-k_ - 1] - 1) * 100 if n > k_ else None  # noqa: E731
    mom_parts = []
    if r is not None:
        mom_parts.append((r - 50) / 25)
    if h_now is not None and a:
        mom_parts.append(np.clip(h_now / a * 2, -1, 1))
    if h_now is not None and h_prev is not None and a:
        mom_parts.append(np.clip((h_now - h_prev) / a * 4, -1, 1))
    momentum = float(np.clip(np.mean(mom_parts), -1, 1)) if mom_parts else 0.0

    # Relative volume of the last *closed* bar.
    rel_vol = None
    if n > 21 and vol_avg[-2] and not np.isnan(vol_avg[-2]):
        rel_vol = float(v[-2] / vol_avg[-2]) if vol_avg[-2] > 0 else None
    obv_slope = None
    if n > 21:
        span = np.ptp(obv[-20:]) or 1
        obv_slope = float((obv[-1] - obv[-20]) / span)

    dist_e20_atr = (price - last_e20) / a if last_e20 and a else None
    rng = (ind.last(dc_hi) or price) - (ind.last(dc_lo) or price)
    pos_in_range = (price - (ind.last(dc_lo) or price)) / rng if rng > 0 else 0.5

    return {
        "bars": n,
        "price": _r(price, 8),
        "ema20": _r(last_e20, 8),
        "ema50": _r(last_e50, 8),
        "ema200": _r(last_e200, 8),
        "rsi": _r(r, 1),
        "macd_hist_atr": _r(h_now / a if h_now is not None and a else None, 3),
        "adx": _r(adx_v, 1),
        "di_plus": _r(p, 1),
        "di_minus": _r(m, 1),
        "atr": _r(a, 8),
        "atr_pct": _r(a / price * 100 if price else None, 3),
        "bb_width_pct": _r((ind.last(width) or 0) * 100, 3),
        "bb_width_pctile": _r(ind.percentile_rank(width, 120), 0),
        "supertrend": int(st[-1]),
        "rel_volume": _r(rel_vol, 2),
        "obv_slope": _r(obv_slope, 2),
        "dist_ema20_atr": _r(dist_e20_atr, 2),
        "donchian_pos": _r(pos_in_range, 2),
        "roc_5": _r(roc(5), 2),
        "roc_20": _r(roc(20), 2),
        "trend_score": round(trend, 2),
        "trend_strength": round(strength, 2),
        "momentum_score": round(momentum, 2),
    }


def levels(k1d: dict, k4h: dict, price: float, atr_d: float) -> dict:
    """Nearest support/resistance from swing points on 4h and 1d."""
    sup, res = [], []
    for k, left in ((k4h, 4), (k1d, 3)):
        if not k or len(k.get("c", [])) < 20:
            continue
        hs, ls = ind.swing_points(k["h"], k["l"], left, left)
        res += [float(k["h"][i]) for i in hs if k["h"][i] > price]
        sup += [float(k["l"][i]) for i in ls if k["l"][i] < price]
    out = {
        "resistance": sorted(res)[:3],
        "support": sorted(sup, reverse=True)[:3],
    }
    if k1d and len(k1d.get("c", [])) >= 30:
        out["high_30d"] = float(np.max(k1d["h"][-30:]))
        out["low_30d"] = float(np.min(k1d["l"][-30:]))
        out["high_90d"] = float(np.max(k1d["h"][-90:]))
        out["low_90d"] = float(np.min(k1d["l"][-90:]))
    if atr_d:
        if out["resistance"]:
            out["resistance_atr"] = round((out["resistance"][0] - price) / atr_d, 2)
        if out["support"]:
            out["support_atr"] = round((price - out["support"][0]) / atr_d, 2)
    return out


def realized_vol(k1d: dict, days: int = 30) -> float | None:
    c = k1d.get("c", np.array([]))
    if len(c) < days + 1:
        days = len(c) - 1
    if days < 7:
        return None
    r = np.diff(np.log(c[-days - 1:]))
    return float(np.std(r) * np.sqrt(365) * 100)


def returns(k1d: dict) -> dict:
    c = k1d.get("c", np.array([]))
    out = {}
    for label, d in (("1d", 1), ("7d", 7), ("30d", 30), ("90d", 90)):
        if len(c) > d:
            out[label] = round((c[-1] / c[-d - 1] - 1) * 100, 2)
    return out


def analyze(candles: dict[str, dict]) -> dict:
    snaps = {tf: snapshot(k) for tf, k in candles.items() if k and len(k.get("c", [])) >= 30}
    snaps = {tf: s for tf, s in snaps.items() if s}
    if not snaps:
        return {"ok": False}
    wsum = sum(TF_WEIGHTS[tf] for tf in snaps)
    trend = sum(TF_WEIGHTS[tf] * s["trend_score"] for tf, s in snaps.items()) / wsum
    mom = sum(TF_WEIGHTS[tf] * s["momentum_score"] for tf, s in snaps.items()) / wsum
    price = next(iter(snaps.values()))["price"]
    for tf in ("15m", "1h", "4h", "1d"):
        if tf in snaps:
            price = snaps[tf]["price"]
            break
    k1d = candles.get("1d") or {}
    atr_d = snaps.get("1d", {}).get("atr") or (snaps.get("4h", {}).get("atr") or 0) * 2.5
    aligned = [s["trend_score"] for s in snaps.values()]
    agreement = float(np.mean([np.sign(x) == np.sign(trend) for x in aligned if x])) if any(aligned) else 0.0
    signals = describe(snaps)
    return {
        "ok": True,
        "price": price,
        "timeframes": snaps,
        "trend_score": round(trend, 2),
        "momentum_score": round(mom, 2),
        "tf_agreement": round(agreement, 2),
        "levels": levels(k1d, candles.get("4h") or {}, price, atr_d) if price else {},
        "realized_vol_30d": _r(realized_vol(k1d), 1) if k1d else None,
        "returns": returns(k1d) if k1d else {},
        "signals": signals,
    }


def describe(snaps: dict) -> list[str]:
    """Short human-readable observations the LLM and the UI can use."""
    out = []
    for tf, s in snaps.items():
        if s["rsi"] is not None:
            if s["rsi"] >= 75:
                out.append(f"{tf} RSI overbought ({s['rsi']})")
            elif s["rsi"] <= 25:
                out.append(f"{tf} RSI oversold ({s['rsi']})")
        if s["bb_width_pctile"] is not None and s["bb_width_pctile"] <= 10:
            out.append(f"{tf} Bollinger squeeze (width in bottom 10% of last 120 bars)")
        if s["rel_volume"] and s["rel_volume"] >= 2.5:
            out.append(f"{tf} volume spike ({s['rel_volume']}x avg)")
        if s["dist_ema20_atr"] is not None and abs(s["dist_ema20_atr"]) >= 3:
            side = "above" if s["dist_ema20_atr"] > 0 else "below"
            out.append(f"{tf} stretched {abs(s['dist_ema20_atr'])} ATR {side} EMA20")
        if s["adx"] and s["adx"] >= 30:
            d = "up" if s["trend_score"] > 0 else "down"
            out.append(f"{tf} strong trend {d} (ADX {s['adx']})")
        if s["donchian_pos"] is not None and s["donchian_pos"] >= 0.98:
            out.append(f"{tf} at 20-bar high")
        elif s["donchian_pos"] is not None and s["donchian_pos"] <= 0.02:
            out.append(f"{tf} at 20-bar low")
    return out
