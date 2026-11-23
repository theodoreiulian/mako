"""Unit & integration tests for Kraken Pro Trade Execution, Risk Calculator & Trade Modal UI."""

from __future__ import annotations

import base64
import hashlib
import hmac
import inspect
from urllib.parse import parse_qs, urlencode

import numpy as np
import pytest
from fastapi.testclient import TestClient

from remora import config, storage
from remora import server as remora_server
from remora.config import Settings
from remora.crash import universe as crash_universe
from remora.net import FetchError
from remora.server import app
from remora.sources import kraken as kraken_fut
from remora.sources import kraken_account as ka
from remora.sources import kraken_trade as kt


# ---------------- 1. Futures Parameter Encoding & Signing ----------------

def test_encode_futures_params_and_sendorder_signature():
    raw = {
        "symbol": "PF_SOLUSD",
        "side": "sell",
        "orderType": "stp",
        "size": 1.25000,
        "stopPrice": 120.5,
        "reduceOnly": True,
        "limitPrice": None,
        "postOnly": False,
    }
    clean = kt.encode_futures_params(raw)
    assert clean["reduceOnly"] == "true"
    assert clean["postOnly"] == "false"
    assert clean["size"] == "1.25"
    assert "limitPrice" not in clean

    secret_bytes = b"futures-trade-secret-key-bytes!!"
    b64_secret = base64.b64encode(secret_bytes).decode("ascii")
    nonce = "1700000000555"
    authent = ka.sign_futures("/derivatives/api/v3/sendorder", clean, nonce, b64_secret)

    postdata = urlencode(clean)
    expected_sha = hashlib.sha256((postdata + nonce + "/api/v3/sendorder").encode("utf-8")).digest()
    expected_sig = base64.b64encode(hmac.new(secret_bytes, expected_sha, hashlib.sha512).digest()).decode("ascii")
    assert authent == expected_sig


# ---------------- 2. SL/TP Validation & Risk/Reward Impact Math ----------------

def test_validate_sl_tp_long_and_short():
    kt.validate_sl_tp("long", 100.0, 92.0, 118.0)
    kt.validate_sl_tp("short", 100.0, 108.0, 82.0)

    with pytest.raises(kt.KrakenTradeError, match="below current price"):
        kt.validate_sl_tp("long", 100.0, 101.0, 118.0)
    with pytest.raises(kt.KrakenTradeError, match="above current price"):
        kt.validate_sl_tp("long", 100.0, 92.0, 99.0)
    with pytest.raises(kt.KrakenTradeError, match="above current price"):
        kt.validate_sl_tp("short", 100.0, 99.0, 82.0)
    with pytest.raises(kt.KrakenTradeError, match="below current price"):
        kt.validate_sl_tp("short", 100.0, 108.0, 102.0)


