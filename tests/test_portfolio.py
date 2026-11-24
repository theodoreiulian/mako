"""Unit & integration tests for the Kraken Futures Portfolio Manager & full app integration."""

from __future__ import annotations

import base64
import hashlib
import hmac
import inspect
import os
import stat

import pytest
from fastapi.testclient import TestClient

from remora import config, storage
from remora.portfolio import health as pf_health
from remora.server import app
from remora.sources import kraken as kraken_fut
from remora.sources import kraken_account as ka


# ---------------- 1. Signing & Read-Only Safety ----------------

def test_kraken_futures_signature():
    secret_bytes = b"super-secret-kraken-key-material-32b"
    b64_secret = base64.b64encode(secret_bytes).decode("ascii")

    # Futures Authent test vector: strips /derivatives prefix identically
    sig1 = ka.sign_futures("/derivatives/api/v3/accounts", None, "1700000000123", b64_secret)
    sig2 = ka.sign_futures("/api/v3/accounts", None, "1700000000123", b64_secret)
    assert sig1 == sig2
    f_sha = hashlib.sha256(b"1700000000123/api/v3/accounts").digest()
    f_mac = hmac.new(secret_bytes, f_sha, hashlib.sha512).digest()
    assert sig1 == base64.b64encode(f_mac).decode("ascii")

    # Invalid base64 secret raises KrakenAuthError
    with pytest.raises(ka.KrakenAuthError):
        ka.sign_futures("/derivatives/api/v3/accounts", None, "123", "not-valid-base64!!!")


def test_kraken_account_module_is_strictly_read_only():
    src = inspect.getsource(ka)
    for forbidden in ("/0/private/AddOrder", "/0/private/CancelOrder", "/0/private/Withdraw", "sendorder", "cancelorder", "editorder"):
        assert forbidden.lower() not in src.lower()
    # Kraken Spot is gone entirely.
    assert not hasattr(ka, "KrakenSpotReadClient") and not hasattr(ka, "fetch_spot_portfolio")


def test_derivatives_portfolio_payload_linear_inverse_and_stops():
    insts = [
        kraken_fut.Instrument("PF_XBTUSD", "XBT", "Layer 1", "crypto", "Bitcoin", "Bitcoin", 10.0, 0.1, 0.05, 0.0001, 0.5, True),
        kraken_fut.Instrument("PI_ETHUSD", "ETH", "Layer 1", "crypto", "Ethereum", "Ethereum", 10.0, 0.1, 0.05, 1.0, 0.1, True),
    ]
    tickers = {
        "PF_XBTUSD": {"markPrice": 80000.0, "indexPrice": 79950.0, "relativeFundingRate": -0.00005, "change24h": 2.5},
        "PI_ETHUSD": {"markPrice": 2500.0, "indexPrice": 2500.0, "relativeFundingRate": 0.00004, "change24h": -1.5},
    }
    accounts = {
        "flex": {
            "portfolioValue": 2000.0,
            "marginEquity": 2100.0,
            "initialMargin": 400.0,
            "maintenanceMargin": 200.0,
            "availableMargin": 1700.0,
            "pnl": 120.0,
            "unrealizedFunding": 2.0,
            "currencies": {"USD": {"quantity": 2000.0, "value": 2000.0, "collateral": 2000.0, "available": 1700.0}},
        }
    }
    open_positions = [
        {"symbol": "pf_xbtusd", "side": "long", "size": 0.02, "price": 76000.0, "maxFixedLeverage": 5.0, "fillTime": "2026-11-22T10:00:00Z"},
        {"symbol": "pi_ethusd", "side": "short", "size": 500.0, "price": 2600.0, "fillTime": "2026-11-23T08:00:00Z"},
    ]
    open_orders = [
        {"order_id": "O1", "symbol": "PF_XBTUSD", "side": "sell", "orderType": "stp", "stopPrice": 74000.0, "unfilledSize": 0.02, "reduceOnly": True},
        {"order_id": "O2", "symbol": "PF_XBTUSD", "side": "sell", "orderType": "take_profit", "stopPrice": 88000.0, "unfilledSize": 0.02, "reduceOnly": True},
    ]
    df = ka.build_derivatives_portfolio_payload(
        accounts=accounts,
        open_positions=open_positions,
        open_orders=open_orders,
        fills=[],
        instruments=insts,
        tickers=tickers,
        eurusd=1.08,
    )
    assert df["connected"] is True
    by_sym = {p["symbol"]: p for p in df["positions"]}
    btc = by_sym["PF_XBTUSD"]
    assert btc["notional_usd"] == pytest.approx(1600.0)
    assert btc["unrealized_pnl_usd"] == pytest.approx(80.0)
    assert btc["margin_mode"] == "isolated"
    assert btc["leverage"] == 5.0
    assert btc["has_stop_loss"] is True
    assert btc["stop_loss_price"] == 74000.0
    assert btc["take_profit_price"] == 88000.0
    assert btc["est_daily_funding_usd"] > 0  # long receiving negative funding

    eth = by_sym["PI_ETHUSD"]
    assert eth["notional_usd"] == pytest.approx(500.0)
    assert eth["has_stop_loss"] is False
    assert eth["unrealized_pnl_usd"] > 0  # short from 2600 -> 2500
    assert df["account"]["unprotected_count"] == 1


