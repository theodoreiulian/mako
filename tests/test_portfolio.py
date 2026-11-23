"""Unit & integration tests for the Kraken Pro Read-Only Portfolio Manager & full app integration."""

from __future__ import annotations

import base64
import hashlib
import hmac
import inspect
import os
import stat
import time
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from remora import config, storage
from remora.config import Settings
from remora.crash import macro as crash_macro
from remora.portfolio import health as pf_health
from remora.server import app
from remora.sources import kraken as kraken_fut
from remora.sources import kraken_account as ka


# ---------------- 1. Signing & Read-Only Safety ----------------

def test_kraken_spot_and_futures_signatures():
    secret_bytes = b"super-secret-kraken-key-material-32b"
    b64_secret = base64.b64encode(secret_bytes).decode("ascii")

    # Spot API-Sign test vector
    data = {"nonce": "1700000000000", "asset": "ZEUR"}
    sig, postdata = ka.sign_spot("/0/private/BalanceEx", data, b64_secret)
    assert postdata == urlencode(data)
    expected_sha = hashlib.sha256(("1700000000000" + postdata).encode("utf-8")).digest()
    expected_mac = hmac.new(secret_bytes, b"/0/private/BalanceEx" + expected_sha, hashlib.sha512).digest()
    assert sig == base64.b64encode(expected_mac).decode("ascii")

    # Futures Authent test vector: strips /derivatives prefix identically
    sig1 = ka.sign_futures("/derivatives/api/v3/accounts", None, "1700000000123", b64_secret)
    sig2 = ka.sign_futures("/api/v3/accounts", None, "1700000000123", b64_secret)
    assert sig1 == sig2
    f_sha = hashlib.sha256(b"1700000000123/api/v3/accounts").digest()
    f_mac = hmac.new(secret_bytes, f_sha, hashlib.sha512).digest()
    assert sig1 == base64.b64encode(f_mac).decode("ascii")

    # Invalid base64 secret raises KrakenAuthError
    with pytest.raises(ka.KrakenAuthError):
        ka.sign_spot("/0/private/BalanceEx", data, "not-valid-base64!!!")
    with pytest.raises(ka.KrakenAuthError):
        ka.sign_futures("/derivatives/api/v3/accounts", None, "123", "not-valid-base64!!!")


def test_kraken_account_module_is_strictly_read_only():
    src = inspect.getsource(ka)
    for forbidden in ("/0/private/AddOrder", "/0/private/CancelOrder", "/0/private/Withdraw", "sendorder", "cancelorder", "editorder"):
        assert forbidden.lower() not in src.lower()


# ---------------- 2. Spot Normalization, Merging & Cost Basis ----------------

def test_spot_normalization_preserves_dot_tickers_and_merges_staking():
    xstocks = {"BRK.Bx": {"base": "BRK.Bx", "underlying": "BRK.B"}, "NVDAx": {"base": "NVDAx", "underlying": "NVDA"}}
    assets_meta = {"XXBT": {"altname": "XBT"}, "ZEUR": {"altname": "EUR"}, "ETH2": {"altname": "ETH2"}}

    n_brk = ka.normalize_spot_asset("BRK.Bx.T", assets_meta, xstocks)
    assert n_brk["canonical"] == "BRK.Bx"
    assert n_brk["underlying"] == "BRK.B"
    assert n_brk["asset_type"] == "xstock"

    n_nvda = ka.normalize_spot_asset("NVDAx.T", assets_meta, xstocks)
    assert n_nvda["underlying"] == "NVDA"
    assert n_nvda["xstock"] == "NVDAx"
    assert n_nvda["asset_type"] == "xstock"

    n_btc = ka.normalize_spot_asset("XXBT", assets_meta, xstocks)
    assert n_btc["canonical"] == "BTC"
    assert n_btc["asset_type"] == "crypto"

    n_sol_s = ka.normalize_spot_asset("SOL.S", assets_meta, xstocks)
    assert n_sol_s["canonical"] == "SOL"
    assert n_sol_s["is_staked"] is True

    n_eth2 = ka.normalize_spot_asset("ETH2.S", assets_meta, xstocks)
    assert n_eth2["canonical"] == "ETH"
    assert n_eth2["is_staked"] is True

    n_eur = ka.normalize_spot_asset("ZEUR", assets_meta, xstocks)
    assert n_eur["canonical"] == "EUR" and n_eur["asset_type"] == "fiat"


