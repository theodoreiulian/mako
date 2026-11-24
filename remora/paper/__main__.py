"""Paper account CLI.

  uv run python -m remora.paper init [--capital 200]
  uv run python -m remora.paper tick [--force-scan | --no-scan]   # what the scheduler runs
  uv run python -m remora.paper report [--json]
  uv run python -m remora.paper show <position id>
  uv run python -m remora.paper losers [--n 10]
  uv run python -m remora.paper config [key=value ...]            # e.g. scan_hour_utc=16 time_stop=false
  uv run python -m remora.paper install-schedule [--every 30]     # macOS launchd, every N minutes
  uv run python -m remora.paper uninstall-schedule
"""

from __future__ import annotations

import argparse
import fcntl
import json
import logging
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv

from ..config import ROOT
from . import engine, ledger, report

LABEL = "com.remora.paper"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def _setup_logging(verbose: bool) -> None:
    ledger.PAPER_DIR.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [logging.FileHandler(ledger.PAPER_DIR / "paper.log")]
    if verbose:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", handlers=handlers)
    logging.getLogger("httpx").setLevel(logging.WARNING)


def _parse_val(v: str):
    for cast in (json.loads,):
        try:
            return cast(v)
        except (ValueError, TypeError):
            pass
    return v


def cmd_tick(a) -> int:
    lock = open(ledger.PAPER_DIR / "tick.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        logging.info("another tick is running; skipping")
        return 0
    out = engine.run_tick(force_scan=a.force_scan, no_scan=a.no_scan)
    v = out["valuation"]
    msg = (f"equity {v['equity_eur']:.2f} EUR  open {v['open_n']}  closed now {len(out.get('closed') or [])}  "
           f"shadows resolved {out.get('shadows_resolved', 0)}")
    if out.get("scan"):
        sc = out["scan"]
        msg += f"  scan #{sc['id']}: book {sc['book']}, opened {len(sc['opened'])}, skipped {len(sc['skipped'])}"
    if out.get("scan_error"):
        msg += f"  SCAN FAILED: {out['scan_error'][:200]}"
    logging.info(msg)
    print(msg)
    return 0


def cmd_config(a) -> int:
    engine.ensure_account()
    cfg = engine.config()
    for kv in a.pairs:
        k, _, v = kv.partition("=")
        if k in engine.DEFAULT_CONFIG and k != "settings":
            cfg[k] = _parse_val(v)
        else:  # anything else is a Settings override for the paper scans
            cfg.setdefault("settings", {})[k] = _parse_val(v)
    if a.pairs:
        ledger.set_meta("config", cfg)
    print(json.dumps(cfg, indent=2))
    return 0


def cmd_install(a) -> int:
    uv = shutil.which("uv") or str(Path.home() / ".local" / "bin" / "uv")
    plist = {
        "Label": LABEL,
        "ProgramArguments": [uv, "run", "--project", str(ROOT), "python", "-m", "remora.paper", "tick"],
        "WorkingDirectory": str(ROOT),
        "StartInterval": int(a.every) * 60,
        "RunAtLoad": True,
        "StandardOutPath": str(ledger.PAPER_DIR / "launchd.out.log"),
        "StandardErrorPath": str(ledger.PAPER_DIR / "launchd.err.log"),
        "EnvironmentVariables": {"PATH": "/usr/local/bin:/usr/bin:/bin:/opt/homebrew/bin:" + str(Path(uv).parent),
                                 "REMORA_PAPER_DIR": str(ledger.PAPER_DIR)},
    }
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["launchctl", "unload", str(PLIST)], capture_output=True)
    PLIST.write_bytes(plistlib.dumps(plist))
    r = subprocess.run(["launchctl", "load", str(PLIST)], capture_output=True, text=True)
    print(f"installed {PLIST} -> runs `tick` every {a.every} min from {ROOT}" + (f"\n{r.stderr}" if r.returncode else ""))
    return r.returncode


def cmd_uninstall(_a) -> int:
    subprocess.run(["launchctl", "unload", str(PLIST)], capture_output=True)
    PLIST.unlink(missing_ok=True)
    print(f"removed {PLIST}")
    return 0


def main(argv: list[str] | None = None) -> int:
    load_dotenv(ledger.PAPER_DIR / ".env")  # optional: GEMINI_API_KEY for the scans' AI stage
    p = argparse.ArgumentParser(prog="python -m remora.paper")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("init")
    s.add_argument("--capital", type=float, default=None)
    s = sub.add_parser("tick")
    s.add_argument("--force-scan", action="store_true")
    s.add_argument("--no-scan", action="store_true")
    s = sub.add_parser("report")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("show")
    s.add_argument("id", type=int)
    s = sub.add_parser("losers")
    s.add_argument("--n", type=int, default=10)
    s = sub.add_parser("config")
    s.add_argument("pairs", nargs="*")
    s = sub.add_parser("install-schedule")
    s.add_argument("--every", type=int, default=30)
    sub.add_parser("uninstall-schedule")
    a = p.parse_args(argv)
    _setup_logging(a.verbose)

    if a.cmd == "init":
        cfg = engine.ensure_account(a.capital)
        print(f"paper account at {ledger.DB_PATH}: {json.dumps(cfg)}")
        return 0
    if a.cmd == "tick":
        return cmd_tick(a)
    if a.cmd == "report":
        engine.ensure_account()
        print(json.dumps(report.build(), indent=1, default=str) if a.json else report.text())
        return 0
    if a.cmd == "show":
        print(json.dumps(report.trade_detail(a.id), indent=1, default=str))
        return 0
    if a.cmd == "losers":
        print(json.dumps(report.losers(a.n), indent=1, default=str))
        return 0
    if a.cmd == "config":
        return cmd_config(a)
    if a.cmd == "install-schedule":
        return cmd_install(a)
    if a.cmd == "uninstall-schedule":
        return cmd_uninstall(a)
    return 1


if __name__ == "__main__":
    sys.exit(main())