# ---------------- 4. Health Scoring & Crash Dips Replacements ----------------

def test_deriv_health_scoring_and_replacements():
    macro = {"vix": {"close": 35.0}}

    # 1. LONG without stop-loss -> SET STOP
    sol_pos = {"symbol": "PF_SOLUSD", "display": "SOL", "side": "long", "mark_price": 140.0, "entry_price": 138.0, "leverage": 3.0, "roe_pct": 4.0, "has_stop_loss": False, "dist_to_liq_pct": 28.0, "funding_8h_pct": -0.02, "est_daily_funding_eur": 0.5, "notional_eur": 300.0}
    sol_an = {
        "symbol": "PF_SOLUSD", "score": 76.0, "tier": "strong_trade", "recommended_side": "long", "best_side": "long", "group": "Crypto L1 / L2",
        "tech": {"trend_score": 0.35, "momentum_score": 0.4}, "catalysts": {"event_risk": "none", "long_penalty": 0},
        "plans": {
            "long": {"expected_r": 0.25, "stop": 128.0, "target": 170.0, "stop_pct": 8.5, "target_pct": 21.0, "leverage": 4.0, "ev_eur": 6.0, "p_win": 0.38, "max_hold_h": 120},
            "short": {"expected_r": -0.15, "stop": 152.0, "target": 115.0, "stop_pct": 8.5, "target_pct": 17.8, "leverage": 4.0, "ev_eur": -3.0, "p_win": 0.22, "max_hold_h": 120},
        },
    }
    h_sol = pf_health.evaluate_deriv_position(sol_pos, sol_an, macro, {})
    assert h_sol["action"] == "set_stop"
    assert h_sol["recommended_stop"] == 128.0

    # 2. LONG opposing a high-conviction scan SHORT -> CLOSE + flip_opportunity
    weak_pos = {"symbol": "PF_WEAKUSD", "display": "WEAK", "side": "long", "mark_price": 10.0, "entry_price": 10.5, "leverage": 5.0, "roe_pct": -22.0, "has_stop_loss": True, "stop_loss_price": 9.0, "dist_to_stop_pct": 10.0, "dist_to_liq_pct": 14.0, "funding_8h_pct": 0.05, "est_daily_funding_eur": -1.2, "notional_eur": 500.0}
    weak_an = {
        "symbol": "PF_WEAKUSD", "score": 74.0, "tier": "strong_trade", "recommended_side": "short", "best_side": "short", "group": "Other Crypto",
        "tech": {"trend_score": -0.6, "momentum_score": -0.5}, "catalysts": {"event_risk": "none", "long_penalty": 18.0},
        "plans": {
            "long": {"expected_r": -0.18, "stop": 9.1, "target": 12.2, "stop_pct": 9.0, "target_pct": 22.0, "leverage": 3.0, "ev_eur": -4.0, "p_win": 0.18, "max_hold_h": 96},
            "short": {"expected_r": 0.28, "stop": 10.9, "target": 7.75, "stop_pct": 9.0, "target_pct": 22.5, "leverage": 4.0, "ev_eur": 7.5, "p_win": 0.40, "max_hold_h": 96},
        },
    }
    h_weak = pf_health.evaluate_deriv_position(weak_pos, weak_an, macro, {})
    assert h_weak["health_status"] in ("critical", "at_risk")
    assert h_weak["action"] == "close"
    assert h_weak["flip_opportunity"] is True

    perp_scan_results = [
        {
            "symbol": "PF_ETHUSD", "display": "ETH", "name": "Ethereum", "tier": "strong_trade", "recommended_side": "short",
            "score": 78.0, "group": "Crypto L1 / L2", "archetype": "Portfolio Hedge", "inst": {"region_ok": True},
            "recommended_plan": {"expected_r": 0.24, "ev_eur": 8.0, "margin_eur": 45.0, "leverage": 4.0, "p_win": 0.36, "rr": 2.5},
        },
        {
            "symbol": "PF_RESTRICTED", "display": "RST", "name": "Restricted", "tier": "strong_trade", "recommended_side": "long",
            "score": 90.0, "group": "Forex", "inst": {"region_ok": False},
            "recommended_plan": {"expected_r": 0.4, "ev_eur": 12.0, "margin_eur": 45.0, "leverage": 4.0, "p_win": 0.42, "rr": 2.5},
        },
    ]
    d_reps = pf_health.find_deriv_replacements(weak_pos, {"PF_SOLUSD", "PF_WEAKUSD"}, perp_scan_results, net_exposure_eur=800.0)
    assert [r["symbol"] for r in d_reps] == ["PF_ETHUSD"]
    assert d_reps[0]["match_type"] == "Portfolio Hedge"

    # Account summary is perps-only
    sol_pos["health"] = h_sol
    weak_pos["health"] = h_weak
    weak_pos["replacements"] = d_reps
    audit = pf_health.summarize_portfolio_health(
        {"connected": True, "positions": [sol_pos, weak_pos], "account": {"margin_utilization_pct": 30.0}}, macro, perp_scan_results
    )
    assert audit["action_counts"]["missing_stops"] == 1
    assert [sw["current_symbol"] for sw in audit["top_swaps"]] == ["PF_WEAKUSD"]
    assert "idle_cash_ideas" not in audit and "spot_health_score" not in audit


