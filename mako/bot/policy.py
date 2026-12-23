"""The bot's trading decisions, as pure functions: what to open, extend or close, and why.

Priority rule: weekly trades come first. A weekly position is only ever closed by its own stop,
target, deadline or a reversed signal, never to make room for a Sunday trade; Sunday trades get
whatever margin, risk and contracts the weekly book leaves free.
"""

from __future__ import annotations

from datetime import datetime, timezone

SLOT_CATCHUP_S = 2 * 3600
# Listed as "stocks" by Kraken but have no earnings of their own.
FUNDS = {"SPY", "QQQ", "GLD", "SOXL", "SOXS", "EWZ", "EWY"}


# ------------------------------------------------------------------ schedule

def weekly_slot(now: float, hours: list[int]) -> tuple[str, float] | None:
    """The scan slot that is due at `now` (key, slot time), if any started within the catch-up window."""
    d = datetime.fromtimestamp(now, timezone.utc)
    for h in sorted(hours, reverse=True):
        t = d.replace(hour=h, minute=0, second=0, microsecond=0).timestamp()
        if t <= now < t + SLOT_CATCHUP_S:
            return f"weekly:{d:%Y-%m-%d}T{h:02d}", t
    return None


def next_weekly_slot(now: float, hours: list[int]) -> float:
    d = datetime.fromtimestamp(now, timezone.utc)
    for day in range(2):
        for h in sorted(hours):
            t = d.replace(hour=h, minute=0, second=0, microsecond=0).timestamp() + day * 86400
            if t > now:
                return t
    return now + 86400


def can_enter_weekly(now: float, weekdays: list[int]) -> bool:
    return datetime.fromtimestamp(now, timezone.utc).weekday() in weekdays


def sunday_entry_at(sched: dict, offset_min: int) -> float:
    return min(sched["best_from"] + offset_min * 60, sched["window_close"] - 600)


# ------------------------------------------------------------------ weekly book

def signal(r: dict | None, bar: float) -> str | None:
    """The side to trade if this contract scores at or above the bar, else None. Contracts the scanner
    blocked for safety, or sees no edge in, never qualify whatever their score."""
    if not r or r.get("tier") in (None, "no_edge") or r.get("risk_blockers") or (r.get("score") or 0) < bar:
        return None
    side = r.get("recommended_side") if r.get("recommended_side") in ("long", "short") else r.get("best_side")
    return side if side in ("long", "short") and (r.get("plans") or {}).get(side) else None


def review_held(trades: list[dict], results: list[dict], w: dict) -> list[dict]:
    """What the new scan says about positions already open: extend, close on a reversed signal, or hold."""
    by = {r["symbol"]: r for r in results}
    out = []
    for t in trades:
        if t["source"] == "sunday" or t["status"] != "open":
            continue
        r = by.get(t["symbol"])
        side = signal(r, w["min_score"])
        base = {"trade": t, "symbol": t["symbol"], "side": t["side"], "row": r}
        if side == t["side"]:
            if w["extend_on_reconfirm"] and (t["extensions"] or 0) < w["max_extensions"]:
                out.append({**base, "action": "extend", "reason": "scan confirms the position again: holding longer"})
            else:
                out.append({**base, "action": "hold", "reason": "scan confirms the position again"})
        elif side and w["exit_on_flip"]:
            out.append({**base, "action": "close", "reason": f"the opposite side ({side}) now scores over the bar"})
        else:
            out.append({**base, "action": "hold", "reason": "holding until stop, target or deadline"})
    return out


def pick_weekly(results: list[dict], held: list[dict], w: dict, *, equity_feed_ok: bool, exclude: set[str] = frozenset()) -> list[dict]:
    """Every contract scoring at or above the bar is opened, highest score first. Only the account's risk
    and margin caps (guardrails.size_entry) can stop one. Lower-scoring trade signals get a reason."""
    held_syms = {t["symbol"] for t in held}
    out = []
    for r in sorted(results, key=lambda r: -(r.get("score") or 0)):
        side = signal(r, w["min_score"])
        if not side and r.get("tier") not in ("strong_trade", "tactical_trade"):
            continue
        inst, s = r.get("inst") or {}, side or r.get("recommended_side")
        plan = (r.get("plans") or {}).get(s)
        d = {"symbol": r["symbol"], "side": s, "row": r, "plan": plan, "action": "skip"}
        if r["symbol"] in held_syms:
            d["reason"] = "already holding this contract"
        elif not side:
            d["reason"] = f"score {r.get('score') or 0:.1f} is under the bar of {w['min_score']:g}"
        elif side not in w["sides"]:
            d["reason"] = f"{side}s are switched off"
        elif inst.get("asset_class") == "stock" and inst.get("equity_ticker") not in FUNDS and not equity_feed_ok:
            d["reason"] = "earnings calendar unavailable: single stocks are not opened blind"
        elif r["symbol"] in exclude:
            d["reason"] = "entry was refused"
        else:
            d["action"], d["reason"] = "open", f"score {r['score']:.1f} is over the bar of {w['min_score']:g}"
        out.append(d)
    return out


def pick_sunday(rows: list[dict], held: list[dict], s: dict, exclude: set[str] = frozenset()) -> list[dict]:
    """Largest weekend moves first, in contracts the weekly book does not already hold."""
    held_syms = {t["symbol"] for t in held}
    free = s["max_positions"] - sum(1 for t in held if t["source"] == "sunday")
    out = []
    for r in sorted((x for x in rows if x.get("plan")), key=lambda x: -abs(x["move"])):
        d = {"symbol": r["symbol"], "side": r["signal"], "row": r, "plan": r["plan"], "action": "skip"}
        if r["symbol"] in held_syms:
            d["reason"] = "already held as a weekly position, which has priority"
        elif r["symbol"] in exclude:
            d["reason"] = "entry was refused"
        elif free <= 0:
            d["reason"] = f"all {s['max_positions']} Sunday slots are in use"
        else:
            d["action"], d["reason"] = "open", f"moved {r['move'] * 100:+.1f}% since Friday's close"
            free -= 1
        out.append(d)
    return out