def test_compute_order_impact_linear_inverse_spot_and_locked_profit():
    # Linear LONG with trailing SL above entry (locked-in gain)
    imp_lin = kt.compute_order_impact(
        venue="derivatives", symbol="PF_SOLUSD", side="long",
        qty=2.0, entry_price=100.0, mark_price=110.0,
        target_price=130.0, stop_price=105.0,
        margin_used_usd=40.0, account_equity_usd=400.0, eurusd=1.0, fee_rate=0.0,
    )
    assert imp_lin["take_profit"]["pnl_from_entry_eur"] == 60.0
    assert imp_lin["take_profit"]["pnl_from_mark_eur"] == 40.0
    assert imp_lin["take_profit"]["roe_pct"] == 150.0
    assert imp_lin["take_profit"]["account_pct"] == 15.0
    assert imp_lin["take_profit"]["is_locked_profit"] is False
    assert imp_lin["stop_loss"]["pnl_from_entry_eur"] == 10.0
    assert imp_lin["stop_loss"]["is_locked_profit"] is True
    assert imp_lin["rr_ratio"] == 4.0

    # Linear SHORT
    imp_sh = kt.compute_order_impact(
        venue="derivatives", symbol="PF_ETHUSD", side="short",
        qty=2.0, entry_price=100.0, mark_price=95.0,
        target_price=80.0, stop_price=105.0,
        margin_used_usd=40.0, account_equity_usd=400.0, eurusd=1.0, fee_rate=0.0,
    )
    assert imp_sh["take_profit"]["pnl_from_entry_eur"] == 40.0
    assert imp_sh["stop_loss"]["pnl_from_entry_eur"] == -10.0
    assert imp_sh["rr_ratio"] == 1.5  # (95-80)*2 / ((105-95)*2) = 30 / 20

    # Inverse contract PI_XBTUSD
    imp_inv = kt.compute_order_impact(
        venue="derivatives", symbol="PI_XBTUSD", side="long",
        qty=1000.0, entry_price=50000.0, mark_price=55000.0,
        target_price=62500.0, stop_price=48000.0,
        margin_used_usd=200.0, account_equity_usd=1000.0, eurusd=1.0, fee_rate=0.0, is_inverse=True,
    )
    # 1000 * (1/50000 - 1/62500) * 62500 = 250.0
    assert imp_inv["take_profit"]["pnl_from_entry_usd"] == pytest.approx(250.0, abs=0.01)
    assert imp_inv["stop_loss"]["pnl_from_entry_usd"] < 0

    # Spot position
    imp_sp = kt.compute_order_impact(
        venue="spot", symbol="NVDAx", side="long",
        qty=5.0, entry_price=100.0, mark_price=105.0,
        target_price=125.0, stop_price=90.0,
        margin_used_usd=500.0, account_equity_usd=1000.0, eurusd=1.0, fee_rate=0.0026,
    )
    assert imp_sp["take_profit"]["dist_from_mark_pct"] == pytest.approx(19.05, abs=0.02)
    assert imp_sp["take_profit"]["pnl_from_entry_eur"] > 120.0
    assert imp_sp["stop_loss"]["pnl_from_entry_eur"] < -50.0
    assert imp_sp["rr_ratio"] > 1.2


# ---------------- 3. Error Handling, Place-Before-Cancel & Spot xStock ----------------

@pytest.mark.asyncio
async def test_futures_send_order_rejections_and_permission_flags():
    b64_secret = base64.b64encode(b"secret-key-32-bytes-padding-1234").decode("ascii")

    class FakeFetcherReject:
        async def post_form(self, url, body, **kw):
            return {"result": "success", "sendStatus": {"status": "insufficientAvailableFunds"}}

    cl1 = kt.KrakenFuturesTradeClient(FakeFetcherReject(), "k", b64_secret)
    with pytest.raises(kt.KrakenTradeError, match="insufficientAvailableFunds"):
        await cl1.send_order(symbol="PF_SOLUSD", side="sell", order_type="stp", size=1.0, stop_price=120.0)

    class FakeFetcherAuth:
        async def post_form(self, url, body, **kw):
            return {"result": "error", "error": "authenticationError"}

    cl2 = kt.KrakenFuturesTradeClient(FakeFetcherAuth(), "k", b64_secret)
    with pytest.raises(kt.KrakenTradeError) as ei:
        await cl2.send_order(symbol="PF_SOLUSD", side="buy", order_type="mkt", size=1.0)
    assert ei.value.permission_error is True

    class FakeFetcher403:
        async def post_form(self, url, body, **kw):
            raise FetchError("HTTP 403 Forbidden")

    cl3 = kt.KrakenFuturesTradeClient(FakeFetcher403(), "k", b64_secret)
    with pytest.raises(kt.KrakenTradeError) as ei3:
        await cl3.send_order(symbol="PF_SOLUSD", side="buy", order_type="mkt", size=1.0)
    assert ei3.value.permission_error is True


