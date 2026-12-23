"""The bot's trading decisions, as pure functions: what to open, extend or close, and why.

Priority rule: weekly trades come first. A weekly position is only ever closed by its own stop,
target, deadline or a reversed signal, never to make room for a Sunday trade; Sunday trades get
whatever margin, risk and contracts the weekly book leaves free.
"""

from __future__ import annotations

from datetime import datetime, timezone

import numpy as np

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

def _returns(row: dict | None) -> np.ndarray | None:
    bars = (row or {}).get("chart_4h") or []
    c = np.array([b[4] for b in bars[-43:]], dtype=float)
    return np.diff(np.log(c)) if len(c) >= 25 and (c > 0).all() else None


def _corr(a: np.ndarray | None, b: np.ndarray | None) -> float:
    if a is None or b is None:
        return 0.0
    n = min(len(a), len(b))
    if n < 24:
        return 0.0
    r = float(np.corrcoef(a[-n:], b[-n:])[0, 1])
    return r if np.isfinite(r) else 0.0


def review_held(trades: list[dict], results: list[dict], w: dict) -> list[dict]:
    """What the new scan says about positions already open: extend, close on a reversed signal, or hold."""
    by = {r["symbol"]: r for r in results}
    out = []
    for t in trades:
        if t["source"] == "sunday" or t["status"] != "open":
            continue
        r = by.get(t["symbol"])
        tradeable = bool(r) and r.get("tier") in w["tiers"]
        side = (r or {}).get("recommended_side")
        base = {"trade": t, "symbol": t["symbol"], "side": t["side"], "row": r}
        if tradeable and side == t["side"]:
            if w["extend_on_reconfirm"] and (t["extensions"] or 0) < w["max_extensions"]:
                out.append({**base, "action": "extend", "reason": "scan confirms the position again: holding longer"})
            else:
                out.append({**base, "action": "hold", "reason": "scan confirms the position again"})
        elif tradeable and side in ("long", "short") and w["exit_on_flip"]:
            out.append({**base, "action": "close", "reason": f"scan now recommends the opposite side ({side})"})
        else:
            out.append({**base, "action": "hold", "reason": "holding until stop, target or deadline"})
    return out


def pick_weekly(results: list[dict], held: list[dict], w: dict, *, equity_feed_ok: bool, exclude: set[str] = frozenset(),
                fill: bool = False, cooling: set[str] = frozenset(), hard_max: int = 12) -> list[dict]:
    """Decisions for new weekly trades, best first.

    Normally only w["tiers"] are traded. fill=True means the account is under its margin floor: the
    search then widens step by step until the slots are used - tactical signals, then watch-list ideas
    with positive expected profit and no safety blocker, then the same without the sector and
    correlation limits. A contract the scanner blocked for safety is never opened."""
    by = {r["symbol"]: r for r in results}
    held_syms = {t["symbol"] for t in held}
    book = [{"symbol": t["symbol"], "side": t["side"], "group": t["grp"], "rets": _returns(by.get(t["symbol"]))} for t in held]
    used = sum(1 for t in held if t["source"] != "sunday")
    free = w["max_positions"] - used
    if fill and free <= 0:  # slots full but margin still short: one more, up to the hard limit
        free = min(1, hard_max - used)
    out: dict[str, dict] = {}

    def refusal(r: dict, side: str, plan: dict | None, spread_out: bool) -> str | None:
        inst = r.get("inst") or {}
        same = [b for b in book if b["side"] == side]
        if side not in ("long", "short") or not plan:
            return "no side recommended"
        if r["symbol"] in held_syms:
            return "already holding this contract"
        if side not in w["sides"]:
            return f"{side}s are switched off"
        if (r.get("score") or 0) < w["min_score"]:
            return f"score {r.get('score')} is under {w['min_score']:g}"
        if (plan.get("expected_r") or 0) <= 0:
            return "no expected profit after costs"
        if inst.get("asset_class") == "stock" and inst.get("equity_ticker") not in FUNDS and not equity_feed_ok:
            return "earnings calendar unavailable: single stocks are not opened blind"
        if r["symbol"] in cooling:
            return "stopped out recently: waiting before trying it again"
        if r["symbol"] in exclude:
            return "entry was refused"
        if free <= 0:
            return "margin is already deployed" if not fill else f"all {w['max_positions']} weekly slots are in use"
        if spread_out:
            if sum(1 for b in same if b["group"] == r.get("group")) >= w["max_group_side"]:
                return f"already {w['max_group_side']} {side}s in {r.get('group')}"
            rets = _returns(r)
            clash = next((b for b in same if _corr(rets, b["rets"]) > w["max_correlation"]), None)
            if clash:
                return f"moves together with {clash['symbol']} (same side)"
        return None

    steps = [(tuple(w["tiers"]), True)]
    if fill:
        steps += [(("tactical_trade",), True), (("watch",), True), (("strong_trade", "tactical_trade", "watch"), False)]
    for tiers, spread_out in steps:
        for r in results:
            tier, sym = r.get("tier"), r["symbol"]
            if tier not in tiers or (tier == "watch" and r.get("risk_blockers", True)) or out.get(sym, {}).get("action") == "open":
                continue
            side = r.get("recommended_side")
            if tier == "watch":
                side = r.get("best_side")
            plan = (r.get("plans") or {}).get(side) or r.get("recommended_plan")
            why = refusal(r, side, plan, spread_out)
            d = {"symbol": sym, "side": side, "row": r, "plan": plan, "action": "skip" if why else "open",
                 "reason": why or r.get("tier_reason") or "scan recommendation"}
            if not why:
                if tier not in w["tiers"]:
                    d["reason"] = f"best {tier.replace('_trade', '')} idea available, to keep the margin floor"
                free -= 1
                book.append({"symbol": sym, "side": side, "group": r.get("group"), "rets": _returns(r)})
            out[sym] = d
    for r in results:  # tradeable signals nobody asked for still get an explanation
        if r.get("tier") in ("strong_trade", "tactical_trade") and r["symbol"] not in out:
            out[r["symbol"]] = {"symbol": r["symbol"], "side": r.get("recommended_side"), "row": r, "plan": r.get("recommended_plan"), "action": "skip",
                                "reason": "already holding this contract" if r["symbol"] in held_syms else
                                          f"{r['tier'].replace('_', ' ')} signals are only used to keep the margin floor"}
    return list(out.values())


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
