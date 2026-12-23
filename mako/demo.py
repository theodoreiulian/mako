"""Demo dashboard: `mako --demo`. Fills a throwaway ledger with an invented account so the interface
can be explored without Kraken keys. Nothing here trades, simulates the strategy or says anything
about how it performs: every trade below is written by hand."""

from __future__ import annotations

import json
import math
import random
import tempfile
import threading
import time
from pathlib import Path

from .analysis import weekend as W
from .bot import guardrails, ledger

START_EUR, EURUSD, REV, DAY, HOUR = 1000.0, 1.15, "demo", 86400, 3600

# contract, class, side, setup, entry price, stop distance, result in R, exit, hours held
WEEKLY = [
    ("SOL", "crypto", "long", "capitulation_bounce", 171.4, .062, 1.62, "target", 41), ("LINK", "crypto", "short", "relief_fade", 18.92, .071, -1.04, "stop", 13),
    ("GOLD", "commodity", "long", "strength_long", 4182.0, .021, .48, "time", 98), ("AVAX", "crypto", "long", "capitulation_bounce", 27.31, .078, -1.03, "stop", 22),
    ("QQQ", "index", "short", "relief_fade", 618.4, .024, .91, "time", 97), ("DOGE", "crypto", "short", "relief_fade", .2184, .083, 1.71, "target", 35),
    ("ETH", "crypto", "long", "capitulation_bounce", 3288.0, .055, -.37, "signal_flip", 48), ("AAVE", "crypto", "long", "strength_long", 262.5, .074, .66, "time", 101),
    ("XRP", "crypto", "short", "relief_fade", 2.314, .069, -1.05, "stop", 9), ("BTC", "crypto", "long", "capitulation_bounce", 91240.0, .041, 1.58, "target", 62),
    ("NEAR", "crypto", "short", "relief_fade", 4.082, .088, -.22, "time", 99), ("SILVER", "commodity", "short", "relief_fade", 52.6, .038, -1.02, "stop", 17),
    ("SUI", "crypto", "long", "capitulation_bounce", 2.947, .091, 1.83, "target", 29), ("SPY", "index", "long", "strength_long", 681.2, .019, .27, "time", 96),
    ("ADA", "crypto", "short", "relief_fade", .7421, .077, .54, "signal_flip", 50), ("LTC", "crypto", "long", "capitulation_bounce", 98.6, .064, -1.03, "stop", 31),
    ("INJ", "crypto", "long", "strength_long", 13.84, .086, 1.12, "time", 97), ("SOL", "crypto", "short", "relief_fade", 189.7, .058, -.61, "signal_flip", 24),
]
SUNDAY = [("NVDA", "short", 184.2, .031, .74), ("COIN", "long", 312.6, .044, -.46), ("SPY", "short", 684.9, .018, .38), ("TSLA", "short", 412.7, .039, 1.21),
          ("QQQ", "long", 611.3, .022, -.28), ("MSTR", "long", 288.4, .052, .83), ("AAPL", "short", 268.1, .024, .19), ("HOOD", "short", 121.9, .047, -.71)]
# contract, class, side, setup, entry, stop distance, result so far in R, scans ago, score, leverage
OPEN = [("BTC", "crypto", "long", "capitulation_bounce", 94180.0, .038, .94, 2, 78.2, 5), ("ZEC", "crypto", "short", "relief_fade", 412.6, .081, .52, 1, 74.9, 2),
        ("GOLD", "commodity", "long", "strength_long", 4236.0, .022, -.31, 1, 71.6, 6), ("LINK", "crypto", "long", "capitulation_bounce", 17.46, .067, .27, 0, 76.4, 3),
        ("AVAX", "crypto", "short", "relief_fade", 29.83, .072, -.18, 0, 72.8, 3)]
SKIPPED = [("QQQ", "short", 68.7), ("DOGE", "short", 66.1), ("ETH", "long", 64.8), ("SILVER", "long", 62.3)]
WATCHED = [("SOL", "long", 59.4), ("XRP", "short", 57.9), ("ADA", "short", 56.2), ("SPY", "short", 55.0), ("SUI", "long", 53.8), ("NEAR", "long", 52.1)]
PILLARS = ("dislocation", "positioning", "technical", "fundamentals", "empirical", "catalysts", "execution")