# ---------------- 5. Credentials, Storage & Server Integration ----------------

def test_credentials_storage_and_api_endpoints(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "KRAKEN_KEYS_PATH", tmp_path / "kraken_keys.json")
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test_pf.db")
    monkeypatch.delenv("KRAKEN_FUTURES_API_KEY", raising=False)
    monkeypatch.delenv("KRAKEN_FUTURES_API_SECRET", raising=False)
    storage.init()

    # A key file from an older version that still holds Spot keys
    (tmp_path / "kraken_keys.json").write_text('{"spot_key": "OLDSPOTKEY123", "spot_secret": "b2xk"}')

    # Save local credentials and verify masking + file permissions
    st = config.save_kraken_credentials(
        futures_key="ABCDEFGHIJKLMNOPQRST",
        futures_secret=base64.b64encode(b"fut-secret").decode("ascii"),
    )
    assert st["futures_configured"] is True
    assert st["futures_key_hint"] == "ABCD…QRST"
    assert "fut-secret" not in str(st)
    mode = stat.S_IMODE(os.stat(tmp_path / "kraken_keys.json").st_mode)
    assert mode == 0o600
    assert "spot" not in (tmp_path / "kraken_keys.json").read_text()

    cleared = config.clear_kraken_credentials()
    assert cleared["futures_configured"] is False
    assert not (tmp_path / "kraken_keys.json").exists()

    # SQLite snapshot round-trip
    sid = storage.save_portfolio_snapshot("deep", {"total_value_eur": 1234.5, "analyzed_at": 100.0}, {"connected": True, "combined": {"total_value_eur": 1234.5}, "derivatives": {"connected": True}})
    assert sid > 0
    latest = storage.get_latest_portfolio_snapshot()
    assert latest is not None and latest["summary"]["total_value_eur"] == 1234.5

    # FastAPI endpoints & HTML default tab
    client = TestClient(app)
    r_home = client.get("/")
    assert r_home.status_code == 200
    assert '<button class="view on" data-view="portfolio"' in r_home.text
    assert r_home.text.index('data-view="portfolio"') < r_home.text.index('data-view="weekend"')
    assert r_home.text.index('data-view="weekend"') < r_home.text.index('data-view="crash"')
    assert '<main id="portfolioView"></main>' in r_home.text
    assert '<main id="weekendView" hidden></main>' in r_home.text

    r_pfjs = client.get("/static/portfolio.js")
    assert r_pfjs.status_code == 200 and "initPortfolio" in r_pfjs.text

    r_crjs = client.get("/static/crash.js")
    assert r_crjs.status_code == 200

    r_pf_status = client.get("/api/portfolio/status")
    assert r_pf_status.status_code == 200
    assert "stage_order" in r_pf_status.json()
    assert r_pf_status.json()["has_snapshot"] is True

    r_pf = client.get("/api/portfolio")
    assert r_pf.status_code == 200
    assert r_pf.json()["connected"] is True

    # A snapshot saved by a version that still synced Kraken Spot is not served
    storage.save_portfolio_snapshot("sync", {"total_value_eur": 9999.0}, {"connected": True, "combined": {"total_value_eur": 9999.0}, "spot": {"connected": True}})
    r_old = client.get("/api/portfolio").json()
    assert r_old["connected"] is False and "spot" not in r_old

    # Spot credentials are no longer accepted
    assert client.post("/api/portfolio/credentials", json={"spot_key": "A", "spot_secret": "B"}).status_code == 400

    # Delete endpoint & unconfigured analyze check
    assert client.delete("/api/portfolio/credentials").status_code == 200
    assert client.delete("/api/portfolio/credentials/all").status_code == 200
    r_an = client.post("/api/portfolio/analyze")
    assert r_an.status_code == 400


