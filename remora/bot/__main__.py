"""python -m remora.bot <command>. `run` is the 24/7 process; the rest are operator and review tools."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path

from . import ledger


def cmd_run(_a) -> int:
    if os.environ.get("REMORA_BOT_MODE") != "live":
        # Two bots on one account would fight over it, so only the armed server may run it.
        print("Not starting: this trades the real Kraken account and already runs on the server.\n"
              "Set REMORA_BOT_MODE=live only on the one machine that should trade.", file=sys.stderr)
        return 2
    import fcntl

    from ..config import kraken_credentials
    from ..net import Fetcher
    from .broker import LiveBroker
    from .engine import Engine

    ledger.BOT_DIR.mkdir(parents=True, exist_ok=True)
    lock = open(ledger.BOT_DIR / "bot.lock", "w")  # noqa: SIM115 - held for the life of the process
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("another bot process is already running on this ledger", file=sys.stderr)
        return 1
    ledger.init()

    async def go():
        f = Fetcher(timeout=15)
        try:
            c = kraken_credentials()
            b = LiveBroker(f, c["futures_key"] or "", c["futures_secret"] or "")
            await Engine(b).run()
        finally:
            await f.close()

    asyncio.run(go())
    return 0


def cmd_scan_worker(a) -> int:
    from .engine import scan_worker
    asyncio.run(scan_worker(a.kind, a.equity, a.held, Path(a.out)))
    return 0


def cmd_resolve(_a) -> int:
    from .engine import resolve_shadows
    ledger.init()
    print(asyncio.run(resolve_shadows()), "resolved")
    return 0


def cmd_report(_a) -> int:
    from . import report
    ledger.init()
    print(report.text())
    return 0


def cmd_control(a) -> int:
    ledger.init()
    apply_control(a.action)
    return 0


def apply_control(action: str) -> None:
    if action == "pause":
        ledger.set_meta("control", {"paused": True, "reason": "paused by you", "since": time.time()})
        ledger.event("control", "Paused: no new trades. Open positions are still managed.", "warn")
    elif action == "resume":
        ledger.set_meta("control", {"paused": False})
        ledger.set_meta("halt", None)
        ledger.set_meta("peak_adj_eur", None)  # after a drawdown halt, measure from here
        ledger.set_meta("close_all", None)
        ledger.event("control", "Resumed")
    elif action == "close_all":
        ledger.set_meta("control", {"paused": True, "reason": "paused after closing everything", "since": time.time()})
        ledger.set_meta("close_all", time.time())
        ledger.event("control", "Close all requested: closing every position and pausing", "warn")
    else:
        raise ValueError(f"unknown action {action}")


def cmd_health(a) -> int:
    """Exit 0 once the engine has completed a cycle on revision `rev` after `since`."""
    ledger.init()
    end = time.time() + a.wait
    while True:
        live = ledger.get_meta("live") or {}
        if live.get("rev") == a.rev and (live.get("ts") or 0) > a.since:
            return 0
        if time.time() > end:
            print(f"no healthy cycle on {a.rev}: last was {live.get('rev')} at {live.get('ts')}", file=sys.stderr)
            return 1
        time.sleep(3)


def cmd_export(a) -> int:
    from . import review
    ledger.init()
    review.export(Path(a.out))
    return 0


def cmd_review_begin(a) -> int:
    from . import review
    ledger.init()
    print(review.begin(a.rev))
    return 0


def cmd_review_finish(a) -> int:
    from . import review
    gate = json.loads(Path(a.gate).read_text()) if a.gate and Path(a.gate).exists() else None
    review.finish(a.id, a.status, a.rev, Path(a.doc) if a.doc else None, gate, a.note)
    return 0


def cmd_gate(a) -> int:
    from . import gate
    res = gate.check(Path(a.repo).resolve(), a.python, smoke=not a.no_smoke)
    print(json.dumps(res, indent=1))
    return 0 if res["ok"] else 1


def main() -> int:
    ap = argparse.ArgumentParser(prog="python -m remora.bot")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run", help="trade the real account 24/7")
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("scan-worker")
    p.add_argument("kind", choices=("weekly", "sunday"))
    p.add_argument("--equity", type=float, required=True)
    p.add_argument("--held", type=int, default=0)
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_scan_worker)
    sub.add_parser("resolve-shadows").set_defaults(fn=cmd_resolve)
    sub.add_parser("report", help="performance so far").set_defaults(fn=cmd_report)
    p = sub.add_parser("control", help="pause, resume or close every position")
    p.add_argument("action", choices=("pause", "resume", "close_all"))
    p.set_defaults(fn=cmd_control)
    p = sub.add_parser("health")
    p.add_argument("--rev", required=True)
    p.add_argument("--since", type=float, default=0)
    p.add_argument("--wait", type=float, default=180)
    p.set_defaults(fn=cmd_health)
    p = sub.add_parser("export", help="write the weekly review's input files")
    p.add_argument("--out", required=True)
    p.set_defaults(fn=cmd_export)
    p = sub.add_parser("review-begin")
    p.add_argument("--rev", required=True)
    p.set_defaults(fn=cmd_review_begin)
    p = sub.add_parser("review-finish")
    p.add_argument("--id", type=int, required=True)
    p.add_argument("--status", required=True)
    p.add_argument("--rev")
    p.add_argument("--doc")
    p.add_argument("--gate")
    p.add_argument("--note", default="")
    p.set_defaults(fn=cmd_review_finish)
    p = sub.add_parser("gate", help="may the reviewed working tree go live?")
    p.add_argument("--repo", required=True)
    p.add_argument("--python", default=sys.executable)
    p.add_argument("--no-smoke", action="store_true")
    p.set_defaults(fn=cmd_gate)
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
