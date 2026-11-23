"""Settings, API keys and price tables.

User-editable settings live in data/settings.json and are changed from the UI.
API keys come from the environment (or a .env file at the project root).
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
WEB_DIR = ROOT / "web"
SETTINGS_PATH = DATA_DIR / "settings.json"
DB_PATH = DATA_DIR / "remora.sqlite3"

load_dotenv(ROOT / ".env")

# Risk profiles: fraction of the Kelly bet to use, and a hard cap on the money
# lost at the stop, as a share of capital.
# Lowered after the one-year replay (docs/backtest-results.md): the old growth profile
# (½ Kelly, 10%) drew down 87%; ¼ Kelly with a 3% cap roughly halved drawdowns.
RISK_PROFILES = {
    "conservative": {"kelly_fraction": 0.1, "max_risk_pct": 0.01},
    "balanced": {"kelly_fraction": 0.15, "max_risk_pct": 0.02},
    "growth": {"kelly_fraction": 0.25, "max_risk_pct": 0.03},
}
LEGACY_RISK_PROFILES = {
    "conservative": {"kelly_fraction": 0.25, "max_risk_pct": 0.03},
    "balanced": {"kelly_fraction": 0.35, "max_risk_pct": 0.06},
    "growth": {"kelly_fraction": 0.5, "max_risk_pct": 0.10},
}

# USD per 1M tokens: (input, output). Output includes thinking tokens.
# Source: ai.google.dev/gemini-api/docs/pricing and docs.typesafe.ai/models (Nov 2026).
MODEL_PRICES_USD = {
    "gemini-3.1-flash-lite": (0.25, 1.50),
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3.6-flash": (0.75, 3.75),
    "gemini-3.8-flash": (0.75, 3.75),
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-decision-1": (0.10, 0.0),
    "jev": (0.042, 0.0),
}
# Grounding with Google Search on Gemini 3+: 5,000 free queries per month, then $14 / 1,000.
GROUNDING_FREE_QUERIES_PER_MONTH = 5000
GROUNDING_USD_PER_QUERY = 14 / 1000


def price_for(model: str) -> tuple[float, float]:
    if model in MODEL_PRICES_USD:
        return MODEL_PRICES_USD[model]
    if model.startswith("jev"):
        return MODEL_PRICES_USD["jev"]
    for key, val in MODEL_PRICES_USD.items():
        if model.startswith(key):
            return val
    # Unknown model: assume a Flash-class price so the budget guard errs on the safe side.
    return (0.75, 3.75)


@dataclass
class Settings:
    # Money
    capital_eur: float = 200.0
    margin_min_eur: float = 20.0
    margin_max_eur: float = 140.0
    leverage_min: float = 2.0
    leverage_max: float = 10.0
    risk_profile: str = "growth"
    max_positions: int = 4
    max_portfolio_margin_pct: float = 0.9

    # Venue
    region: str = "eu"  # "eu" = Kraken EU (MiFID platform), "intl" = everything Kraken lists
    taker_fee: float = 0.0005
    maker_fee: float = 0.0002
    min_volume_usd: float = 150_000.0  # 24h volume below this is flagged illiquid

    # Spot xStocks (Crash Dips tool)
    spot_capital_eur: float = 1000.0
    spot_fee_pct: float = 0.0026  # Kraken Spot taker / Convert estimate (0.26%)
    crash_scan_scope: str = "core"  # "core" (~80 flagship liquid xStocks) | "all" (all Kraken spot xStocks)
    crash_mode: str = "spot"  # "spot" (Spot xStocks) | "perps" (All Kraken Perpetual Contracts)

    # AI
    llm_enabled: bool = True
    gemini_model: str = "gemini-3.1-flash-lite"
    gemini_thinking: str = "low"
    deep_model: str = "gemini-3.1-flash-lite"
    deep_dive_count: int = 8
    ai_top_n: int = 12  # Gemini writes the analysis for this many top-ranked tickers
    decision_provider: str = "auto"  # auto | jev | gemini | off
    jev_model: str = "jev-latest"
    monthly_budget_eur: float = 20.0
    llm_concurrency: int = 4

    def risk(self) -> dict:
        return RISK_PROFILES.get(self.risk_profile, RISK_PROFILES["growth"])

    def to_dict(self) -> dict:
        return asdict(self)


_FIELD_TYPES = {f.name: f.type for f in fields(Settings)}


def load_settings() -> Settings:
    s = Settings()
    if SETTINGS_PATH.exists():
        try:
            raw = json.loads(SETTINGS_PATH.read_text())
            s = update_settings(s, raw, persist=False)
        except (json.JSONDecodeError, OSError):
            pass
    return s


def update_settings(s: Settings, patch: dict, persist: bool = True) -> Settings:
    data = s.to_dict()
    for k, v in patch.items():
        if k not in data or v is None:
            continue
        cur = data[k]
        try:
            if isinstance(cur, bool):
                v = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes", "on")
            elif isinstance(cur, int):
                v = int(float(v))
            elif isinstance(cur, float):
                v = float(v)
            else:
                v = str(v)
        except (TypeError, ValueError):
            continue
        data[k] = v
    # Keep ranges sane.
    data["margin_min_eur"] = max(1.0, data["margin_min_eur"])
    data["margin_max_eur"] = max(data["margin_min_eur"], data["margin_max_eur"])
    data["leverage_min"] = max(1.0, data["leverage_min"])
    data["leverage_max"] = max(data["leverage_min"], data["leverage_max"])
    data["spot_capital_eur"] = max(25.0, data["spot_capital_eur"])
    data["spot_fee_pct"] = max(0.0, min(0.05, data["spot_fee_pct"]))
    data["max_positions"] = max(1, min(12, data["max_positions"]))
    if data["crash_scan_scope"] not in ("core", "all"):
        data["crash_scan_scope"] = "core"
    if data["crash_mode"] not in ("spot", "perps"):
        data["crash_mode"] = "spot"
    if data["risk_profile"] not in RISK_PROFILES:
        data["risk_profile"] = "growth"
    if data["region"] not in ("eu", "intl"):
        data["region"] = "eu"
    new = Settings(**data)
    if persist:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        SETTINGS_PATH.write_text(json.dumps(new.to_dict(), indent=2))
    return new


@dataclass
class Keys:
    gemini: str = field(default_factory=lambda: os.getenv("GEMINI_API_KEY", "").strip())
    typesafe: str = field(default_factory=lambda: os.getenv("TYPESAFE_API_KEY", "").strip())


def keys() -> Keys:
    load_dotenv(ROOT / ".env", override=True)
    return Keys()