REVIEWS = [
    ("no_change", "No change: four weeks of trades cannot separate the two setups yet.", [], [], """## What happened

- **7 trades closed**, 4 of them in profit. Best: SUI long, which reached its target. Worst: LTC long, stopped out.
- Every new position had its stop resting at Kraken within seconds. No scan was missed.

## What the evidence says

| Setup | Signals | Scans | Avg R | Std. error |
|---|---|---|---|---|
| Capitulation bounce | 96 | 19 | +0.14 | 0.12 |
| Relief fade | 121 | 20 | +0.05 | 0.10 |

The gap between the setups is smaller than its own error, so it is not a reason to favour one.

## Watching

- Relief fades in crypto over the next eight scans.
- Slippage on contracts with a spread over 0.3%."""),
    ("rejected", "Tried to retry refused entries, which needs the broker module.", ["mako/bot/broker.py", "docs/reviews/demo.md"], ["mako/bot/broker.py may not be changed by a review"],
     "## What changed\n\nNothing. The gate refused the edit and the bot kept trading on its current rules."),
    ("deployed", "Raised the entry bar from 68 to 70: signals just under 70 added risk and no return.", ["mako/bot/strategy.json", "docs/reviews/demo.md"], [],
     "## What changed\n\n- `weekly.min_score`: **68 to 70**. Signals between 68 and 70 averaged about 0R over 14 scans.\n\n## Watching\n\n- Whether the bot still finds enough trades each week."),
]


def _trade(rng: random.Random, name: str, cls: str, side: str, setup: str, entry: float, stop: float, r: float, opened: float, source: str, lev: float, score: float | None) -> dict:
    """Columns shared by open and closed trades. The size puts 14 to 21 EUR at risk, within the margin limits."""
    sg, risk = 1 if side == "long" else -1, rng.uniform(14, 21)
    notional = min(risk / stop, 135 * lev)
    return dict(mode="demo", source=source, symbol=f"PF_{name}USD", display=name, side=side, asset_class=cls, tier="strong_trade" if source == "weekly" else "sunday",
                strategy=setup, regime="Normal", score=score, p_win=.46, expected_r=round(rng.uniform(.12, .34), 2), requested_at=opened, opened_at=opened,
                qty=notional * EURUSD / entry, leverage=lev, entry_px=entry, plan_entry_px=entry * (1 - sg * .0006), stop_px=entry * (1 - sg * stop),
                target_px=entry * (1 + sg * stop * 1.9) if source == "weekly" else None, risk_usd=notional * stop * EURUSD,
                mae_pct=round(100 * stop * (min(1, -r) if r < 0 else rng.uniform(.1, .6)), 2), mfe_pct=round(100 * stop * max(r, rng.uniform(.1, .5)), 2),
                eurusd=EURUSD, code_rev=REV,
                rec=json.dumps({"pillars": {p: {"score": rng.randint(48, 92)} for p in PILLARS}, "flags": [],
                                "narrative": {"headline": f"{name}: {setup.replace('_', ' ')}", "thesis": "Invented example. A real trade shows the scanner's reasoning here."}}))


