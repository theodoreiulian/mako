"""Hard limits of the bot. The weekly review may tune strategy.json but it can never edit this
file (the deploy gate rejects any change to it), and every value the engine reads goes through
load_strategy(), which clamps it to the bounds below."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np

from ..config import RISK_PROFILES, Settings

STRATEGY_PATH = Path(__file__).with_name("strategy.json")

# (low, high) for every numeric knob.
BOUNDS: dict[str, dict[str, tuple[float, float]]] = {
    "weekly": {
        "max_positions": (4, 12), "min_score": (0, 100), "hold_scale": (0.1, 4.0), "max_extensions": (0, 10),
        "max_group_side": (1, 8), "max_correlation": (0.2, 1.0),
    },
    "sunday": {"entry_offset_min": (0, 95), "max_positions": (0, 12)},
    # The owner's rule (2026-12-23): at least 80% of equity is always deployed as margin. The lower bounds
    # here, on weekly slots and on risk keep the weekly review from undoing it, directly or by starving it.
    "deploy": {"min_margin_pct": (0.8, 0.9), "target_margin_pct": (0.83, 0.95), "max_trade_margin_pct": (0.2, 0.8),
               "rescan_min": (10, 720), "stopped_cooldown_h": (0, 168)},
    "execution": {"max_spread_pct": (0.05, 2.0), "max_slippage_pct": (0.05, 2.0), "max_entry_drift_r": (0.05, 1.0)},
    "risk": {
        # 10x is Kraken's own cap for EU retail accounts.
        "margin_min_eur": (1, 500), "margin_max_eur": (1, 100_000), "leverage_min": (1, 10), "leverage_max": (1, 10),
        "max_margin_pct": (0.88, 0.95), "max_open_risk_pct": (0.15, 0.50), "max_trade_risk_pct": (0.01, 0.10),
        "daily_loss_halt_pct": (0.02, 0.25), "drawdown_halt_pct": (0.05, 0.50),
    },
}
INT_KEYS = {"rescan_min", "max_positions", "max_extensions", "max_group_side", "entry_offset_min"}
TIERS = ("strong_trade", "tactical_trade")


def _clamp(section: str, key: str, value: Any, default: Any) -> Any:
    lo, hi = BOUNDS[section][key]
    try:
        v = float(value)
    except (TypeError, ValueError):
        v = float(default)
    if v != v:  # NaN
        v = float(default)
    v = max(lo, min(hi, v))
    return int(v) if key in INT_KEYS else v


def clamp(raw: dict) -> dict:
    """A complete, in-bounds strategy from possibly partial or out-of-range input."""
    base = json.loads(DEFAULTS)
    out: dict[str, dict] = {}
    for section, defaults in base.items():
        got = raw.get(section) if isinstance(raw.get(section), dict) else {}
        sec: dict[str, Any] = {}
        for k, d in defaults.items():
            v = got.get(k, d)
            if k in BOUNDS.get(section, {}):
                v = _clamp(section, k, v, d)
            elif isinstance(d, bool):
                v = v if isinstance(v, bool) else d
            sec[k] = v
        out[section] = sec
    w, r = out["weekly"], out["risk"]
    w["scan_hours_utc"] = sorted({int(h) for h in w["scan_hours_utc"] if 0 <= int(h) <= 23})[:12] or [16]
    w["entry_weekdays"] = sorted({int(d) for d in w["entry_weekdays"] if 0 <= int(d) <= 6})
    w["tiers"] = [t for t in w["tiers"] if t in TIERS]
    w["sides"] = [s for s in w["sides"] if s in ("long", "short")]
    if r["risk_profile"] not in RISK_PROFILES:
        r["risk_profile"] = "growth"
    r["margin_max_eur"] = max(r["margin_min_eur"], r["margin_max_eur"])
    r["leverage_max"] = max(r["leverage_min"], r["leverage_max"])
    out["deploy"]["target_margin_pct"] = min(r["max_margin_pct"], max(out["deploy"]["target_margin_pct"], out["deploy"]["min_margin_pct"]))
    return out


DEFAULTS = json.dumps({
    "weekly": {"enabled": True, "scan_hours_utc": [16], "entry_weekdays": [0, 1, 2, 3, 4], "tiers": ["strong_trade"],
               "sides": ["long", "short"], "max_positions": 5, "min_score": 0, "hold_scale": 1.0,
               "extend_on_reconfirm": True, "max_extensions": 2, "exit_on_flip": True, "max_group_side": 2,
               "max_correlation": 0.65},
    "sunday": {"enabled": True, "entry_offset_min": 10, "max_positions": 4},
    "deploy": {"min_margin_pct": 0.8, "target_margin_pct": 0.85, "max_trade_margin_pct": 0.35, "rescan_min": 60, "stopped_cooldown_h": 24},
    "execution": {"max_spread_pct": 0.5, "max_slippage_pct": 0.4, "max_entry_drift_r": 0.25},
    "risk": {"risk_profile": "growth", "margin_min_eur": 20, "margin_max_eur": 140, "leverage_min": 2,
             "leverage_max": 10, "max_margin_pct": 0.9, "max_open_risk_pct": 0.2, "max_trade_risk_pct": 0.05,
             "daily_loss_halt_pct": 0.08, "drawdown_halt_pct": 0.25},
})


def load_strategy(path: Path | None = None) -> dict:
    return clamp(json.loads((path or STRATEGY_PATH).read_text()))


def violations(raw: dict) -> list[str]:
    """Differences between a proposed strategy.json and its clamped form (used by the deploy gate)."""
    out = []
    ok = clamp(raw)
    for section, sec in raw.items():
        if section not in ok:
            out.append(f"unknown section {section}")
            continue
        for k, v in sec.items():
            if k not in ok[section]:
                out.append(f"unknown key {section}.{k}")
            elif ok[section][k] != v:
                out.append(f"{section}.{k}={v!r} is outside the hard limits (would become {ok[section][k]!r})")
    return out


def scan_settings(strategy: dict, equity_eur: float, max_positions: int | None = None) -> Settings:
    """Settings for the scanners, sized on the live equity of the account."""
    r = strategy["risk"]
    s = Settings()
    s.capital_eur = round(equity_eur, 2)
    s.risk_profile = r["risk_profile"]
    s.margin_min_eur, s.margin_max_eur = float(r["margin_min_eur"]), float(r["margin_max_eur"])
    s.leverage_min, s.leverage_max = float(r["leverage_min"]), float(r["leverage_max"])
    s.max_portfolio_margin_pct = float(r["max_margin_pct"])
    s.max_positions = max(1, min(12, max_positions or strategy["weekly"]["max_positions"] or 1))
    return s


# ------------------------------------------------------------------ sizing against the live account

def size_entry(*, side: str, plan: dict, best_px: float, equity_usd: float, margin_used_usd: float, open_risk_usd: float,
               risk: dict, execution: dict, spread_frac: float, min_qty: float, fill_margin_usd: float | None = None,
               risk_slots: int = 1) -> tuple[float, float, str]:
    """(quantity, leverage, "") for an entry at the live price, or (0, 0, reason).

    Normally the plan is scaled down to fit the per-trade risk, combined risk and margin caps, never up.
    With fill_margin_usd (the account is under its margin floor) the position is sized to use that much
    margin instead. The risk caps still win: a wide stop gets lower leverage, down to 1x, so the margin is
    deployed without risking more. risk_slots shares what is left of the combined risk between the
    entries still to come."""
    stop, sgn = float(plan["stop"]), (1 if side == "long" else -1)
    entry, lev = float(plan["entry"]), float(plan["leverage"])
    planned_stop = abs(entry - stop)
    if planned_stop <= 0 or best_px <= 0 or equity_usd <= 0 or lev <= 0:
        return 0.0, 0.0, "invalid plan"
    if spread_frac * 100 > execution["max_spread_pct"]:
        return 0.0, 0.0, f"spread {spread_frac * 100:.2f}% is too wide"
    drift = sgn * (best_px - entry) / planned_stop
    if abs(drift) > execution["max_entry_drift_r"]:
        return 0.0, 0.0, f"price moved {drift:+.2f}R since the scan"
    stop_dist = sgn * (best_px - stop)
    target = plan.get("target")
    if stop_dist <= 0 or (target and sgn * (float(target) - best_px) <= 0):
        return 0.0, 0.0, "price is already through the stop or target"
    # Loss per unit if stopped out: distance, both taker fees, the spread and some stop slippage.
    unit_risk = stop_dist + best_px * (2 * 0.0005 + spread_frac + 0.0005)
    qty = float(plan["qty"])
    if fill_margin_usd:
        lev = min(lev, risk["leverage_min"])
        qty = fill_margin_usd * lev / best_px
        room = min(risk["max_trade_risk_pct"] * equity_usd, (risk["max_open_risk_pct"] * equity_usd - open_risk_usd) / max(1, risk_slots))
        qty = min(qty, max(0.0, room) / unit_risk)
        lev = min(lev, max(1.0, round(qty * best_px / fill_margin_usd, 2)))
    caps = {
        "per-trade risk cap": risk["max_trade_risk_pct"] * equity_usd / unit_risk,
        "combined risk cap": (risk["max_open_risk_pct"] * equity_usd - open_risk_usd) / unit_risk,
        "margin cap": (risk["max_margin_pct"] * equity_usd - margin_used_usd) * lev / best_px,
    }
    name, cap = min(caps.items(), key=lambda kv: kv[1])
    if cap < 0.5 * qty:  # a position under half its planned size is mostly fees: leave it
        return 0.0, 0.0, f"{name} reached"
    qty = min(qty, cap)
    if min_qty > 0:
        qty = round(np.floor(qty / min_qty + 1e-9) * min_qty, 10)
    if qty <= 0:
        return 0.0, 0.0, "below the minimum order size"
    return float(qty), lev, ""


def halt_reason(adj_eur: float, peak_adj_eur: float, day_ago_adj_eur: float | None, risk: dict) -> tuple[str, str] | None:
    """(kind, reason) when losses require new entries to stop. adj = equity net of deposits/withdrawals."""
    if peak_adj_eur > 0 and 1 - adj_eur / peak_adj_eur >= risk["drawdown_halt_pct"]:
        return "drawdown", f"equity is {100 * (1 - adj_eur / peak_adj_eur):.1f}% below its peak (limit {risk['drawdown_halt_pct'] * 100:.0f}%)"
    if day_ago_adj_eur and 1 - adj_eur / day_ago_adj_eur >= risk["daily_loss_halt_pct"]:
        return "daily", f"lost {100 * (1 - adj_eur / day_ago_adj_eur):.1f}% in 24 hours (limit {risk['daily_loss_halt_pct'] * 100:.0f}%)"
    return None