def test_spot_portfolio_payload_valuation_and_cost_basis():
    now = time.time()
    assets_meta = {"XXBT": {"altname": "XBT"}, "ZEUR": {"altname": "EUR"}, "NVDAx.T": {"aclass": "tokenized_asset"}}
    pairs_meta = {
        "XXBTZUSD": {"base": "XXBT", "quote": "ZUSD", "altname": "XBTUSD", "wsname": "XBT/USD"},
        "NVDAxUSD": {"base": "NVDAx", "quote": "USD", "altname": "NVDAxUSD", "wsname": "NVDAx/USD"},
    }
    raw_balances = {
        "XXBT": {"balance": "0.10", "hold_trade": "0.0"},
        "XXBT.S": {"balance": "0.05", "hold_trade": "0.0"},
        "NVDAx.T": {"balance": "4.0", "hold_trade": "0.0"},
        "ZEUR": {"balance": "500.0", "hold_trade": "0.0"},
        "DUST": {"balance": "0.01", "hold_trade": "0.0"},
    }
    spot_tickers = {
        "XXBTZUSD": {"a": ["80100"], "b": ["79900"], "c": ["80000"], "o": "78000"},
    }
    xstocks_list = [
        {"pair": "NVDAx/USD", "altname": "NVDAxUSD", "base": "NVDAx", "underlying": "NVDA", "tradability": "online_24_7", "kraken_mid": 130.0, "kraken_spread_pct": 0.1},
    ]
    trades_history = {
        "T1": {"pair": "XXBTZUSD", "time": now - 86400 * 10, "type": "buy", "cost": "10500", "fee": "20", "vol": "0.15", "margin": "0"},
    }
    ledgers = {
        "L1": {"refid": "CONV1", "time": now - 86400 * 5, "type": "spend", "asset": "ZEUR", "amount": "-400", "fee": "0"},
        "L2": {"refid": "CONV1", "time": now - 86400 * 5, "type": "receive", "asset": "NVDAx.T", "amount": "4.0", "fee": "0"},
    }
    pf = ka.build_spot_portfolio_payload(
        raw_balances=raw_balances,
        trade_balance={},
        open_orders={},
        open_margin_positions={},
        trades_history=trades_history,
        ledgers=ledgers,
        assets_meta=assets_meta,
        pairs_meta=pairs_meta,
        spot_tickers=spot_tickers,
        xstocks_list=xstocks_list,
        convert_catalog={},
        eurusd=1.08,
    )
    assert pf["connected"] is True
    by_asset = {p["asset"]: p for p in pf["positions"]}
    assert by_asset["BTC"]["qty"] == pytest.approx(0.15)
    assert by_asset["BTC"]["spot_qty"] == pytest.approx(0.10)
    assert by_asset["BTC"]["staked_qty"] == pytest.approx(0.05)
    assert by_asset["BTC"]["avg_entry_usd"] == pytest.approx(10520.0 / 0.15, rel=1e-3)
    assert by_asset["BTC"]["unrealized_pnl_usd"] == pytest.approx((80000.0 - 10520.0 / 0.15) * 0.15, abs=1.0)

    # Convert ledger cost basis for NVDAx: 400 EUR * 1.08 = $432 for 4 shares -> $108/sh
    assert by_asset["NVDAx"]["avg_entry_usd"] == pytest.approx(108.0, rel=1e-3)
    assert by_asset["NVDAx"]["unrealized_pnl_usd"] == pytest.approx((130.0 - 108.0) * 4.0, abs=0.5)
    assert pf["summary"]["dust_count"] == 1


# ---------------- 3. Derivatives Parsing & Stop/TP Matching ----------------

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