def fill(now: float) -> None:
    """Write the invented account into the current (temporary) ledger, dated relative to `now`."""
    rng = random.Random(7)
    ledger.init()
    began = now - 42 * DAY
    slots = [t for d in range(43, -1, -1) if (t := (now // DAY - d) * DAY + 16 * HOUR) < now - 600 and time.gmtime(t).tm_wday < 5]
    last_scan, closed = slots[-1], []

    def close(t: dict, r: float, reason: str, at: float) -> None:
        net, fee = r * t["risk_usd"], t["qty"] * t["entry_px"] * .001
        sg = 1 if t["side"] == "long" else -1
        closed.append({**t, "status": "closed", "closed_at": at, "exit_reason": reason, "r": r, "net_usd": net, "net_eur": net / EURUSD, "fees_usd": fee, "funding_usd": -fee * .2,
                       "pnl_usd": net + fee * 1.2, "exit_px": t["entry_px"] * (1 + sg * r * abs(t["stop_px"] / t["entry_px"] - 1))})

    usable = [s for s in slots[:-4] if s > began]
    for i, (name, cls, side, setup, entry, stop, r, why, held) in enumerate(WEEKLY):
        at = usable[i * (len(usable) - 1) // (len(WEEKLY) - 1)] + rng.uniform(150, 420)
        close(_trade(rng, name, cls, side, setup, entry, stop, r, at, "weekly", rng.choice((2, 3, 4)), rng.uniform(70, 84)), r, why, min(at + held * HOUR, last_scan - HOUR))
    weekends = [s for d in range(35, 6, -7) if not (s := W.schedule(now - d * DAY))["holiday"] and s["exit"] < now]
    for i, (name, side, entry, stop, r) in enumerate(SUNDAY[:2 * len(weekends)]):
        s = weekends[i // 2]
        close(_trade(rng, name, "stock", side, "weekend_reversal", entry, stop, r, s["best_from"] + 640 + 20 * (i % 2), "sunday", 5, None), r, "sunday_exit", s["exit"])

    active = []
    for name, cls, side, setup, entry, stop, r, ago, score, lev in OPEN:
        t = _trade(rng, name, cls, side, setup, entry, stop, r, slots[-1 - ago] + rng.uniform(150, 420), "weekly", lev, score)
        sg = 1 if side == "long" else -1
        active.append({**t, "status": "open", "deadline_ts": max(t["opened_at"] + 110 * HOUR, now + 9 * HOUR), "mark_px": entry * (1 + sg * r * stop), "upnl_usd": r * t["risk_usd"]})

    closed.sort(key=lambda t: t["closed_at"])
    for t in closed + active:
        t["id"] = ledger.insert("trades", **t)

    # Equity: every trade drifts from zero to its result, with a little noise on the way.
    def equity_at(ts: float) -> tuple[float, int]:
        eq, n = START_EUR, 0
        for t in closed + active:
            end, total = t.get("closed_at") or now, t["net_eur"] if "net_eur" in t else t["upnl_usd"] / EURUSD
            f = min(1.0, max(0.0, (ts - t["opened_at"]) / max(1.0, end - t["opened_at"])))
            wobble = math.sin(f * math.pi) * (math.sin(ts / 9100 + t["id"]) + .6 * math.sin(ts / 3700 + 2 * t["id"])) * 4
            eq, n = eq + total * f + wobble, n + (0 < f < 1)
        return eq, n
    peak = START_EUR
    times = [began + i * 3000 for i in range(int((now - began) // 3000) + 1)] + [now]
    with ledger.conn() as c:
        for ts in times:
            eq, n = equity_at(ts)
            peak = max(peak, eq)
            c.execute("INSERT OR REPLACE INTO equity(ts, equity_eur, adj_eur, open_n, eurusd) VALUES (?,?,?,?,?)", (ts, eq, eq, n, EURUSD))
    equity = equity_at(now)[0]

    counts = {"strong_trade": 5, "tactical_trade": len(SKIPPED), "watch": len(WATCHED)}
    scans = {}
    for s in slots[-8:]:
        scans[s] = ledger.insert("scans", kind="weekly", started_at=s, finished_at=s + 140, status="done", equity_eur=equity_at(s)[0], code_rev=REV,
                                 summary_gz=ledger.gz({"macro": {"perp_regime": {"label": "Normal / Post-Bounce Stabilization"}}, "counts": counts, "coverage": {"scanned": 208}, "equity_feed_ok": True}),
                                 results_gz=ledger.gz([{"symbol": f"PF_{n}USD", "display": n, "best_side": sd, "score": sc, "tier": "watch", "tier_reason": "Promising, but not enough of the pillars agree yet"} for n, sd, sc in WATCHED]))
    bar = guardrails.load_strategy()["weekly"]["min_score"]
    for s, sid in scans.items():
        for t in sorted(active, key=lambda t: -t["score"]):
            if t["opened_at"] > s + HOUR:  # opened by a later scan
                continue
            action, why = ("open", f"score {t['score']:.1f} is over the bar of {bar:g}") if t["opened_at"] > s else ("hold", "holding until stop, target or deadline")
            ledger.insert("decisions", scan_id=sid, ts=s + 140, symbol=t["symbol"], display=t["display"], side=t["side"], tier=t["tier"], score=t["score"], expected_r=t["expected_r"], action=action, reason=why, trade_id=t["id"])
        for n, sd, sc in SKIPPED:
            ledger.insert("decisions", scan_id=sid, ts=s + 140, symbol=f"PF_{n}USD", display=n, side=sd, tier="tactical_trade", score=sc, expected_r=round(sc / 400, 2), action="skip", reason=f"score {sc:.1f} is under the bar of {bar:g}")

    with ledger.conn() as c:
        for i in range(312):
            tier = "strong_trade" if i % 4 == 0 else "tactical_trade"
            r = round(max(-1.06, min(1.9, rng.gauss(0 if tier == "strong_trade" else -.1, .95))), 2)
            c.execute("INSERT INTO shadows(ts, kind, tier, side, strategy, traded, r, expected_r, exit_reason, status) VALUES (?,?,?,?,?,?,?,?,?,'resolved')",
                      (began + i * 9000, "weekly", tier, rng.choice(("long", "short")), rng.choice(("capitulation_bounce", "relief_fade", "strength_long")), 0, r, .15, "time"))

    feed = [(began, "start", f"Bot started with {START_EUR:.2f} EUR", None)]
    for t in closed + active:
        feed.append((t["opened_at"], "open", f"Opened {t['side']} {t['display']} ({t['source']}): {t['qty']:.4g} at {t['entry_px']:g}, {t['leverage']:g}x, stop {t['stop_px']:.5g}", t["id"]))
        feed.append((t["opened_at"] + 4, "stop_set", f"Stop-loss for {t['display']} set at {t['stop_px']:.5g} on Kraken", t["id"]))
        if t["status"] == "closed":
            feed.append((t["closed_at"], "close", f"Closed {t['side']} {t['display']}: {t['exit_reason'].replace('_', ' ')}, net {t['net_eur']:+.2f} EUR ({t['r']:+.2f}R)", t["id"]))
    feed += [(s, "scan", "Weekly scan started", None) for s in scans]
    for ts, kind, msg, tid in sorted(feed, key=lambda e: e[0]):
        ledger.insert("events", ts=ts, level="info", kind=kind, msg=msg, trade_id=tid)

    sat = now - ((time.gmtime(now).tm_wday - 5) % 7) * DAY
    sat = sat // DAY * DAY + 9 * HOUR
    sat -= 7 * DAY if sat > now else 0
    for i, (status, title, files, gate, body) in reversed(list(enumerate(REVIEWS))):
        ledger.insert("reviews", started_at=sat - 7 * i * DAY, finished_at=sat - 7 * i * DAY + 1500, status=status, title=title, body=body, files=json.dumps(files), gate=json.dumps(gate))

    ledger.set_meta("started_at", began)
    ledger.set_meta("start_equity_eur", START_EUR)
    ledger.set_meta("peak_adj_eur", peak)
    _beat(equity)


def _beat(equity: float) -> None:
    """What the engine would report every cycle, so the dashboard shows a running bot."""
    rows = ledger.active_trades("demo")
    margin = sum(t["qty"] * t["mark_px"] / t["leverage"] for t in rows) / EURUSD
    risk = sum(max(0.0, (t["mark_px"] - t["stop_px"]) * (1 if t["side"] == "long" else -1) * t["qty"]) for t in rows) / EURUSD
    ledger.set_meta("live", {"ts": time.time(), "mode": "demo", "rev": REV, "equity_eur": equity, "adj_eur": equity, "margin_eur": margin, "available_eur": equity - margin,
                             "open_risk_eur": risk, "eurusd": EURUSD, "stops": {t["symbol"]: True for t in rows}})


def _tick() -> None:
    equity = ledger.get_meta("live")["equity_eur"]
    while True:
        if ledger.get_meta("close_all"):  # let the Close all button do something believable
            for t in ledger.active_trades("demo"):
                ledger.update("trades", t["id"], status="closed", closed_at=time.time(), exit_px=t["mark_px"], exit_reason="close_all",
                              net_eur=t["upnl_usd"] / EURUSD, r=t["upnl_usd"] / t["risk_usd"], fees_usd=0, funding_usd=0)
            ledger.set_meta("close_all", None)
        _beat(equity)
        time.sleep(5)


def start() -> None:
    """Point the ledger at a temporary folder, fill it and keep it looking alive. Never touches a real ledger."""
    folder = Path(tempfile.mkdtemp(prefix="mako-demo-"))
    ledger.BOT_DIR, ledger.DB_PATH = folder, folder / "bot.sqlite3"
    fill(time.time())
    threading.Thread(target=_tick, daemon=True).start()
