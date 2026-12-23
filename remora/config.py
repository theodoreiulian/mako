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
DATA_DIR = Path(os.environ.get("REMORA_DATA_DIR") or (ROOT / "data")).expanduser()
WEB_DIR = ROOT / "web"
SETTINGS_PATH = DATA_DIR / "settings.json"
KRAKEN_KEYS_PATH = DATA_DIR / "kraken_keys.json"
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

    # Trading
    trading_dry_run: bool = False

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
    data["max_positions"] = max(1, min(12, data["max_positions"]))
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


def _read_local_kraken_keys() -> dict[str, str]:
    if not KRAKEN_KEYS_PATH.exists():
        return {}
    try:
        raw = json.loads(KRAKEN_KEYS_PATH.read_text())
        if isinstance(raw, dict):
            return {k: str(v).strip() for k, v in raw.items() if v}
    except (json.JSONDecodeError, OSError):
        pass
    return {}


def mask_key(k: str | None) -> str | None:
    s = (k or "").strip()
    if not s:
        return None
    if len(s) >= 10:
        return f"{s[:4]}…{s[-4:]}"
    return "••••"


def kraken_credentials() -> dict[str, str | None]:
    """Resolve Kraken Futures credentials from the local store or env."""
    load_dotenv(ROOT / ".env", override=True)
    local = _read_local_kraken_keys()

    env_key = (os.getenv("KRAKEN_FUTURES_API_KEY") or os.getenv("KRAKEN_DERIVATIVES_API_KEY") or "").strip()
    env_secret = (os.getenv("KRAKEN_FUTURES_API_SECRET") or os.getenv("KRAKEN_DERIVATIVES_API_SECRET") or "").strip()
    loc_key = local.get("futures_key", "")
    loc_secret = local.get("futures_secret", "")

    if loc_key and loc_secret:
        key, secret, source = loc_key, loc_secret, "local"
    elif env_key and env_secret:
        key, secret, source = env_key, env_secret, "env"
    else:
        key = loc_key or env_key
        secret = loc_secret or env_secret
        source = "local" if (loc_key or loc_secret) else ("env" if (env_key or env_secret) else None)

    return {"futures_key": key, "futures_secret": secret, "futures_source": source}


def kraken_credentials_status() -> dict:
    """Public credential status with masked hints only — never exposes secrets."""
    c = kraken_credentials()
    ok = bool(c["futures_key"] and c["futures_secret"])
    return {
        "futures_configured": ok,
        "futures_key_hint": mask_key(c["futures_key"]) if ok else None,
        "futures_source": c["futures_source"] if ok else None,
    }


# Spot keys saved by earlier versions; dropped from the key file on the next save or clear.
_LEGACY_SPOT_KEYS = ("spot_key", "spot_secret")


def _write_local_kraken_keys(cur: dict[str, str]) -> None:
    for k in _LEGACY_SPOT_KEYS:
        cur.pop(k, None)
    if cur:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        KRAKEN_KEYS_PATH.write_text(json.dumps(cur, indent=2))
        try:
            os.chmod(KRAKEN_KEYS_PATH, 0o600)
        except OSError:
            pass
    elif KRAKEN_KEYS_PATH.exists():
        KRAKEN_KEYS_PATH.unlink()


def save_kraken_credentials(*, futures_key: str | None = None, futures_secret: str | None = None) -> dict:
    """Persist Kraken Futures keys to gitignored local data/kraken_keys.json (0o600)."""
    cur = _read_local_kraken_keys()
    for k, v in {"futures_key": futures_key, "futures_secret": futures_secret}.items():
        if v is not None and str(v).strip():
            cur[k] = str(v).strip()
    _write_local_kraken_keys(cur)
    return kraken_credentials_status()


def clear_kraken_credentials() -> dict:
    """Remove locally saved Kraken Futures credentials."""
    cur = _read_local_kraken_keys()
    cur.pop("futures_key", None)
    cur.pop("futures_secret", None)
    _write_local_kraken_keys(cur)
    return kraken_credentials_status()