def test_spot_and_deriv_health_scoring_and_replacements():
    macro = {"diagnosis": {"cash_reserve_pct": 0.25}, "vix": {"close": 35.0}}

    # 1. Spot healthy Strong Buy compounder -> HOLD & ADD
    msft_pos = {"asset": "MSFTx", "display": "MSFT", "underlying": "MSFT", "asset_type": "xstock", "weight_pct": 14.0, "value_eur": 300.0, "unrealized_pnl_pct": -6.0}
    msft_an = {
        "underlying": "MSFT", "xstock": "MSFTx", "name": "Microsoft", "score": 82.0, "tier": "strong_buy", "archetype": "Quality Hyperscaler",
        "pillars": {"dislocation": 78, "quality": 88, "valuation": 80, "technical": 75, "safety": 90, "execution": 85},
        "tech": {"rsi14": 29.0, "dd_52w": -18.0, "vs_sma200": -4.0},
        "valuation_metrics": {"upside_mean_pct": 32.0},
        "dip_backtest": {"win_20d": 0.68, "med_20d_pct": 5.5},
        "catalysts": {"has_structural_impairment": False, "red_flags": [], "bull_cues": []},
        "spot_plan": {"target": 460.0, "invalidation": 330.0, "upside_pct": 25.0, "ev_pct": 6.5, "tranches": [{"price": 380}, {"price": 365}, {"price": 348}]},
        "summary": {"sector": "Technology"},
        "inst": {"tradability": "online_24_7"},
        "narrative": {"bull_points": ["Net cash fortress"], "bear_points": []},
    }
    h_msft = pf_health.evaluate_spot_position(msft_pos, msft_an, macro, {"cash_pct": 25.0, "sector_weights": {"Technology": 25.0}})
    assert h_msft["health_status"] == "healthy"
    assert h_msft["action"] == "hold_add"

    # 2. Spot structurally impaired NVDAx -> CLOSE / ROTATE
    nvda_pos = {"asset": "NVDAx", "display": "NVDA", "underlying": "NVDA", "asset_type": "xstock", "weight_pct": 18.0, "value_eur": 400.0, "unrealized_pnl_pct": -28.0}
    nvda_an = {
        "underlying": "NVDA", "xstock": "NVDAx", "name": "Nvidia", "score": 34.0, "tier": "avoid", "tier_reason": "Active SEC probe + CEO exit",
        "pillars": {"dislocation": 70, "quality": 60, "valuation": 50, "technical": 35, "safety": 18, "execution": 85},
        "tech": {"rsi14": 28.0, "dd_52w": -47.0, "vs_sma200": -32.0},
        "valuation_metrics": {"upside_mean_pct": 12.0},
        "catalysts": {"has_structural_impairment": True, "red_flags": [{"label": "SEC Probe", "detail": "Enforcement inquiry"}], "bull_cues": []},
        "summary": {"sector": "Technology"},
        "inst": {"tradability": "online_24_7"},
        "narrative": {"bull_points": [], "bear_points": ["Governance risk"]},
    }
    h_nvda = pf_health.evaluate_spot_position(nvda_pos, nvda_an, macro, {"cash_pct": 25.0, "sector_weights": {"Technology": 30.0}})
    assert h_nvda["health_status"] in ("critical", "at_risk")
    assert h_nvda["action"] == "close"
    assert h_nvda["needs_replacement"] is True

    # Spot replacements exclude held MSFT & not_on_kraken INTU, recommend TSM & LLY
    spot_scan_results = [
        msft_an,
        {
            "underlying": "TSM", "xstock": "TSMx", "name": "TSMC", "score": 84.0, "tier": "strong_buy", "archetype": "Semi Bottleneck",
            "tech": {"price": 175.0}, "summary": {"sector": "Technology"}, "inst": {"tradability": "online_24_7"},
            "valuation_metrics": {"upside_mean_pct": 28.0}, "dip_backtest": {"win_20d": 0.65},
            "spot_plan": {"upside_pct": 24.0, "ev_pct": 7.1}, "catalysts": {"has_structural_impairment": False},
        },
        {
            "underlying": "INTU", "xstock": "INTUx", "name": "Intuit", "score": 86.0, "tier": "strong_buy", "archetype": "Software",
            "tech": {"price": 600.0}, "summary": {"sector": "Technology"}, "inst": {"tradability": "not_on_kraken"},
            "spot_plan": {"upside_pct": 20.0, "ev_pct": 5.0}, "catalysts": {"has_structural_impairment": False},
        },
        {
            "underlying": "LLY", "xstock": "LLYx", "name": "Eli Lilly", "score": 76.0, "tier": "strong_buy", "archetype": "Quality Compounder",
            "tech": {"price": 800.0}, "summary": {"sector": "Health Care"}, "inst": {"tradability": "spot_market_hours"},
            "spot_plan": {"upside_pct": 18.0, "ev_pct": 4.8}, "catalysts": {"has_structural_impairment": False},
        },
    ]
    nvda_pos["analysis"] = nvda_an
    reps = pf_health.find_spot_replacements(nvda_pos, {"MSFT", "NVDA"}, spot_scan_results, [], {"Technology": 30.0})
    rep_u = [r["underlying"] for r in reps]
    assert "TSM" in rep_u and "LLY" in rep_u
    assert "MSFT" not in rep_u and "INTU" not in rep_u

    # 3. Derivatives LONG without stop-loss -> SET STOP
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

    # 4. Derivatives LONG opposing Crash Dips high-conviction SHORT -> CLOSE + flip_opportunity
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