def test_perps_scan_and_portfolio_manager_coherence():
    macro = {"diagnosis": {"severity_score": 55}, "vix": {"close": 29.0}}

    # 1. Faithfully executed Crash Dips #1 counter-trend relief-fade SHORT (2x + SL + wide liq)
    #    must be evaluated as HEALTHY / HOLD despite counter-trend 4h bounce technicals.
    faithful_pos = {
        "symbol": "PF_MONUSD", "display": "MON", "side": "short", "mark_price": 0.025,
        "entry_price": 0.025, "leverage": 2.0, "roe_pct": 2.0, "has_stop_loss": True,
        "stop_loss_price": 0.0285, "dist_to_stop_pct": 14.0, "dist_to_liq_pct": 42.0,
        "funding_8h_pct": 0.005, "est_daily_funding_eur": 0.01, "notional_eur": 120.0,
    }
    faithful_an = {
        "symbol": "PF_MONUSD", "score": 78.0, "tier": "strong_trade",
        "recommended_side": "short", "best_side": "short", "group": "Crypto L1 / L2",
        "tech": {"trend_score": 0.45, "momentum_score": 0.55},
        "pillars": {
            "dislocation": {"score": 82.0, "bias": -0.68},
            "fundamentals": {"score": 72.0, "bias": -0.45},
            "catalysts": {"score": 68.0, "bias": -0.35},
        },
        "catalysts": {"event_risk": "none", "has_tail_event": False, "long_penalty": 0.0},
        "plans": {
            "short": {
                "expected_r": 0.26, "stop": 0.0285, "target": 0.0175,
                "stop_pct": 14.0, "target_pct": 30.0, "leverage": 2.2,
                "ev_eur": 3.5, "p_win": 0.37, "max_hold_h": 80.0, "strategy": "relief_fade",
            },
            "long": {"expected_r": -0.18, "stop_pct": 12.0, "leverage": 2.0, "ev_eur": -2.5},
        },
        "flags": [],
    }
    h_faithful = pf_health.evaluate_deriv_position(faithful_pos, faithful_an, macro, {})
    assert h_faithful["health_status"] == "healthy"
    assert h_faithful["health_score"] >= 76.0
    assert h_faithful["action"] in ("hold", "tighten_tp")
    assert h_faithful["thesis_score"] >= 72.0
    assert h_faithful["execution_score"] >= 90.0

    # 2. Same setup executed recklessly (5x, no SL, liquidation inside 16% stop distance)
    #    must NOT show Watch; must recommend REDUCE and stay in at_risk/critical band (<= 54).
    reckless_pos = {
        "symbol": "PF_MONUSD", "display": "MON", "side": "short", "mark_price": 0.025,
        "entry_price": 0.024, "leverage": 5.0, "roe_pct": -18.0, "has_stop_loss": False,
        "dist_to_liq_pct": 10.3, "funding_8h_pct": 0.005, "est_daily_funding_eur": 0.01, "notional_eur": 300.0,
    }
    h_reckless = pf_health.evaluate_deriv_position(reckless_pos, faithful_an, macro, {})
    assert h_reckless["action"] == "reduce"
    assert h_reckless["health_score"] <= 54.0
    assert h_reckless["health_status"] in ("at_risk", "critical")

    # 3. Capped Watch/tail-risk setup held at 5x without SL must recommend CLOSE_ROTATE / CLOSE & <= 54 health.
    ace_pos = {
        "symbol": "PF_ACEUSD", "display": "ACE", "side": "short", "mark_price": 0.25,
        "entry_price": 0.24, "leverage": 5.0, "roe_pct": -20.0, "has_stop_loss": False,
        "dist_to_liq_pct": 10.3, "funding_8h_pct": 0.35, "est_daily_funding_eur": 0.5, "notional_eur": 180.0,
    }
    ace_an = {
        "symbol": "PF_ACEUSD", "score": 56.0, "tier": "watch",
        "tier_reason": "Capped at Watch due to security/halt tail risk, extreme global squeeze conflict, extreme 4h volatility",
        "recommended_side": "none", "best_side": "short", "group": "Meme & Gaming",
        "pos": {"cross_funding_8h_pct": -0.869},
        "tech": {"trend_score": 0.4, "momentum_score": 0.3},
        "catalysts": {"event_risk": "high", "has_tail_event": True, "long_penalty": 28.0},
        "plans": {
            "short": {"expected_r": 0.15, "stop": 0.29, "target": 0.15, "stop_pct": 16.0, "target_pct": 40.0, "leverage": 2.0, "ev_eur": 1.8, "max_hold_h": 80.0, "strategy": "relief_fade"},
            "long": {"expected_r": -0.10, "stop_pct": 16.0, "leverage": 2.0, "ev_eur": -1.2},
        },
        "flags": [
            "Extreme 4h volatility (19.9% ATR) exceeds 16% stop cap",
            "Active security exploit, trading halt, or insolvency tail event",
            "Opposing global positioning (cross funding -0.869%/8h) — high squeeze risk",
        ],
    }
    h_ace = pf_health.evaluate_deriv_position(ace_pos, ace_an, macro, {})
    assert h_ace["action"] in ("close", "close_rotate")
    assert h_ace["health_score"] <= 54.0
    assert h_ace["health_status"] in ("at_risk", "critical")
