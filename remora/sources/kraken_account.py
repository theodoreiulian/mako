"""Strictly READ-ONLY Kraken Pro (Spot + Derivatives/Futures) private REST client & portfolio builder.

Safety guarantee: this module implements ONLY read-only account, balance, position, order,
trade-history, and ledger endpoints. No order-creation, cancellation, transfer, or withdrawal
endpoint exists anywhere in this file.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import logging
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode

from ..crash import universe as crash_universe
from ..net import FetchError, Fetcher, safe
from . import kraken as kraken_fut

log = logging.getLogger("remora.kraken_account")

SPOT_BASE = "https://api.kraken.com"
FUT_BASE = "https://futures.kraken.com"

# Module-level locks serialize private requests per venue so nonces never race.
_spot_lock = asyncio.Lock()
_last_spot_nonce = 0

_fut_lock = asyncio.Lock()
_last_fut_nonce = 0

FIAT_CODES = {"EUR", "USD", "GBP", "CHF", "CAD", "AUD", "JPY", "PLN"}
STABLECOIN_CODES = {"USDC", "USDT", "DAI", "USDE", "PYUSD", "USDG", "RLUSD", "EURC", "USDS", "TUSD"}
GOLD_TOKENS = {"PAXG", "XAUT"}

LEGACY_ASSET_MAP = {
    "XXBT": "BTC",
    "XBT": "BTC",
    "XETH": "ETH",
    "ETH2": "ETH",
    "ZEUR": "EUR",
    "ZUSD": "USD",
    "ZGBP": "GBP",
    "ZCAD": "CAD",
    "ZJPY": "JPY",
    "ZAUD": "AUD",
    "ZCHF": "CHF",
    "XXDG": "DOGE",
    "XDG": "DOGE",
    "XXRP": "XRP",
    "XLTC": "LTC",
    "XXLM": "XLM",
    "XETC": "ETC",
    "XREP": "REP",
    "XXMR": "XMR",
    "XZEC": "ZEC",
    "XMLN": "MLN",
}

_KRAKEN_SUFFIXES = (".HOLD", ".T", ".S", ".F", ".M", ".B", ".P")


class KrakenAuthError(Exception):
    """Raised on invalid Kraken API credentials, bad signatures, or permission errors."""


def _f(val: Any, default: float = 0.0) -> float:
    try:
        v = float(val)
        return v if v == v else default
    except (TypeError, ValueError):
        return default


def _parse_iso_ts(val: str | None) -> float | None:
    if not val:
        return None
    try:
        return datetime.fromisoformat(val.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def sign_spot(uri_path: str, data: dict[str, Any], api_secret: str) -> tuple[str, str]:
    """Compute Kraken Spot API-Sign header & urlencoded POST body.

    Algorithm:
        postdata = urlencode(data)
        sha256_digest = SHA256(str(nonce) + postdata)
        API-Sign = Base64(HMAC-SHA512(uri_path + sha256_digest, Base64Decode(secret)))
    """
    if not api_secret or not api_secret.strip():
        raise KrakenAuthError("Missing Kraken Spot API secret")
    try:
        secret_bytes = base64.b64decode(api_secret.strip(), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise KrakenAuthError("Invalid Kraken Spot API secret (must be valid base64)") from exc

    payload = dict(data or {})
    nonce = str(payload.get("nonce") or "")
    postdata = urlencode(payload)
    sha256_hash = hashlib.sha256((nonce + postdata).encode("utf-8")).digest()
    hmac_msg = uri_path.encode("utf-8") + sha256_hash
    sig = hmac.new(secret_bytes, hmac_msg, hashlib.sha512).digest()
    return base64.b64encode(sig).decode("utf-8"), postdata


def sign_futures(endpoint_path: str, params: dict[str, Any] | None, nonce: str, api_secret: str) -> str:
    """Compute Kraken Futures Authent header.

    CRITICAL: Kraken Futures strips leading '/derivatives' before signing
    (e.g. '/derivatives/api/v3/accounts' signs as '/api/v3/accounts').
    Algorithm:
        message = postData + nonce + endpointPath
        Authent = Base64(HMAC-SHA512(SHA256(message), Base64Decode(secret)))
    """
    if not api_secret or not api_secret.strip():
        raise KrakenAuthError("Missing Kraken Futures API secret")
    try:
        secret_bytes = base64.b64decode(api_secret.strip(), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise KrakenAuthError("Invalid Kraken Futures API secret (must be valid base64)") from exc

    sign_path = endpoint_path[len("/derivatives") :] if endpoint_path.startswith("/derivatives") else endpoint_path
    post_data = urlencode(params) if params else ""
    message = (post_data + str(nonce) + sign_path).encode("utf-8")
    sha256_hash = hashlib.sha256(message).digest()
    sig = hmac.new(secret_bytes, sha256_hash, hashlib.sha512).digest()
    return base64.b64encode(sig).decode("utf-8")


def _next_spot_nonce() -> str:
    global _last_spot_nonce
    now_us = int(time.time() * 1_000_000)
    _last_spot_nonce = max(now_us, _last_spot_nonce + 1)
    return str(_last_spot_nonce)


def _next_fut_nonce() -> str:
    global _last_fut_nonce
    now_ms = int(time.time() * 1000)
    _last_fut_nonce = max(now_ms, _last_fut_nonce + 1)
    return str(_last_fut_nonce)


class KrakenSpotReadClient:
    """Read-only REST client for Kraken Spot / Pro (https://api.kraken.com)."""

    def __init__(self, fetcher: Fetcher, api_key: str, api_secret: str):
        self.f = fetcher
        self.api_key = (api_key or "").strip()
        self.api_secret = (api_secret or "").strip()

    async def _post_private(self, uri_path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.api_key or not self.api_secret:
            raise KrakenAuthError("Kraken Spot API key and secret are required")

        for attempt in range(2):
            async with _spot_lock:
                body = dict(params or {})
                body["nonce"] = _next_spot_nonce()
                sig, postdata = sign_spot(uri_path, body, self.api_secret)
                headers = {
                    "API-Key": self.api_key,
                    "API-Sign": sig,
                    "Content-Type": "application/x-www-form-urlencoded",
                    "User-Agent": "Remora Portfolio ReadOnly",
                }
                try:
                    js = await self.f.post_form(
                        f"{SPOT_BASE}{uri_path}",
                        postdata,
                        headers=headers,
                        retries=0,
                        timeout=20.0,
                    )
                except FetchError as exc:
                    msg = str(exc)
                    if "401" in msg or "403" in msg:
                        raise KrakenAuthError(f"Kraken Spot HTTP auth error: {msg}") from exc
                    if attempt == 0:
                        await asyncio.sleep(0.4)
                        continue
                    raise KrakenAuthError(f"Kraken Spot request failed: {msg}") from exc

            errs = (js or {}).get("error") or []
            if errs:
                joined = "; ".join(str(e) for e in errs)
                if "Invalid nonce" in joined and attempt == 0:
                    await asyncio.sleep(0.15)
                    continue
                raise KrakenAuthError(joined)
            return (js or {}).get("result") or {}

        raise KrakenAuthError("Kraken Spot request failed after nonce retry")

    async def get_balance_ex(self) -> dict[str, dict[str, Any]]:
        """POST /0/private/BalanceEx (fallback to Balance if unavailable)."""
        try:
            res = await self._post_private("/0/private/BalanceEx")
            out: dict[str, dict[str, Any]] = {}
            for k, v in res.items():
                if isinstance(v, dict):
                    out[k] = v
                else:
                    out[k] = {"balance": str(v), "hold_trade": "0"}
            return out
        except KrakenAuthError as exc:
            if "Unknown method" in str(exc):
                res = await self._post_private("/0/private/Balance")
                return {k: {"balance": str(v), "hold_trade": "0"} for k, v in res.items()}
            raise

    async def get_trade_balance(self, asset: str = "ZEUR") -> dict[str, Any]:
        """POST /0/private/TradeBalance."""
        return await self._post_private("/0/private/TradeBalance", {"asset": asset})

    async def get_open_orders(self) -> dict[str, Any]:
        """POST /0/private/OpenOrders."""
        res = await self._post_private("/0/private/OpenOrders", {"trades": "true"})
        return res.get("open") or {}

    async def get_open_positions(self) -> dict[str, Any]:
        """POST /0/private/OpenPositions (Spot Margin positions if any)."""
        return await self._post_private("/0/private/OpenPositions", {"docalcs": "true"})

    async def get_trades_history(self, max_pages: int = 4) -> dict[str, Any]:
        """POST /0/private/TradesHistory (up to 50 * max_pages recent trades)."""
        all_trades: dict[str, Any] = {}
        ofs = 0
        for _ in range(max_pages):
            res = await self._post_private("/0/private/TradesHistory", {"ofs": ofs})
            batch = res.get("trades") or {}
            if not batch:
                break
            all_trades.update(batch)
            total = int(res.get("count") or 0)
            ofs += len(batch)
            if len(batch) < 50 or (total and ofs >= total):
                break
        return all_trades

    async def get_ledgers(self, max_pages: int = 4) -> dict[str, Any]:
        """POST /0/private/Ledgers (captures Convert & earn flows)."""
        all_ledgers: dict[str, Any] = {}
        ofs = 0
        for _ in range(max_pages):
            res = await self._post_private("/0/private/Ledgers", {"ofs": ofs})
            batch = res.get("ledger") or {}
            if not batch:
                break
            all_ledgers.update(batch)
            total = int(res.get("count") or 0)
            ofs += len(batch)
            if len(batch) < 50 or (total and ofs >= total):
                break
        return all_ledgers

    async def test_connection(self) -> dict[str, Any]:
        """Verify read-only Spot connectivity and probe optional read permissions."""
        perms = {"query_funds": False, "open_orders": False, "trades_history": False, "ledgers": False}
        try:
            bals = await self.get_balance_ex()
            perms["query_funds"] = True
        except KrakenAuthError as exc:
            return {"ok": False, "permissions": perms, "error": str(exc)}

        for key, fn in (
            ("open_orders", self.get_open_orders),
            ("trades_history", lambda: self.get_trades_history(max_pages=1)),
            ("ledgers", lambda: self.get_ledgers(max_pages=1)),
        ):
            try:
                await fn()
                perms[key] = True
            except KrakenAuthError:
                perms[key] = False
        return {"ok": True, "permissions": perms, "asset_count": len(bals), "error": None}


class KrakenFuturesReadClient:
    """Read-only REST client for Kraken Derivatives / Futures (https://futures.kraken.com)."""

    def __init__(self, fetcher: Fetcher, api_key: str, api_secret: str):
        self.f = fetcher
        self.api_key = (api_key or "").strip()
        self.api_secret = (api_secret or "").strip()

    async def _get_private(self, endpoint_path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.api_key or not self.api_secret:
            raise KrakenAuthError("Kraken Futures API key and secret are required")

        for attempt in range(2):
            async with _fut_lock:
                nonce = _next_fut_nonce()
                authent = sign_futures(endpoint_path, params, nonce, self.api_secret)
                headers = {
                    "APIKey": self.api_key,
                    "Authent": authent,
                    "Nonce": nonce,
                    "User-Agent": "Remora Portfolio ReadOnly",
                }
                try:
                    js = await self.f.get_json(
                        f"{FUT_BASE}{endpoint_path}",
                        params=params,
                        headers=headers,
                        retries=0,
                        timeout=20.0,
                    )
                except FetchError as exc:
                    msg = str(exc)
                    if "401" in msg or "403" in msg:
                        raise KrakenAuthError(f"Kraken Futures auth error: {msg}") from exc
                    if attempt == 0:
                        await asyncio.sleep(0.4)
                        continue
                    raise KrakenAuthError(f"Kraken Futures request failed: {msg}") from exc

            if not isinstance(js, dict) or js.get("result") != "success":
                err = (js or {}).get("error") or (js or {}).get("errors") or "Kraken Futures API error"
                if "nonce" in str(err).lower() and attempt == 0:
                    await asyncio.sleep(0.15)
                    continue
                raise KrakenAuthError(str(err))
            return js

        raise KrakenAuthError("Kraken Futures request failed")

    async def get_accounts(self) -> dict[str, Any]:
        """GET /derivatives/api/v3/accounts."""
        res = await self._get_private("/derivatives/api/v3/accounts")
        return res.get("accounts") or {}

    async def get_open_positions(self) -> list[dict[str, Any]]:
        """GET /derivatives/api/v3/openpositions."""
        res = await self._get_private("/derivatives/api/v3/openpositions")
        return res.get("openPositions") or []

    async def get_open_orders(self) -> list[dict[str, Any]]:
        """GET /derivatives/api/v3/openorders."""
        res = await self._get_private("/derivatives/api/v3/openorders")
        return res.get("openOrders") or []

    async def get_fills(self) -> list[dict[str, Any]]:
        """GET /derivatives/api/v3/fills."""
        res = await self._get_private("/derivatives/api/v3/fills")
        return res.get("fills") or []

    async def test_connection(self) -> dict[str, Any]:
        """Verify read-only Kraken Futures connectivity."""
        try:
            accounts = await self.get_accounts()
            positions = await self.get_open_positions()
            return {
                "ok": True,
                "account_types": sorted(accounts.keys()),
                "open_positions_count": len(positions),
                "error": None,
            }
        except KrakenAuthError as exc:
            return {"ok": False, "account_types": [], "open_positions_count": 0, "error": str(exc)}


# ---------- Asset Normalization & Classification ----------

def _strip_kraken_suffixes(code: str) -> tuple[str, list[str]]:
    """Strip ONLY explicit trailing Kraken wallet/staking suffixes (preserving dots like BRK.Bx)."""
    cur = code.strip()
    suffixes: list[str] = []
    changed = True
    while changed:
        changed = False
        up = cur.upper()
        for suf in _KRAKEN_SUFFIXES:
            if up.endswith(suf) and len(cur) > len(suf):
                suffixes.append(cur[-len(suf) :])
                cur = cur[: -len(suf)]
                changed = True
                break
    return cur, suffixes


def normalize_spot_asset(
    raw_code: str,
    assets_meta: dict[str, dict] | None = None,
    xstocks_by_base: dict[str, dict] | None = None,
) -> dict[str, Any]:
    """Normalize a Kraken Spot balance asset code into canonical ticker, class, and xStock mapping."""
    assets_meta = assets_meta or {}
    xstocks_by_base = xstocks_by_base or {}
    xstocks_upper = {k.upper(): v for k, v in xstocks_by_base.items()}

    raw = (raw_code or "").strip()
    core, suffixes = _strip_kraken_suffixes(raw)
    suf_upper = [s.upper() for s in suffixes]
    is_staked = core.upper() == "ETH2" or any(s in (".S", ".F", ".M", ".B", ".P", ".HOLD") for s in suf_upper)
    is_tokenized_suffix = ".T" in suf_upper

    # Check if stripped core corresponds to a known Kraken xStock (e.g. NVDAx, BRK.Bx)
    x_entry = xstocks_by_base.get(core) or xstocks_upper.get(core.upper())
    meta = assets_meta.get(raw) or assets_meta.get(core) or {}
    aclass_meta = (meta.get("aclass") or "").lower()

    if x_entry or is_tokenized_suffix or aclass_meta == "tokenized_asset":
        xstock_base = (x_entry or {}).get("base") or core
        if not xstock_base.endswith("x") and xstock_base.upper().endswith("X") and len(xstock_base) > 1:
            xstock_base = xstock_base[:-1] + "x"
        underlying = (x_entry or {}).get("underlying") or crash_universe.xstock_to_underlying(xstock_base)
        return {
            "raw": raw,
            "canonical": xstock_base,
            "display": underlying,
            "underlying": underlying,
            "xstock": xstock_base,
            "asset_type": "xstock",
            "is_staked": is_staked,
            "suffixes": suffixes,
        }

    # Standard crypto / fiat / stablecoin / gold token resolution
    up = core.upper()
    if up in LEGACY_ASSET_MAP:
        canon = LEGACY_ASSET_MAP[up]
    else:
        alt = (meta.get("altname") or "").strip().upper()
        canon = LEGACY_ASSET_MAP.get(alt, alt or up)

    if canon in FIAT_CODES:
        atype = "fiat"
    elif canon in STABLECOIN_CODES:
        atype = "stablecoin"
    elif canon in GOLD_TOKENS:
        atype = "commodity"
    else:
        atype = "crypto"

    return {
        "raw": raw,
        "canonical": canon,
        "display": canon,
        "underlying": canon,
        "xstock": None,
        "asset_type": atype,
        "is_staked": is_staked,
        "suffixes": suffixes,
    }


def _quote_to_usd_rate(
    quote_canon: str,
    eurusd: float,
    prices_usd: dict[str, float] | None = None,
) -> float | None:
    q = quote_canon.upper()
    if q in ("USD", "ZUSD", "USDC", "USDT", "USDG", "PYUSD", "DAI", "USDS"):
        return 1.0
    if q in ("EUR", "ZEUR", "EURC"):
        return eurusd
    if prices_usd and q in prices_usd and prices_usd[q] > 0:
        return prices_usd[q]
    return None


def _build_pair_lookup(pairs_meta: dict[str, dict]) -> dict[str, dict]:
    idx: dict[str, dict] = {}
    for pk, info in (pairs_meta or {}).items():
        if not isinstance(info, dict):
            continue
        idx[pk] = info
        idx[pk.upper()] = info
        for k in ("altname", "wsname"):
            v = info.get(k)
            if v:
                idx[v] = info
                idx[v.upper()] = info
                idx[v.replace("/", "").upper()] = info
    return idx


def compute_spot_cost_basis(
    trades: dict[str, dict],
    ledgers: dict[str, dict],
    assets_meta: dict[str, dict],
    pairs_meta: dict[str, dict],
    xstocks_by_base: dict[str, dict],
    eurusd: float,
    prices_usd: dict[str, float] | None = None,
) -> dict[str, dict[str, Any]]:
    """Compute weighted-average USD cost basis per canonical asset from TradesHistory + Ledgers."""
    pair_idx = _build_pair_lookup(pairs_meta)
    lots: dict[str, dict[str, Any]] = {}

    def apply_buy(canon: str, vol: float, cost_usd: float, ts: float):
        if vol <= 0 or cost_usd <= 0:
            return
        st = lots.setdefault(canon, {"qty": 0.0, "cost_usd": 0.0, "first_ts": ts})
        st["qty"] += vol
        st["cost_usd"] += cost_usd
        if st["first_ts"] is None or ts < st["first_ts"]:
            st["first_ts"] = ts

    def apply_sell(canon: str, vol: float):
        st = lots.get(canon)
        if not st or st["qty"] <= 0 or vol <= 0:
            return
        frac = min(1.0, vol / st["qty"])
        st["cost_usd"] *= 1.0 - frac
        st["qty"] = max(0.0, st["qty"] - vol)
        if st["qty"] <= 1e-10:
            st["qty"] = 0.0
            st["cost_usd"] = 0.0
            st["first_ts"] = None

    # 1. Replay TradesHistory chronologically (excluding leveraged margin trades)
    ordered_trades = sorted((trades or {}).values(), key=lambda t: _f(t.get("time")))
    for tr in ordered_trades:
        if _f(tr.get("margin")) > 0:
            continue
        pair_key = str(tr.get("pair") or "")
        pinfo = pair_idx.get(pair_key) or pair_idx.get(pair_key.upper())
        if not pinfo:
            continue
        base_raw = pinfo.get("base") or ""
        quote_raw = pinfo.get("quote") or ""
        base_n = normalize_spot_asset(base_raw, assets_meta, xstocks_by_base)
        quote_n = normalize_spot_asset(quote_raw, assets_meta, xstocks_by_base)
        q_rate = _quote_to_usd_rate(quote_n["canonical"], eurusd, prices_usd)
        if not q_rate:
            continue

        vol = _f(tr.get("vol"))
        cost = _f(tr.get("cost"))
        fee = _f(tr.get("fee"))
        ts = _f(tr.get("time"))
        side = (tr.get("type") or "").lower()
        if side == "buy":
            apply_buy(base_n["canonical"], vol, (cost + fee) * q_rate, ts)
        elif side == "sell":
            apply_sell(base_n["canonical"], vol)

    # 2. Supplement assets missing from TradesHistory using paired Kraken Convert Ledgers
    by_ref: dict[str, list[dict]] = {}
    for lid, row in (ledgers or {}).items():
        if not isinstance(row, dict):
            continue
        ltype = (row.get("type") or "").lower()
        if ltype not in ("trade", "spend", "receive", "conversion"):
            continue
        ref = row.get("refid")
        if ref:
            by_ref.setdefault(str(ref), []).append(row)

    # Sort refids chronologically by first entry timestamp
    ref_groups = sorted(by_ref.values(), key=lambda grp: min(_f(r.get("time")) for r in grp))
    assets_from_trades = {k for k, v in lots.items() if v["qty"] > 1e-10}
    for grp in ref_groups:
        spends = [r for r in grp if _f(r.get("amount")) < 0]
        recvs = [r for r in grp if _f(r.get("amount")) > 0]
        if len(spends) != 1 or len(recvs) != 1:
            continue
        sp, rc = spends[0], recvs[0]
        sp_n = normalize_spot_asset(str(sp.get("asset") or ""), assets_meta, xstocks_by_base)
        rc_n = normalize_spot_asset(str(rc.get("asset") or ""), assets_meta, xstocks_by_base)
        rc_canon = rc_n["canonical"]
        if rc_canon in assets_from_trades:
            continue
        sp_rate = _quote_to_usd_rate(sp_n["canonical"], eurusd, prices_usd)
        if not sp_rate:
            continue
        spent_usd = (abs(_f(sp.get("amount"))) + _f(sp.get("fee"))) * sp_rate
        recv_vol = _f(rc.get("amount"))
        ts = _f(rc.get("time")) or _f(sp.get("time"))
        if spent_usd > 0 and recv_vol > 0:
            apply_buy(rc_canon, recv_vol, spent_usd, ts)

    out: dict[str, dict[str, Any]] = {}
    for canon, st in lots.items():
        if st["qty"] > 1e-10 and st["cost_usd"] > 0:
            out[canon] = {
                "avg_entry_usd": st["cost_usd"] / st["qty"],
                "total_qty_tracked": st["qty"],
                "first_buy_ts": st["first_ts"],
            }
    return out


# ---------- Spot & Derivatives Live Portfolio Builders ----------

def _find_spot_pair(
    asset_codes: list[str],
    pairs_meta: dict[str, dict],
) -> tuple[str | None, str | None, str]:
    """Find best public Kraken USD/USDC/USDT/EUR pair key for a standard spot asset."""
    code_set = {c.upper() for c in asset_codes if c}
    best: tuple[int, str, str, str] | None = None
    quote_prio = {"ZUSD": 0, "USD": 1, "USDT": 2, "USDC": 3, "ZEUR": 4, "EUR": 5}
    for pkey, info in (pairs_meta or {}).items():
        if ".d" in pkey:
            continue
        b = (info.get("base") or "").upper()
        q = (info.get("quote") or "").upper()
        if b in code_set and q in quote_prio:
            rank = quote_prio[q]
            if best is None or rank < best[0]:
                best = (rank, pkey, info.get("altname") or pkey, q)
    if best:
        return best[1], best[2], best[3]
    return None, None, "USD"


def build_spot_portfolio_payload(
    *,
    raw_balances: dict[str, dict],
    trade_balance: dict[str, Any],
    open_orders: dict[str, Any],
    open_margin_positions: dict[str, Any],
    trades_history: dict[str, Any],
    ledgers: dict[str, Any],
    assets_meta: dict[str, dict],
    pairs_meta: dict[str, dict],
    spot_tickers: dict[str, dict],
    xstocks_list: list[crash_universe.XStockInstrument],
    convert_catalog: dict[str, dict],
    eurusd: float,
    permissions: dict[str, bool] | None = None,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    """Normalize, merge, value, and attach cost basis to Kraken Spot balances (pure function)."""
    now = time.time()
    xstocks_by_base: dict[str, dict] = {}
    for x in xstocks_list:
        xd = x.to_dict() if hasattr(x, "to_dict") else dict(x)
        xstocks_by_base[xd["base"]] = xd
    for u, ce in (convert_catalog or {}).items():
        b = ce.get("base")
        if b and b not in xstocks_by_base:
            xstocks_by_base[b] = dict(ce)

    # Merge rows sharing canonical asset (e.g. BTC spot + BTC.S staked + BTC.HOLD)
    merged: dict[str, dict[str, Any]] = {}
    for raw_code, bal_obj in (raw_balances or {}).items():
        total_q = _f(bal_obj.get("balance")) + _f(bal_obj.get("credit")) - _f(bal_obj.get("credit_used"))
        hold_q = _f(bal_obj.get("hold_trade")) + _f(bal_obj.get("hold"))
        if abs(total_q) <= 1e-12 and abs(hold_q) <= 1e-12:
            continue
        info = normalize_spot_asset(raw_code, assets_meta, xstocks_by_base)
        canon = info["canonical"]
        m = merged.setdefault(
            canon,
            {
                "asset": canon,
                "display": info["display"],
                "underlying": info["underlying"],
                "xstock": info["xstock"],
                "asset_type": info["asset_type"],
                "raw_codes": [],
                "qty": 0.0,
                "spot_qty": 0.0,
                "staked_qty": 0.0,
                "hold_qty": 0.0,
            },
        )
        m["raw_codes"].append(raw_code)
        m["qty"] += max(0.0, total_q)
        if info["is_staked"]:
            m["staked_qty"] += max(0.0, total_q)
        else:
            m["spot_qty"] += max(0.0, total_q)
        m["hold_qty"] += max(0.0, hold_q)

    # Resolve live USD prices for every merged canonical asset
    prices_usd: dict[str, float] = {"USD": 1.0, "USDC": 1.0, "USDT": 1.0, "DAI": 1.0, "PYUSD": 1.0, "USDG": 1.0, "RLUSD": 1.0, "EUR": eurusd, "EURC": eurusd}
    pair_by_canon: dict[str, dict[str, Any]] = {}

    for canon, m in merged.items():
        atype = m["asset_type"]
        if atype == "fiat":
            if canon == "USD":
                prices_usd[canon] = 1.0
            elif canon == "EUR":
                prices_usd[canon] = eurusd
            else:
                pk, alt, q_raw = _find_spot_pair([canon, f"Z{canon}"], pairs_meta)
                tk = (spot_tickers.get(pk or "") or spot_tickers.get(alt or "")) if (pk or alt) else None
                px = _f((tk or {}).get("c", [None])[0])
                if px > 0:
                    q_norm = normalize_spot_asset(q_raw, assets_meta, xstocks_by_base)["canonical"]
                    q_rate = _quote_to_usd_rate(q_norm, eurusd, prices_usd) or 1.0
                    prices_usd[canon] = px * q_rate
        elif atype == "xstock":
            x_entry = xstocks_by_base.get(m["xstock"] or canon) or {}
            px = _f(x_entry.get("kraken_mid") or x_entry.get("kraken_last"))
            if px > 0:
                prices_usd[canon] = px
            pair_by_canon[canon] = {
                "pair": x_entry.get("pair") or "",
                "tradability": x_entry.get("tradability") or "convert_only",
                "spread_pct": x_entry.get("kraken_spread_pct"),
            }
        elif canon in prices_usd:
            pass
        else:
            # Standard crypto or commodity token
            cands = [canon, f"X{canon}", f"XX{canon}"]
            if canon == "BTC":
                cands = ["XXBT", "XBT", "BTC"]
            elif canon == "DOGE":
                cands = ["XXDG", "XDG", "DOGE"]
            pk, alt, q_raw = _find_spot_pair(cands + m["raw_codes"], pairs_meta)
            tk = (spot_tickers.get(pk or "") or spot_tickers.get(alt or "")) if (pk or alt) else None
            if tk:
                ask = _f((tk.get("a") or [None])[0])
                bid = _f((tk.get("b") or [None])[0])
                last = _f((tk.get("c") or [None])[0])
                open_p = _f(tk.get("o"))
                mid = (ask + bid) / 2.0 if (ask > 0 and bid > 0) else last
                q_norm = normalize_spot_asset(q_raw, assets_meta, xstocks_by_base)["canonical"]
                q_rate = _quote_to_usd_rate(q_norm, eurusd, prices_usd) or 1.0
                if mid > 0:
                    prices_usd[canon] = mid * q_rate
                chg24 = round((mid / open_p - 1.0) * 100.0, 2) if (open_p > 0 and mid > 0) else None
                pair_by_canon[canon] = {
                    "pair": (pairs_meta.get(pk or "") or {}).get("wsname") or alt or pk or "",
                    "chg_24h_pct": chg24,
                }

    # Compute weighted-average cost basis from TradesHistory & Convert Ledgers
    cost_basis = compute_spot_cost_basis(
        trades_history,
        ledgers,
        assets_meta,
        pairs_meta,
        xstocks_by_base,
        eurusd,
        prices_usd=prices_usd,
    )

    # Index open orders by canonical asset
    orders_by_canon: dict[str, list[dict]] = {}
    for oid, o in (open_orders or {}).items():
        descr = o.get("descr") or {}
        pair_s = str(descr.get("pair") or "")
        # Resolve base from pair string
        base_canon = None
        for pkey, pinfo in (pairs_meta or {}).items():
            if pair_s in (pkey, pinfo.get("altname"), pinfo.get("wsname"), (pinfo.get("wsname") or "").replace("/", "")):
                base_canon = normalize_spot_asset(pinfo.get("base") or "", assets_meta, xstocks_by_base)["canonical"]
                break
        if not base_canon and pair_s:
            for c_key in merged:
                if pair_s.upper().startswith(c_key.upper()):
                    base_canon = c_key
                    break
        if base_canon:
            orders_by_canon.setdefault(base_canon, []).append({
                "order_id": oid,
                "pair": pair_s,
                "side": descr.get("type"),
                "order_type": descr.get("ordertype"),
                "price": _f(descr.get("price")) or None,
                "price2": _f(descr.get("price2")) or None,
                "vol": _f(o.get("vol")) - _f(o.get("vol_exec")),
                "status": o.get("status"),
            })

    positions: list[dict[str, Any]] = []
    dust_positions: list[dict[str, Any]] = []
    total_value_usd = 0.0
    cash_value_usd = 0.0
    invested_value_usd = 0.0
    total_cost_usd = 0.0
    total_pnl_usd = 0.0

    for canon, m in merged.items():
        qty = m["qty"]
        px_usd = prices_usd.get(canon)
        val_usd = round(qty * px_usd, 2) if (px_usd is not None and px_usd >= 0) else 0.0
        val_eur = round(val_usd / eurusd, 2) if eurusd > 0 else 0.0
        avail_qty = max(0.0, qty - m["hold_qty"])

        cb = cost_basis.get(canon)
        avg_entry = cb["avg_entry_usd"] if cb else None
        tracked_qty = cb["total_qty_tracked"] if cb else 0.0
        first_ts = cb["first_buy_ts"] if cb else None
        holding_days = round((now - first_ts) / 86400.0, 1) if first_ts else None

        is_cash = m["asset_type"] in ("fiat", "stablecoin")
        pnl_usd = pnl_eur = pnl_pct = None
        cost_basis_partial = False
        if not is_cash and avg_entry and avg_entry > 0 and px_usd and px_usd > 0:
            pnl_usd = round((px_usd - avg_entry) * qty, 2)
            pnl_eur = round(pnl_usd / eurusd, 2)
            pnl_pct = round((px_usd / avg_entry - 1.0) * 100.0, 2)
            cost_basis_partial = abs(tracked_qty - qty) / max(qty, 1e-9) > 0.15
            total_cost_usd += avg_entry * qty
            total_pnl_usd += pnl_usd

        pmeta = pair_by_canon.get(canon) or {}
        rec = {
            "venue": "spot",
            "asset": canon,
            "display": m["display"],
            "underlying": m["underlying"],
            "xstock": m["xstock"],
            "asset_type": m["asset_type"],
            "raw_codes": m["raw_codes"],
            "pair": pmeta.get("pair") or "",
            "tradability": pmeta.get("tradability"),
            "qty": round(qty, 8),
            "spot_qty": round(m["spot_qty"], 8),
            "staked_qty": round(m["staked_qty"], 8),
            "hold_qty": round(m["hold_qty"], 8),
            "available_qty": round(avail_qty, 8),
            "price_usd": round(px_usd, 6) if px_usd is not None else None,
            "price_eur": round(px_usd / eurusd, 6) if px_usd is not None else None,
            "value_usd": val_usd,
            "value_eur": val_eur,
            "weight_pct": 0.0,
            "avg_entry_usd": round(avg_entry, 6) if avg_entry else None,
            "cost_basis_partial": cost_basis_partial,
            "unrealized_pnl_usd": pnl_usd,
            "unrealized_pnl_eur": pnl_eur,
            "unrealized_pnl_pct": pnl_pct,
            "holding_days": holding_days,
            "chg_24h_pct": pmeta.get("chg_24h_pct"),
            "open_orders": orders_by_canon.get(canon) or [],
        }

        total_value_usd += val_usd
        if is_cash:
            cash_value_usd += val_usd
        else:
            invested_value_usd += val_usd

        if val_eur < 1.0 and not rec["open_orders"]:
            dust_positions.append(rec)
        else:
            positions.append(rec)

    for p in positions + dust_positions:
        p["weight_pct"] = round(p["value_usd"] / total_value_usd * 100.0, 1) if total_value_usd > 0 else 0.0

    positions.sort(key=lambda x: (1 if x["asset_type"] in ("fiat", "stablecoin") else 0, -x["value_usd"]))
    dust_positions.sort(key=lambda x: -x["value_usd"])

    # Spot Margin leveraged positions (if any)
    spot_margin_list = []
    for pid, mp in (open_margin_positions or {}).items():
        if not isinstance(mp, dict):
            continue
        spot_margin_list.append({
            "pos_id": pid,
            "pair": mp.get("pair"),
            "side": "long" if mp.get("type") == "buy" else "short",
            "vol": _f(mp.get("vol")) - _f(mp.get("vol_closed")),
            "cost": _f(mp.get("cost")),
            "margin": _f(mp.get("margin")),
            "value": _f(mp.get("value")),
            "net_pnl": _f(mp.get("net")),
            "time": _f(mp.get("time")),
        })

    total_value_eur = round(total_value_usd / eurusd, 2) if eurusd > 0 else 0.0
    cash_eur = round(cash_value_usd / eurusd, 2) if eurusd > 0 else 0.0
    invested_eur = round(invested_value_usd / eurusd, 2) if eurusd > 0 else 0.0
    total_pnl_eur = round(total_pnl_usd / eurusd, 2) if eurusd > 0 else 0.0

    return {
        "connected": True,
        "summary": {
            "total_value_usd": round(total_value_usd, 2),
            "total_value_eur": total_value_eur,
            "invested_value_usd": round(invested_value_usd, 2),
            "invested_value_eur": invested_eur,
            "cash_value_usd": round(cash_value_usd, 2),
            "cash_value_eur": cash_eur,
            "cash_pct": round(cash_value_usd / total_value_usd * 100.0, 1) if total_value_usd > 0 else 0.0,
            "unrealized_pnl_usd": round(total_pnl_usd, 2),
            "unrealized_pnl_eur": total_pnl_eur,
            "unrealized_pnl_pct": round(total_pnl_usd / total_cost_usd * 100.0, 2) if total_cost_usd > 0 else None,
            "position_count": len([p for p in positions if p["asset_type"] not in ("fiat", "stablecoin")]),
            "xstock_count": len([p for p in positions if p["asset_type"] == "xstock"]),
            "crypto_count": len([p for p in positions if p["asset_type"] in ("crypto", "commodity")]),
            "dust_count": len(dust_positions),
            "open_orders_count": len(open_orders or {}),
            "spot_margin_count": len(spot_margin_list),
            "trade_balance_eur": round(_f((trade_balance or {}).get("eb")), 2) if trade_balance else None,
        },
        "positions": positions,
        "dust_positions": dust_positions,
        "spot_margin_positions": spot_margin_list,
        "permissions": permissions or {},
        "warnings": warnings or [],
    }


def build_derivatives_portfolio_payload(
    *,
    accounts: dict[str, Any],
    open_positions: list[dict[str, Any]],
    open_orders: list[dict[str, Any]],
    fills: list[dict[str, Any]],
    instruments: list[kraken_fut.Instrument],
    tickers: dict[str, dict],
    eurusd: float,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    """Normalize and enrich Kraken Futures account margin & open positions (pure function)."""
    now = time.time()
    inst_map = {i.symbol.upper(): i for i in instruments}
    tk_map = {k.upper(): v for k, v in (tickers or {}).items()}

    # Parse flex (Multi-Collateral) or aggregate legacy margin/cash accounts
    flex = (accounts or {}).get("flex")
    collateral_currencies: list[dict[str, Any]] = []
    if isinstance(flex, dict):
        portfolio_val_usd = _f(flex.get("portfolioValue") or flex.get("balanceValue"))
        margin_eq_usd = _f(flex.get("marginEquity") or portfolio_val_usd)
        init_margin_usd = _f(flex.get("initialMarginWithOrders") or flex.get("initialMargin"))
        maint_margin_usd = _f(flex.get("maintenanceMargin"))
        avail_margin_usd = _f(flex.get("availableMargin"))
        acct_pnl_usd = _f(flex.get("pnl"))
        acct_ufund_usd = _f(flex.get("unrealizedFunding"))
        for cur, cd in (flex.get("currencies") or {}).items():
            if not isinstance(cd, dict):
                continue
            q = _f(cd.get("quantity"))
            v = _f(cd.get("value") or cd.get("collateral"))
            if q > 0 or v > 0:
                collateral_currencies.append({
                    "currency": cur,
                    "quantity": round(q, 6),
                    "value_usd": round(v, 2),
                    "value_eur": round(v / eurusd, 2),
                    "collateral_usd": round(_f(cd.get("collateral") or v), 2),
                    "available": round(_f(cd.get("available")), 6),
                })
    else:
        portfolio_val_usd = margin_eq_usd = init_margin_usd = maint_margin_usd = avail_margin_usd = acct_pnl_usd = acct_ufund_usd = 0.0
        for acc_name, acc in (accounts or {}).items():
            if not isinstance(acc, dict):
                continue
            aux = acc.get("auxiliary") or {}
            balances = acc.get("balances") or {}
            pv = _f(aux.get("pv") or acc.get("portfolioValue"))
            if pv <= 0 and "usd" in balances:
                pv = _f(balances.get("usd"))
            portfolio_val_usd += pv
            margin_eq_usd += _f(acc.get("marginEquity") or pv)
            init_margin_usd += _f(acc.get("initialMargin") or aux.get("im"))
            maint_margin_usd += _f(acc.get("maintenanceMargin") or aux.get("mm"))
            avail_margin_usd += _f(acc.get("availableMargin") or aux.get("af"))
            acct_pnl_usd += _f(aux.get("pnl") or acc.get("pnl"))

    # Group open orders by symbol
    orders_by_sym: dict[str, list[dict[str, Any]]] = {}
    for o in open_orders or []:
        if not isinstance(o, dict):
            continue
        sym = str(o.get("symbol") or "").upper()
        if not sym:
            continue
        orders_by_sym.setdefault(sym, []).append({
            "order_id": o.get("order_id"),
            "symbol": sym,
            "side": (o.get("side") or "").lower(),
            "order_type": (o.get("orderType") or "").lower(),
            "limit_price": _f(o.get("limitPrice")) or None,
            "stop_price": _f(o.get("stopPrice")) or None,
            "unfilled_size": _f(o.get("unfilledSize") or o.get("qty")),
            "reduce_only": bool(o.get("reduceOnly")),
        })

    positions: list[dict[str, Any]] = []
    long_notional_usd = 0.0
    short_notional_usd = 0.0
    total_pos_pnl_usd = 0.0
    total_daily_funding_usd = 0.0
    unprotected_count = 0

    for raw_pos in open_positions or []:
        if not isinstance(raw_pos, dict):
            continue
        sym = str(raw_pos.get("symbol") or "").upper()
        side = str(raw_pos.get("side") or "long").lower()
        sgn = 1 if side == "long" else -1
        size = abs(_f(raw_pos.get("size")))
        entry = _f(raw_pos.get("price"))
        if not sym or size <= 0:
            continue

        inst = inst_map.get(sym)
        tk = tk_map.get(sym) or {}
        bid, ask = _f(tk.get("bid")), _f(tk.get("ask"))
        mid = (bid + ask) / 2.0 if (bid > 0 and ask > 0) else 0.0
        mark = _f(tk.get("markPrice") or tk.get("last")) or mid or entry
        index_px = _f(tk.get("indexPrice")) or mark

        is_inverse = sym.startswith(("PI_", "FI_"))
        if is_inverse:
            notional_usd = size
            entry_notional_usd = size
            raw_pnl = raw_pos.get("unrealizedPnl")
            pnl_cur = (raw_pos.get("pnlCurrency") or "").upper()
            if raw_pnl is not None:
                u_pnl_usd = _f(raw_pnl) * (mark if pnl_cur not in ("", "USD") else 1.0)
            elif entry > 0 and mark > 0:
                u_pnl_usd = size * (1.0 / entry - 1.0 / mark) * mark * sgn
            else:
                u_pnl_usd = 0.0
            raw_uf = raw_pos.get("unrealizedFunding")
            u_fund_usd = _f(raw_uf) * (mark if pnl_cur not in ("", "USD") else 1.0) if raw_uf is not None else 0.0
        else:
            notional_usd = size * mark
            entry_notional_usd = size * entry
            if raw_pos.get("unrealizedPnl") is not None:
                u_pnl_usd = _f(raw_pos.get("unrealizedPnl"))
            elif entry > 0 and mark > 0:
                u_pnl_usd = (mark - entry) * size * sgn
            else:
                u_pnl_usd = 0.0
            u_fund_usd = _f(raw_pos.get("unrealizedFunding"))

        max_fixed = raw_pos.get("maxFixedLeverage")
        if max_fixed is not None and _f(max_fixed) > 0:
            margin_mode = "isolated"
            leverage = round(_f(max_fixed), 2)
            margin_used_usd = notional_usd / leverage if leverage > 0 else notional_usd
            mm = inst.maint_margin if inst else 0.05
            liq_dist = max(0.005, 1.0 / leverage - mm)
            est_liq = entry * (1.0 - sgn * liq_dist) if entry > 0 else mark * (1.0 - sgn * liq_dist)
            dist_to_liq_pct = max(0.0, sgn * (mark - est_liq) / mark * 100.0) if mark > 0 else 0.0
        else:
            margin_mode = "cross"
            im_rate = inst.initial_margin if inst else 0.1
            margin_used_usd = notional_usd * im_rate
            leverage = round(notional_usd / max(1.0, margin_eq_usd), 2) if margin_eq_usd > 0 else round(1.0 / im_rate, 2)
            cushion_usd = max(0.0, margin_eq_usd - maint_margin_usd)
            dist_to_liq_pct = min(95.0, cushion_usd / max(1.0, notional_usd) * 100.0) if notional_usd > 0 else 95.0
            est_liq = mark * (1.0 - sgn * dist_to_liq_pct / 100.0) if mark > 0 else 0.0

        price_chg_pct = ((mark / entry - 1.0) * 100.0 * sgn) if (entry > 0 and mark > 0) else 0.0
        roe_pct = (u_pnl_usd / margin_used_usd * 100.0) if margin_used_usd > 0 else 0.0

        funding_hourly = _f(tk.get("relativeFundingRate")) if tk.get("relativeFundingRate") is not None else None
        funding_8h_pct = round(funding_hourly * 8 * 100, 4) if funding_hourly is not None else None
        funding_apr_pct = round(funding_hourly * 24 * 365 * 100, 1) if funding_hourly is not None else None
        daily_fund_usd = (-sgn * funding_hourly * 24 * notional_usd) if funding_hourly is not None else 0.0

        fill_ts = _parse_iso_ts(raw_pos.get("fillTime"))
        hold_hours = round((now - fill_ts) / 3600.0, 1) if fill_ts else None

        # Match protective stop-loss & take-profit orders
        sym_orders = orders_by_sym.get(sym) or []
        stop_loss_price = None
        take_profit_price = None
        opp_side = "sell" if side == "long" else "buy"
        for ord_o in sym_orders:
            if ord_o["side"] != opp_side:
                continue
            otype = ord_o["order_type"]
            sp = ord_o["stop_price"]
            lp = ord_o["limit_price"]
            trig = sp or lp
            if not trig:
                continue
            if otype in ("stp", "stop", "stop_loss", "trailing_stop") or (ord_o["reduce_only"] and sgn * (trig - mark) < 0):
                if stop_loss_price is None:
                    stop_loss_price = trig
            elif otype in ("take_profit",) or (ord_o["reduce_only"] and sgn * (trig - mark) > 0):
                if take_profit_price is None:
                    take_profit_price = trig

        has_stop = stop_loss_price is not None
        if not has_stop:
            unprotected_count += 1
        dist_to_stop_pct = round(abs(mark - stop_loss_price) / mark * 100.0, 2) if (has_stop and mark > 0) else None
        loss_at_stop_usd = None
        if has_stop and entry > 0:
            if is_inverse:
                loss_at_stop_usd = round(max(0.0, size * abs(1.0 / entry - 1.0 / stop_loss_price) * stop_loss_price), 2)
            else:
                adverse = sgn * (entry - stop_loss_price)
                loss_at_stop_usd = round(max(0.0, adverse * size), 2)

        disp = (
            (inst.base[:-1].upper() + "x" if (inst.asset_class == "stock" and inst.base.upper().endswith("X")) else inst.base.upper())
            if inst
            else sym.replace("PF_", "").replace("PI_", "").replace("USD", "")
        )

        if side == "long":
            long_notional_usd += notional_usd
        else:
            short_notional_usd += notional_usd
        total_pos_pnl_usd += u_pnl_usd
        total_daily_funding_usd += daily_fund_usd

        positions.append({
            "venue": "derivatives",
            "symbol": sym,
            "display": disp,
            "name": inst.name_hint if inst else disp,
            "asset_class": inst.asset_class if inst else "crypto",
            "category": inst.category if inst else "Other",
            "equity_ticker": inst.equity_ticker if inst else None,
            "side": side,
            "size": size,
            "entry_price": round(entry, 6),
            "mark_price": round(mark, 6),
            "index_price": round(index_px, 6),
            "notional_usd": round(notional_usd, 2),
            "notional_eur": round(notional_usd / eurusd, 2),
            "entry_notional_usd": round(entry_notional_usd, 2),
            "margin_mode": margin_mode,
            "leverage": leverage,
            "contract_max_leverage": inst.max_leverage if inst else 10.0,
            "margin_used_usd": round(margin_used_usd, 2),
            "margin_used_eur": round(margin_used_usd / eurusd, 2),
            "unrealized_pnl_usd": round(u_pnl_usd, 2),
            "unrealized_pnl_eur": round(u_pnl_usd / eurusd, 2),
            "unrealized_funding_usd": round(u_fund_usd, 2),
            "price_change_pct": round(price_chg_pct, 2),
            "roe_pct": round(roe_pct, 2),
            "est_liquidation": round(est_liq, 6) if est_liq > 0 else None,
            "dist_to_liq_pct": round(dist_to_liq_pct, 2),
            "funding_8h_pct": funding_8h_pct,
            "funding_apr_pct": funding_apr_pct,
            "est_daily_funding_usd": round(daily_fund_usd, 4),
            "est_daily_funding_eur": round(daily_fund_usd / eurusd, 4),
            "chg_24h_pct": round(_f(tk.get("change24h")), 2) if tk.get("change24h") is not None else None,
            "hold_hours": hold_hours,
            "has_stop_loss": has_stop,
            "stop_loss_price": stop_loss_price,
            "take_profit_price": take_profit_price,
            "dist_to_stop_pct": dist_to_stop_pct,
            "loss_at_stop_eur": round(loss_at_stop_usd / eurusd, 2) if loss_at_stop_usd is not None else None,
            "open_orders": sym_orders,
        })

    positions.sort(key=lambda x: -x["notional_usd"])
    net_exp_usd = long_notional_usd - short_notional_usd
    gross_exp_usd = long_notional_usd + short_notional_usd
    margin_util_pct = round(init_margin_usd / margin_eq_usd * 100.0, 1) if margin_eq_usd > 0 else 0.0
    maint_ratio_pct = round(maint_margin_usd / margin_eq_usd * 100.0, 1) if margin_eq_usd > 0 else 0.0
    total_pnl_usd = acct_pnl_usd if (acct_pnl_usd != 0 or not positions) else total_pos_pnl_usd

    return {
        "connected": True,
        "account": {
            "portfolio_value_usd": round(portfolio_val_usd, 2),
            "portfolio_value_eur": round(portfolio_val_usd / eurusd, 2),
            "margin_equity_usd": round(margin_eq_usd, 2),
            "margin_equity_eur": round(margin_eq_usd / eurusd, 2),
            "initial_margin_usd": round(init_margin_usd, 2),
            "initial_margin_eur": round(init_margin_usd / eurusd, 2),
            "maintenance_margin_usd": round(maint_margin_usd, 2),
            "maintenance_margin_eur": round(maint_margin_usd / eurusd, 2),
            "available_margin_usd": round(avail_margin_usd, 2),
            "available_margin_eur": round(avail_margin_usd / eurusd, 2),
            "unrealized_pnl_usd": round(total_pnl_usd, 2),
            "unrealized_pnl_eur": round(total_pnl_usd / eurusd, 2),
            "unrealized_funding_usd": round(acct_ufund_usd, 2),
            "margin_utilization_pct": margin_util_pct,
            "maint_ratio_pct": maint_ratio_pct,
            "long_notional_usd": round(long_notional_usd, 2),
            "long_notional_eur": round(long_notional_usd / eurusd, 2),
            "short_notional_usd": round(short_notional_usd, 2),
            "short_notional_eur": round(short_notional_usd / eurusd, 2),
            "net_exposure_usd": round(net_exp_usd, 2),
            "net_exposure_eur": round(net_exp_usd / eurusd, 2),
            "gross_exposure_usd": round(gross_exp_usd, 2),
            "gross_exposure_eur": round(gross_exp_usd / eurusd, 2),
            "account_leverage": round(gross_exp_usd / margin_eq_usd, 2) if margin_eq_usd > 0 else 0.0,
            "est_daily_funding_usd": round(total_daily_funding_usd, 2),
            "est_daily_funding_eur": round(total_daily_funding_usd / eurusd, 2),
            "position_count": len(positions),
            "long_count": sum(1 for p in positions if p["side"] == "long"),
            "short_count": sum(1 for p in positions if p["side"] == "short"),
            "unprotected_count": unprotected_count,
            "open_orders_count": len(open_orders or []),
            "collateral_currencies": collateral_currencies,
        },
        "positions": positions,
        "recent_fills_count": len(fills or []),
        "warnings": warnings or [],
    }


# ---------- High-Level Live Fetchers ----------

async def fetch_spot_portfolio(
    f: Fetcher,
    api_key: str,
    api_secret: str,
    eurusd: float | None = None,
) -> dict[str, Any]:
    """Fetch complete read-only Kraken Spot portfolio, public prices, and cost basis."""
    client = KrakenSpotReadClient(f, api_key, api_secret)

    # 1. Public metadata + EURUSD + Private Balances
    assets_res, pairs_res, xstocks_res, eurusd_res, raw_balances = await asyncio.gather(
        safe(f.get_json(f"{SPOT_BASE}/0/public/Assets", ttl=600), {}, "spot assets"),
        safe(f.get_json(f"{SPOT_BASE}/0/public/AssetPairs", ttl=600), {}, "spot pairs"),
        safe(crash_universe.fetch_kraken_xstocks(f), ([], {}), "spot xstocks"),
        safe(kraken_fut.get_eurusd(f), 1.08, "eurusd") if eurusd is None else asyncio.sleep(0, result=eurusd),
        client.get_balance_ex(),
    )
    assets_meta = (assets_res or {}).get("result") or {}
    pairs_meta = (pairs_res or {}).get("result") or {}
    xstocks_list, convert_catalog = xstocks_res or ([], {})
    eurusd_v = eurusd_res or 1.08

    # 2. Optional read-only Spot endpoints (never fail whole portfolio if key lacks optional perms)
    perms = {"query_funds": True, "open_orders": True, "trades_history": True, "ledgers": True}
    warnings: list[str] = []

    async def opt_call(name: str, coro, default):
        try:
            return await coro
        except KrakenAuthError as exc:
            perms[name] = False
            warnings.append(f"Spot key lacks optional permission for {name}: {exc}")
            return default

    trade_balance = await safe(client.get_trade_balance("ZEUR"), {}, "spot trade_balance") or {}
    open_orders = await opt_call("open_orders", client.get_open_orders(), {})
    open_margin = await safe(client.get_open_positions(), {}, "spot open_positions") or {}
    trades_history = await opt_call("trades_history", client.get_trades_history(max_pages=4), {})
    ledgers = await opt_call("ledgers", client.get_ledgers(max_pages=4), {})

    # 3. Collect required public spot ticker pairs for held non-xstock assets
    xstocks_by_base = {(x.base if hasattr(x, "base") else x["base"]): (x.to_dict() if hasattr(x, "to_dict") else x) for x in xstocks_list}
    needed_pairs: list[str] = []
    for raw_code, bal_obj in raw_balances.items():
        if _f(bal_obj.get("balance")) + _f(bal_obj.get("credit")) <= 1e-12:
            continue
        info = normalize_spot_asset(raw_code, assets_meta, xstocks_by_base)
        if info["asset_type"] in ("crypto", "commodity") or (info["asset_type"] == "fiat" and info["canonical"] not in ("USD", "EUR")):
            canon = info["canonical"]
            cands = ["XXBT", "XBT", "BTC"] if canon == "BTC" else ["XXDG", "XDG", "DOGE"] if canon == "DOGE" else [canon, f"X{canon}", f"XX{canon}", f"Z{canon}"]
            pk, _, _ = _find_spot_pair(cands + [raw_code], pairs_meta)
            if pk and pk not in needed_pairs:
                needed_pairs.append(pk)

    spot_tickers: dict[str, dict] = {}
    if needed_pairs:
        for i in range(0, len(needed_pairs), 40):
            chunk = ",".join(needed_pairs[i : i + 40])
            tk_js = await safe(f.get_json(f"{SPOT_BASE}/0/public/Ticker", params={"pair": chunk}, ttl=20), {}, "spot tickers")
            spot_tickers.update((tk_js or {}).get("result") or {})

    return build_spot_portfolio_payload(
        raw_balances=raw_balances,
        trade_balance=trade_balance,
        open_orders=open_orders,
        open_margin_positions=open_margin,
        trades_history=trades_history,
        ledgers=ledgers,
        assets_meta=assets_meta,
        pairs_meta=pairs_meta,
        spot_tickers=spot_tickers,
        xstocks_list=xstocks_list,
        convert_catalog=convert_catalog,
        eurusd=eurusd_v,
        permissions=perms,
        warnings=warnings,
    )


async def fetch_derivatives_portfolio(
    f: Fetcher,
    api_key: str,
    api_secret: str,
    region: str = "eu",
    eurusd: float | None = None,
) -> dict[str, Any]:
    """Fetch complete read-only Kraken Futures / Derivatives account, positions & open orders."""
    client = KrakenFuturesReadClient(f, api_key, api_secret)
    warnings: list[str] = []

    (insts, _), tickers, eurusd_res, accounts, open_positions, open_orders = await asyncio.gather(
        kraken_fut.get_perpetuals(f, region),
        safe(kraken_fut.get_tickers(f), {}, "fut tickers"),
        safe(kraken_fut.get_eurusd(f), 1.08, "eurusd") if eurusd is None else asyncio.sleep(0, result=eurusd),
        client.get_accounts(),
        client.get_open_positions(),
        client.get_open_orders(),
    )
    fills = await safe(client.get_fills(), [], "fut fills") or []

    return build_derivatives_portfolio_payload(
        accounts=accounts,
        open_positions=open_positions,
        open_orders=open_orders,
        fills=fills,
        instruments=insts,
        tickers=tickers or {},
        eurusd=eurusd_res or 1.08,
        warnings=warnings,
    )