# ---------------- 5. Credentials, Storage & Server Integration ----------------

def test_credentials_storage_and_api_endpoints(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "KRAKEN_KEYS_PATH", tmp_path / "kraken_keys.json")
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "test_pf.db")
    monkeypatch.delenv("KRAKEN_SPOT_API_KEY", raising=False)
    monkeypatch.delenv("KRAKEN_SPOT_API_SECRET", raising=False)
    monkeypatch.delenv("KRAKEN_FUTURES_API_KEY", raising=False)
    monkeypatch.delenv("KRAKEN_FUTURES_API_SECRET", raising=False)
    storage.init()

    # Save local credentials and verify masking + file permissions
    st = config.save_kraken_credentials(
        spot_key="ABCDEFGHIJKLMNOPQRST",
        spot_secret=base64.b64encode(b"spot-secret").decode("ascii"),
    )
    assert st["spot_configured"] is True
    assert st["futures_configured"] is False
    assert st["spot_key_hint"] == "ABCD…QRST"
    assert "spot-secret" not in str(st)
    mode = stat.S_IMODE(os.stat(tmp_path / "kraken_keys.json").st_mode)
    assert mode == 0o600

    cleared = config.clear_kraken_credentials("all")
    assert cleared["any_configured"] is False

    # SQLite snapshot round-trip
    sid = storage.save_portfolio_snapshot("deep", {"total_value_eur": 1234.5, "analyzed_at": 100.0}, {"connected": True, "combined": {"total_value_eur": 1234.5}})
    assert sid > 0
    latest = storage.get_latest_portfolio_snapshot()
    assert latest is not None and latest["summary"]["total_value_eur"] == 1234.5

    # FastAPI endpoints & HTML default tab + Suggested Spot Dip Basket removal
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
    assert "Suggested Spot Dip Basket" not in r_crjs.text
    assert "Suggested Spot Basket" not in r_crjs.text

    r_pf_status = client.get("/api/portfolio/status")
    assert r_pf_status.status_code == 200
    assert "stage_order" in r_pf_status.json()
    assert r_pf_status.json()["has_snapshot"] is True

    r_pf = client.get("/api/portfolio")
    assert r_pf.status_code == 200
    assert r_pf.json()["connected"] is True

    # Delete endpoint & unconfigured analyze check
    assert client.delete("/api/portfolio/credentials/all").status_code == 200
    r_an = client.post("/api/portfolio/analyze")
    assert r_an.status_code == 400


def test_crash_dips_and_portfolio_manager_coherence():
    macro = {"diagnosis": {"severity_score": 55, "cash_reserve_pct": 0.25}, "vix": {"close": 29.0}}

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

    # 4. Oversold Spot Strong Buy (-32% vs 200-SMA) stays Healthy / HOLD & ADD rather than double-penalized.
    dip_spot_pos = {"asset": "CRM", "display": "CRMx", "asset_type": "xstock", "weight_pct": 14.0, "unrealized_pnl_pct": -8.0}
    dip_spot_an = {
        "score": 78.0, "tier": "strong_buy", "pillars": {"safety": 82.0, "technical": 58.0},
        "tech": {"rsi14": 31.0, "dd_52w": -36.0, "vs_sma200": -32.0}, "dip_backtest": {"win_20d": 0.64, "med_20d_pct": 7.5},
        "valuation_metrics": {"upside_mean_pct": 30.0}, "catalysts": {"has_structural_impairment": False, "red_flags": [], "bull_cues": []},
        "inst": {"is_leveraged": False}, "summary": {"sector": "Technology"}, "spot_plan": {"target": 260.0, "invalidation": 170.0, "tranches": [{"price": 200.0}, {"price": 190.0}, {"price": 180.0}]},
    }
    h_dip = pf_health.evaluate_spot_position(dip_spot_pos, dip_spot_an, macro, {"cash_pct": 25.0, "sector_weights": {"Technology": 20.0}})
    assert h_dip["health_status"] == "healthy"
    assert h_dip["health_score"] >= 74.0
    assert h_dip["action"] == "hold_add"
    assert h_dip["thesis_score"] == 78.0