@pytest.mark.asyncio
async def test_execute_deriv_protect_place_then_cancel_safety(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "protect_test.db")
    storage.init()

    async def fake_spec(f, symbol, region):
        return 0.01, 0.01

    monkeypatch.setattr(kt, "_get_perp_spec", fake_spec)

    calls: list[tuple[str, str]] = []

    class FakeFutClient:
        def __init__(self, f, k, s):
            pass

        async def send_order(self, **kw):
            calls.append(("send", kw["order_type"]))
            return {
                "status": "placed", "order_id": f"new-{kw['order_type']}",
                "symbol": kw["symbol"], "side": kw["side"],
                "order_type": kw["order_type"], "size": kw["size"],
            }

        async def cancel_order(self, oid, *, dry_run=False):
            calls.append(("cancel", oid))
            return {"status": "cancelled", "order_id": oid}

    monkeypatch.setattr(kt, "KrakenFuturesTradeClient", FakeFutClient)

    res = await kt.execute_deriv_protect(
        None,
        {"futures_key": "k", "futures_secret": "s"},
        Settings(),
        symbol="PF_SOLUSD",
        side="long",
        size=2.0,
        mark_price=140.0,
        stop_loss=125.0,
        take_profit=170.0,
        replace_existing=True,
        existing_orders=[
            {"order_id": "old-sl-1", "side": "sell", "order_type": "stp", "stop_price": 120.0, "reduce_only": True, "unfilled_size": 2.0},
            {"order_id": "old-tp-1", "side": "sell", "order_type": "take_profit", "stop_price": 165.0, "reduce_only": True, "unfilled_size": 2.0},
        ],
    )
    assert res["ok"] is True
    assert calls == [("send", "stp"), ("send", "take_profit"), ("cancel", "old-sl-1"), ("cancel", "old-tp-1")]
    logs = storage.list_orders(limit=10)
    assert len(logs) == 4

    # Failure during send_order MUST NOT cancel existing stop-loss
    calls.clear()

    class FailingFutClient(FakeFutClient):
        async def send_order(self, **kw):
            calls.append(("send_fail", kw["order_type"]))
            raise kt.KrakenTradeError("insufficient margin")

    monkeypatch.setattr(kt, "KrakenFuturesTradeClient", FailingFutClient)
    with pytest.raises(kt.KrakenTradeError):
        await kt.execute_deriv_protect(
            None,
            {"futures_key": "k", "futures_secret": "s"},
            Settings(),
            symbol="PF_SOLUSD",
            side="long",
            size=2.0,
            mark_price=140.0,
            stop_loss=125.0,
            replace_existing=True,
            existing_orders=[{"order_id": "old-sl-1", "side": "sell", "order_type": "stp", "stop_price": 120.0, "reduce_only": True}],
        )
    assert all(c[0] != "cancel" for c in calls)


@pytest.mark.asyncio
async def test_execute_spot_order_tokenized_asset_and_convert_only(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "spot_test.db")
    storage.init()
    b64_secret = base64.b64encode(b"spot-secret-key-bytes-1234567890").decode("ascii")
    captured_posts: list[dict[str, str]] = []

    class FakeSpotFetcher:
        async def post_form(self, url, body_str, **kw):
            parsed = {k: v[0] for k, v in parse_qs(body_str).items()}
            captured_posts.append(parsed)
            return {"error": [], "result": {"descr": {"order": "buy 1.25 NVDAxUSD @ limit 135.0"}, "txid": ["OSPOT-TX-1"]}}

    res = await kt.execute_spot_order(
        FakeSpotFetcher(),
        {"spot_key": "sk", "spot_secret": b64_secret},
        Settings(),
        pair="NVDAx/USD",
        asset_class="tokenized_asset",
        side="buy",
        order_type="limit",
        volume=1.25,
        price=135.0,
        dry_run=False,
    )
    assert res["ok"] is True
    assert res["orders"][0]["order_id"] == "OSPOT-TX-1"
    assert captured_posts[0]["pair"] == "NVDAx/USD"
    assert captured_posts[0]["asset_class"] == "tokenized_asset"
    assert captured_posts[0]["type"] == "buy"
    assert captured_posts[0]["ordertype"] == "limit"

    # Convert-only empty pair rejects cleanly
    with pytest.raises(kt.KrakenTradeError, match="Convert-only"):
        await kt.execute_spot_order(
            FakeSpotFetcher(),
            {"spot_key": "sk", "spot_secret": b64_secret},
            Settings(),
            pair="",
            asset_class="tokenized_asset",
            side="buy",
        )


