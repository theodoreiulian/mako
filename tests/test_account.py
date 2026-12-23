"""Kraken Futures account reader: signing, read-only guarantee, payload."""

from __future__ import annotations

import base64
import hashlib
import hmac
import inspect

import pytest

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
