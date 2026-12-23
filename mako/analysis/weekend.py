"""Weekend reversal on stock and index perpetuals.

Kraken's stock/index perps trade 24/7 while NYSE is shut. Over the weekend their price is
set by thin, crypto-driven flow; once CME equity futures reopen (Sunday 18:00 New York) and
NYSE opens on Monday, it is re-anchored to the real market, and much of the weekend move
reverses, often past Friday's close.

Rule (from the one-year replay, docs/backtest-results.md, revision 3):
- signal: the perp moved more than 1% since Friday's 16:00 ET close
- entry: Sunday between 12:00 UTC and 17:45 New York time, fading the move
- exit: one hour after Monday's open (time exit), disaster stop at 3x the weekend move,
  no take-profit (capping at Friday's close gave up most of the gain)
- replay, after 0.45% costs: +0.25% per trade Nov-Jul (n=85), +2.29% Aug-Nov (n=108),
  positive on 21 of 26 contracts
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np

NY = ZoneInfo("America/New_York")
MIN_MOVE = 0.01
STOP_MULT = 3.0
EXPECTED_NET = 0.007  # per-trade net return used for sizing: well below the replay mean (+1.4%)
P_WIN = 0.55
NYSE_HOLIDAYS = {
    date(2025, 11, 27), date(2025, 12, 25), date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3),
    date(2026, 5, 25), date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7), date(2026, 11, 26), date(2026, 12, 25),
    date(2027, 1, 1), date(2027, 1, 18), date(2027, 2, 15), date(2027, 3, 26), date(2027, 5, 31), date(2027, 6, 18),
    date(2027, 7, 5), date(2027, 9, 6), date(2027, 11, 25), date(2027, 12, 24),
}


def window(now: float) -> dict | None:
    """Fri close / Mon exit timestamps when `now` is inside the Sunday entry window."""
    ny = datetime.fromtimestamp(now, NY)
    if ny.weekday() != 6:
        return None
    if now < datetime(ny.year, ny.month, ny.day, 12, tzinfo=ZoneInfo("UTC")).timestamp():
        return None
    if (ny.hour, ny.minute) >= (17, 45):
        return None
    fri = (ny - timedelta(days=2)).date()
    mon = (ny + timedelta(days=1)).date()
    if mon in NYSE_HOLIDAYS or fri in NYSE_HOLIDAYS:
        return None
    fri_close = datetime(fri.year, fri.month, fri.day, 16, 0, tzinfo=NY).timestamp()
    exit_t = datetime(mon.year, mon.month, mon.day, 10, 30, tzinfo=NY).timestamp()
    return {"fri_close": fri_close, "exit": exit_t}


def friday_close(k1h: dict, fri_close: float) -> float | None:
    """Close of the 1h bar that ends at Friday's 16:00 ET close."""
    if not k1h or not len(k1h.get("t", [])):
        return None
    i = int(np.searchsorted(k1h["t"], fri_close - 3600))
    if i < len(k1h["t"]) and abs(k1h["t"][i] - (fri_close - 3600)) < 1:
        return float(k1h["c"][i])
    return None


def signal(t: dict, now: float) -> dict | None:
    if t["inst"]["asset_class"] not in ("stock", "index"):
        return None
    w = window(now)
    if not w:
        return None
    ref = friday_close((t.get("_candles") or {}).get("1h"), w["fri_close"])
    price = t["tk"]["price"]
    if not ref or not price:
        return None
    move = price / ref - 1
    if abs(move) <= MIN_MOVE:
        return None
    return {"move": move, "side": "short" if move > 0 else "long", "fri_close_px": ref, "exit": w["exit"],
            "hold_h": max(1.0, (w["exit"] - now) / 3600)}


def schedule(now: float) -> dict:
    """Timeline of the relevant weekend (this one from Friday's close to Monday's exit, else the next).

    status: "weekday" (before Friday's close), "waiting" (Friday close to the Sunday window),
    "open" (enter now), "hold" (window shut, positions run to Monday's exit), "holiday" (skipped).
    All times are unix seconds; the UI renders them in the viewer's time zone.
    """
    ny = datetime.fromtimestamp(now, NY)
    # Friday of the relevant weekend: this week's, or last week's if we are between Sat and Mon's exit.
    fri = ny.date() - timedelta(days=(ny.weekday() - 4) % 7)
    mon = fri + timedelta(days=3)
    exit_t = datetime(mon.year, mon.month, mon.day, 10, 30, tzinfo=NY).timestamp()
    if now >= exit_t:  # this weekend is over: look at the next one
        fri += timedelta(days=7)
        mon += timedelta(days=7)
    sun = fri + timedelta(days=2)
    utc = ZoneInfo("UTC")
    t = {
        "fri_close": datetime(fri.year, fri.month, fri.day, 16, 0, tzinfo=NY).timestamp(),
        "window_open": datetime(sun.year, sun.month, sun.day, 12, 0, tzinfo=utc).timestamp(),
        "best_from": datetime(sun.year, sun.month, sun.day, 16, 0, tzinfo=NY).timestamp(),
        "window_close": datetime(sun.year, sun.month, sun.day, 17, 45, tzinfo=NY).timestamp(),
        "futures_open": datetime(sun.year, sun.month, sun.day, 18, 0, tzinfo=NY).timestamp(),
        "market_open": datetime(mon.year, mon.month, mon.day, 9, 30, tzinfo=NY).timestamp(),
        "exit": datetime(mon.year, mon.month, mon.day, 10, 30, tzinfo=NY).timestamp(),
    }
    holiday = fri in NYSE_HOLIDAYS or mon in NYSE_HOLIDAYS
    if holiday:
        status = "holiday"
    elif now < t["fri_close"]:
        status = "weekday"
    elif now < t["window_open"]:
        status = "waiting"
    elif now < t["window_close"]:
        status = "open"
    else:
        status = "hold"
    return {**t, "status": status, "holiday": holiday, "now": now,
            "min_move": MIN_MOVE, "stop_mult": STOP_MULT}


def build_plan(t: dict, side: str, move: float, exit_t: float, now: float, settings, eurusd: float,
               risk_cfg: dict | None = None) -> dict | None:
    """Order ticket for one weekend reversal. move = |move since Friday close| (fraction)."""
    from . import risk

    entry = t["tk"]["price"]
    stop_frac = STOP_MULT * move
    hold_h = max(1.0, (exit_t - now) / 3600)
    plan = risk.plan(
        side=side, entry=entry, atr=entry * move, ks=STOP_MULT, kt=2 * STOP_MULT, max_hold_h=hold_h, exp_hold_h=hold_h,
        probs={"win": P_WIN, "loss": 0.1, "timeout": 1 - P_WIN - 0.1, "r_timeout": 0.0}, inst=t["_inst"],
        spread_frac=t["tk"]["spread_frac"], funding_hourly=(t.get("pos") or {}).get("kraken_funding_hourly"),
        settings=settings, eurusd=eurusd, risk_cfg=risk_cfg, e_r_override=EXPECTED_NET / stop_frac,
    )
    if plan["margin_eur"] <= 0:
        return None
    plan.update({"tf": "weekend", "setup": "weekend_reversal", "setup_label": "Weekend reversal (stock perp)",
                 "exit_at": exit_t, "p_green": P_WIN, "expected_net_pct": EXPECTED_NET * 100,
                 "liquid": plan["notional_usd"] <= 0.02 * max(t["tk"]["volume_usd"], 1.0)})
    return plan