def test_kraken_trade_no_withdrawals_and_account_stays_read_only():
    trade_src = inspect.getsource(kt).lower()
    for forbidden in ("/0/private/withdraw", "/0/private/deposit", "/withdrawal", "withdrawfunds", "wallettransfer", "transferfunds"):
        assert forbidden not in trade_src

    for cls in (kt.KrakenFuturesTradeClient, kt.KrakenSpotTradeClient):
        for attr in dir(cls):
            assert not any(tok in attr.lower() for tok in ("withdraw", "deposit", "transfer"))

    acct_src = inspect.getsource(ka).lower()
    for forbidden in ("/0/private/addorder", "/0/private/cancelorder", "sendorder", "editorder", "cancelorder"):
        assert forbidden not in acct_src


# ---------------- 4. End-to-End FastAPI Dry-Run Integration ----------------

def test_trade_api_endpoints_dry_run_and_ui_serving(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(config, "KRAKEN_KEYS_PATH", tmp_path / "kraken_keys.json")
    monkeypatch.setattr(storage, "DB_PATH", tmp_path / "api_trade.db")
    monkeypatch.delenv("KRAKEN_SPOT_API_KEY", raising=False)
    monkeypatch.delenv("KRAKEN_SPOT_API_SECRET", raising=False)
    monkeypatch.delenv("KRAKEN_FUTURES_API_KEY", raising=False)
    monkeypatch.delenv("KRAKEN_FUTURES_API_SECRET", raising=False)
    storage.init()

    # Stub external Kraken fetches
    stub_inst = [
        kraken_fut.Instrument(
            symbol="PF_SOLUSD", base="SOL", category="Crypto", asset_class="crypto",
            description="Solana Perpetual", name_hint="Solana", max_leverage=20.0,
            initial_margin=0.05, maint_margin=0.025, min_qty=0.01, tick_size=0.01,
            region_ok=True,
        ),
        kraken_fut.Instrument(
            symbol="PF_ETHUSD", base="ETH", category="Crypto", asset_class="crypto",
            description="Ethereum Perpetual", name_hint="Ethereum", max_leverage=20.0,
            initial_margin=0.05, maint_margin=0.025, min_qty=0.001, tick_size=0.1,
            region_ok=True,
        ),
    ]
    t_arr = np.array([1700000000 + i * 14400 for i in range(10)], dtype=float)
    c_arr = np.array([133.0 + i for i in range(10)], dtype=float)
    stub_candles = {"t": t_arr, "o": c_arr - 1.0, "h": c_arr + 2.0, "l": c_arr - 3.0, "c": c_arr, "v": np.full(10, 500.0)}
    stub_xstocks = [
        crash_universe.XStockInstrument(
            pair="NVDAx/USD", altname="NVDAxUSD", base="NVDAx", underlying="NVDA",
            nasdaq_symbol="NVDA", quote="USD", status="online", tradability="online_24_7",
            ordermin=0.01, tick_size=0.01, kraken_bid=134.9, kraken_ask=135.1,
            kraken_mid=135.0, kraken_spread_pct=0.15,
        ),
    ]

    async def fake_perps(f, region):
        return stub_inst, []

    async def fake_tickers(f):
        return {
            "PF_SOLUSD": {"markPrice": 140.0, "last": 140.0, "bid": 139.9, "ask": 140.1, "change24h": 2.1, "relativeFundingRate": 0.0001},
            "PF_ETHUSD": {"markPrice": 2400.0, "last": 2400.0, "bid": 2399.5, "ask": 2400.5, "change24h": -1.2, "relativeFundingRate": 0.0001},
        }

    async def fake_candles(f, sym, tf, count):
        return stub_candles

    async def fake_eurusd(f):
        return 1.08

    async def fake_xstocks(f):
        return stub_xstocks, {"NVDA": "NVDAx"}

    async def fake_spot_candles(f, symbol, pair, asset_class, tf, bars):
        return [[1700000000 + i * 86400, 130.0 + i, 132.0 + i, 129.0 + i, 131.0 + i, 1000.0, None, None, None] for i in range(10)]

    monkeypatch.setattr(kraken_fut, "get_perpetuals", fake_perps)
    monkeypatch.setattr(kraken_fut, "get_tickers", fake_tickers)
    monkeypatch.setattr(kraken_fut, "get_candles", fake_candles)
    monkeypatch.setattr(kraken_fut, "get_eurusd", fake_eurusd)
    monkeypatch.setattr(crash_universe, "fetch_kraken_xstocks", fake_xstocks)
    monkeypatch.setattr(remora_server, "_fetch_spot_candles", fake_spot_candles)

    # Seed portfolio snapshot with an unprotected perp and spot xStock
    pf_payload = {
        "connected": True,
        "combined": {"eurusd": 1.08, "total_value_eur": 1200.0},
        "spot": {
            "connected": True,
            "summary": {"total_value_eur": 800.0, "cash_value_eur": 300.0},
            "positions": [
                {
                    "asset": "NVDAX", "display": "NVDAx", "underlying": "NVDA", "xstock": "NVDAx",
                    "asset_type": "xstock", "pair": "NVDAx/USD", "qty": 2.0, "available_qty": 2.0,
                    "price_usd": 135.0, "avg_entry_usd": 130.0, "value_eur": 250.0, "value_usd": 270.0,
                    "open_orders": [],
                }
            ],
        },
        "derivatives": {
            "connected": True,
            "account": {"margin_equity_eur": 400.0, "available_margin_eur": 300.0},
            "positions": [
                {
                    "symbol": "PF_SOLUSD", "display": "SOL", "side": "long", "size": 2.0,
                    "entry_price": 130.0, "mark_price": 140.0, "leverage": 3.0,
                    "margin_used_usd": 93.3, "has_stop_loss": False, "stop_loss_price": None,
                    "take_profit_price": None, "open_orders": [],
                    "health": {"recommended_stop": 124.0, "recommended_target": 165.0},
                }
            ],
        },
    }
    storage.save_portfolio_snapshot("deep", {"total_value_eur": 1200.0}, pf_payload)

    client = TestClient(app)

    # Static assets
    assert client.get("/static/trade_modal.js").status_code == 200
    r_idx = client.get("/")
    assert r_idx.status_code == 200 and 'id="tradeModalHost"' in r_idx.text and 'id="remoraToasts"' in r_idx.text

    # Candles & Trade Context
    r_can = client.get("/api/trade/candles/derivatives/PF_SOLUSD?tf=4h&bars=10")
    assert r_can.status_code == 200 and len(r_can.json()["candles"]) == 10

    r_ctx = client.get("/api/trade/context/derivatives/PF_SOLUSD?tf=4h")
    assert r_ctx.status_code == 200
    d_ctx = r_ctx.json()
    assert d_ctx["symbol"] == "PF_SOLUSD"
    assert d_ctx["position"]["size"] == 2.0
    assert d_ctx["ticker"]["mark"] == 140.0

    r_sctx = client.get("/api/trade/context/spot/NVDA?tf=1d")
    assert r_sctx.status_code == 200
    assert r_sctx.json()["spec"]["pair"] == "NVDAx/USD"
    assert r_sctx.json()["spec"]["asset_class"] == "tokenized_asset"

    # Live execution without keys fails with 400
    r_live = client.post("/api/trade/deriv/protect", json={
        "symbol": "PF_SOLUSD", "side": "long", "size": 2.0, "mark_price": 140.0, "stop_loss": 124.0, "dry_run": False,
    })
    assert r_live.status_code == 400

    # Dry-run SL+TP protection & invalid SL side validation
    r_bad = client.post("/api/trade/deriv/protect", json={
        "symbol": "PF_SOLUSD", "side": "long", "size": 2.0, "mark_price": 140.0, "stop_loss": 150.0, "dry_run": True,
    })
    assert r_bad.status_code == 400

    r_prot = client.post("/api/trade/deriv/protect", json={
        "symbol": "PF_SOLUSD", "side": "long", "size": 2.0, "mark_price": 140.0,
        "stop_loss": 124.0, "take_profit": 165.0, "dry_run": True,
    })
    assert r_prot.status_code == 200
    assert r_prot.json()["ok"] is True and r_prot.json()["dry_run"] is True
    assert len(r_prot.json()["orders"]) == 2

    # Dry-run protect all missing stops
    r_all = client.post("/api/trade/deriv/protect-all-missing", json={"dry_run": True})
    assert r_all.status_code == 200 and r_all.json()["count"] == 1

    # Dry-run close & flip + new open
    r_cl = client.post("/api/trade/deriv/close", json={
        "symbol": "PF_SOLUSD", "side": "long", "size": 2.0, "portion_pct": 100, "flip": True, "dry_run": True,
    })
    assert r_cl.status_code == 200 and len(r_cl.json()["orders"]) == 2

    r_op = client.post("/api/trade/deriv/open", json={
        "symbol": "PF_ETHUSD", "side": "short", "size": 0.2, "leverage": 3.0,
        "stop_loss": 2550.0, "take_profit": 2100.0, "dry_run": True,
    })
    assert r_op.status_code == 200 and len(r_op.json()["orders"]) == 3

    # Spot protect & split validation & 3-tranche order
    r_sp_bad = client.post("/api/trade/spot/protect", json={
        "pair": "NVDAx/USD", "asset_class": "tokenized_asset", "qty": 2.0, "live_price": 135.0,
        "stop_loss": 120.0, "take_profit": 160.0, "sl_pct_split": 60, "tp_pct_split": 60, "dry_run": True,
    })
    assert r_sp_bad.status_code == 400

    r_sp_ok = client.post("/api/trade/spot/protect", json={
        "pair": "NVDAx/USD", "asset_class": "tokenized_asset", "qty": 2.0, "live_price": 135.0,
        "stop_loss": 120.0, "take_profit": 160.0, "sl_pct_split": 50, "tp_pct_split": 50, "dry_run": True,
    })
    assert r_sp_ok.status_code == 200 and len(r_sp_ok.json()["orders"]) == 2

    r_tr = client.post("/api/trade/spot/order", json={
        "pair": "NVDAx/USD", "asset_class": "tokenized_asset", "side": "buy", "order_type": "limit",
        "tranches": [
            {"label": "T1", "price": 134.0, "eur": 100.0},
            {"label": "T2", "price": 128.0, "eur": 80.0},
            {"label": "T3", "price": 122.0, "eur": 60.0},
        ],
        "dry_run": True,
    })
    assert r_tr.status_code == 200 and len(r_tr.json()["orders"]) == 3

    # Swap & Cancel & Order Log
    r_sw = client.post("/api/trade/swap", json={
        "venue": "derivatives",
        "close_spec": {"symbol": "PF_SOLUSD", "side": "long", "size": 2.0},
        "open_spec": {"symbol": "PF_ETHUSD", "side": "short", "size": 0.25, "leverage": 3.0, "stop_loss": 2550.0},
        "dry_run": True,
    })
    assert r_sw.status_code == 200 and r_sw.json()["close"]["ok"] and r_sw.json()["open"]["ok"]

    r_can_ord = client.post("/api/trade/cancel", json={"venue": "derivatives", "order_id": "dry-fut-1", "symbol": "PF_SOLUSD", "dry_run": True})
    assert r_can_ord.status_code == 200 and r_can_ord.json()["status"] == "dry_run_cancelled"

    r_log = client.get("/api/trade/orders?limit=50")
    assert r_log.status_code == 200
    assert len(r_log.json()["orders"]) >= 10


def test_no_emojis_in_web_ui():
    from pathlib import Path

    client = TestClient(app)
    r_ico = client.get("/static/icons.js")
    assert r_ico.status_code == 200 and "export function icon(" in r_ico.text

    web_dir = Path(__file__).resolve().parent.parent / "web"
    for fpath in sorted(web_dir.rglob("*")):
        if fpath.is_file() and fpath.suffix in (".js", ".html", ".css"):
            txt = fpath.read_text(encoding="utf-8")
            for ch in txt:
                cp = ord(ch)
                assert not (
                    0x2600 <= cp <= 0x27BF
                    or 0x1F000 <= cp <= 0x1FAFF
                    or cp == 0xFE0F
                    or ch in ("↕", "↻")
                ), f"Disallowed glyph {ch!r} (U+{cp:04X}) in {fpath}"
