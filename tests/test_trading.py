"""Kraken Futures order client: encoding, signing, error handling."""

from __future__ import annotations

import base64
import hashlib
import hmac
import inspect
from urllib.parse import urlencode

import pytest

from remora.net import FetchError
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


# ---------------- 2. Error Handling ----------------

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


def test_kraken_trade_no_withdrawals_and_account_stays_read_only():
    trade_src = inspect.getsource(kt).lower()
    for forbidden in ("/0/private/withdraw", "/0/private/deposit", "/withdrawal", "withdrawfunds", "wallettransfer", "transferfunds"):
        assert forbidden not in trade_src

    for attr in dir(kt.KrakenFuturesTradeClient):
        assert not any(tok in attr.lower() for tok in ("withdraw", "deposit", "transfer"))

    # No Kraken Spot order path is left.
    assert not hasattr(kt, "KrakenSpotTradeClient")
    assert not hasattr(kt, "execute_spot_order") and not hasattr(kt, "execute_spot_protect")

    acct_src = inspect.getsource(ka).lower()
    for forbidden in ("/0/private/addorder", "/0/private/cancelorder", "sendorder", "editorder", "cancelorder"):
        assert forbidden not in acct_src


# ---------------- 3. Dashboard assets ----------------

def test_no_emojis_in_web_ui():
    from pathlib import Path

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
