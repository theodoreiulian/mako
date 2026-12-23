"""Shared HTTP client: per-host concurrency limits, retries with backoff, and a small TTL cache."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from typing import Any
from urllib.parse import urlencode, urlparse

import httpx

log = logging.getLogger("remora.net")

BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"
)

# Max simultaneous requests per host. Sites that rate limit hard get 1-3.
HOST_LIMITS = {
    "futures.kraken.com": 8,
    "api.kraken.com": 6,
    "api.nasdaq.com": 3,
    "cdn.cboe.com": 4,
    "home.treasury.gov": 2,
    "fapi.binance.com": 6,
    "api.bybit.com": 4,
    "news.google.com": 6,
    "www.bing.com": 2,
    "api.bsky.app": 8,
    "api.coingecko.com": 1,
    "finviz.com": 1,
    "generativelanguage.googleapis.com": 16,
    "api.typesafe.ai": 16,
}
DEFAULT_HOST_LIMIT = 4
# A host that times out this many times in a row (e.g. Nasdaq blocking a datacenter IP) is
# skipped for the rest of the Fetcher's life, so one dead source cannot stall a whole scan.
# Kraken is never skipped.
HOST_DOWN_AFTER = 4
NEVER_SKIP = {"futures.kraken.com", "api.kraken.com"}


class FetchError(Exception):
    pass


class RateLimited(FetchError):
    """A 429 the caller asked to handle itself (it carries the response body)."""

    def __init__(self, host: str, body: str, retry_after: float | None):
        super().__init__(f"429 from {host}: {body[:300]}")
        self.body = body
        self.retry_after = retry_after


class Fetcher:
    def __init__(self, timeout: float = 20.0):
        self.timeout = timeout
        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=10.0),
            follow_redirects=True,
            headers={"User-Agent": BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"},
            limits=httpx.Limits(max_connections=80, max_keepalive_connections=40),
        )
        self._sems: dict[str, asyncio.Semaphore] = {}
        self._cache: dict[str, tuple[float, Any]] = {}
        self._cooldown: dict[str, float] = {}
        self._timeouts: dict[str, int] = {}
        self.stats = {"requests": 0, "errors": 0, "cache_hits": 0}

    async def close(self) -> None:
        await self.client.aclose()

    def host_down(self, host: str) -> bool:
        return host not in NEVER_SKIP and self._timeouts.get(host, 0) >= HOST_DOWN_AFTER

    def _sem(self, host: str) -> asyncio.Semaphore:
        if host not in self._sems:
            self._sems[host] = asyncio.Semaphore(HOST_LIMITS.get(host, DEFAULT_HOST_LIMIT))
        return self._sems[host]

    async def request(
        self,
        method: str,
        url: str,
        *,
        params: dict | None = None,
        json_body: Any = None,
        content: bytes | str | None = None,
        headers: dict | None = None,
        ttl: float = 0,
        retries: int = 3,
        timeout: float | None = None,
        as_json: bool = True,
        retry_429: bool = True,
    ) -> Any:
        full = url + ("?" + urlencode(params) if params else "")
        key = f"{method} {full} {json.dumps(json_body, sort_keys=True) if json_body is not None else ''}"
        if ttl > 0 and content is None and key in self._cache:
            exp, val = self._cache[key]
            if exp > time.time():
                self.stats["cache_hits"] += 1
                return val
        host = urlparse(url).netloc
        last_exc: Exception | None = None
        for attempt in range(retries + 1):
            if self.host_down(host):
                raise FetchError(f"{host} is unreachable (skipped after repeated timeouts)")
            wait = self._cooldown.get(host, 0) - time.time()
            if wait > 0:
                await asyncio.sleep(min(wait, 30))
            async with self._sem(host):
                if self.host_down(host):  # it may have gone down while this request was queued
                    raise FetchError(f"{host} is unreachable (skipped after repeated timeouts)")
                try:
                    self.stats["requests"] += 1
                    # httpx timeouts are per read; the outer one also ends a response that trickles in.
                    resp = await asyncio.wait_for(self.client.request(
                        method,
                        url,
                        params=params,
                        json=json_body,
                        content=content,
                        headers=headers,
                        timeout=timeout if timeout else httpx.USE_CLIENT_DEFAULT,
                    ), timeout=3 * (timeout or self.timeout))
                except (httpx.TimeoutException, httpx.TransportError, asyncio.TimeoutError) as exc:
                    last_exc = exc
                    self._timeouts[host] = self._timeouts.get(host, 0) + 1
                    await asyncio.sleep(0.6 * (2**attempt) + random.random() * 0.3)
                    continue
            self._timeouts[host] = 0
            if resp.status_code == 429 and not retry_429:
                ra = resp.headers.get("retry-after")
                raise RateLimited(host, resp.text, float(ra) if ra and ra.replace(".", "").isdigit() else None)
            if resp.status_code in (429, 503, 529) or resp.status_code >= 500:
                retry_after = resp.headers.get("retry-after")
                delay = float(retry_after) if retry_after and retry_after.replace(".", "").isdigit() else 1.5 * (2**attempt)
                delay = min(delay, 20) + random.random() * 0.5
                if resp.status_code == 429:
                    self._cooldown[host] = time.time() + delay
                last_exc = FetchError(f"{resp.status_code} from {host}")
                await asyncio.sleep(delay)
                continue
            if resp.status_code >= 400:
                self.stats["errors"] += 1
                body = resp.text[:300]
                raise FetchError(f"{resp.status_code} from {host}: {body}")
            if as_json:
                try:
                    val = resp.json()
                except ValueError as exc:
                    self.stats["errors"] += 1
                    raise FetchError(f"invalid JSON from {host}") from exc
            else:
                val = resp.text
            if ttl > 0:
                self._cache[key] = (time.time() + ttl, val)
            return val
        self.stats["errors"] += 1
        raise FetchError(f"{method} {host} failed after {retries + 1} attempts: {last_exc}")

    async def get_json(self, url: str, **kw) -> Any:
        return await self.request("GET", url, **kw)

    async def get_text(self, url: str, **kw) -> str:
        return await self.request("GET", url, as_json=False, **kw)

    async def post_json(self, url: str, body: Any, **kw) -> Any:
        return await self.request("POST", url, json_body=body, **kw)

    async def post_form(self, url: str, form_body: str, **kw) -> Any:
        raw = form_body.encode("utf-8") if isinstance(form_body, str) else form_body
        return await self.request("POST", url, content=raw, **kw)

    async def put_form(self, url: str, form_body: str, **kw) -> Any:
        raw = form_body.encode("utf-8") if isinstance(form_body, str) else form_body
        return await self.request("PUT", url, content=raw, **kw)


async def safe(coro, default=None, label: str = ""):
    """Await a coroutine and return `default` on any error (logged)."""
    try:
        return await coro
    except Exception as exc:  # noqa: BLE001 - sources are best-effort by design
        log.debug("source failed %s: %s", label, exc)
        return default
