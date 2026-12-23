"""Minimal Gemini REST client (generateContent) with cost accounting."""

from __future__ import annotations

import asyncio
import json
import re
import time

from .. import storage
from ..config import GROUNDING_FREE_QUERIES_PER_MONTH, GROUNDING_USD_PER_QUERY, price_for
from ..net import Fetcher, RateLimited

API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
INTERACTIONS = "https://generativelanguage.googleapis.com/v1beta/interactions"
API_REVISION = "2026-05-20"


class LLMError(Exception):
    pass


class QuotaExhausted(LLMError):
    """The key's quota is used up (daily request/token cap, or billing). Retrying cannot help."""


def classify_429(body: str) -> tuple[str, float | None, str]:
    """('daily' | 'rate', retry delay in seconds, quota id) from a Gemini 429 body.

    Google returns RESOURCE_EXHAUSTED with a QuotaFailure listing the quota that tripped
    (e.g. GenerateRequestsPerDayPerProjectPerModel vs ...PerMinute...) and a RetryInfo delay.
    """
    try:
        err = json.loads(body).get("error") or {}
    except (ValueError, AttributeError):
        err = {}
    quota_ids, delay = [], None
    for d in err.get("details") or []:
        t = d.get("@type", "")
        if t.endswith("QuotaFailure"):
            quota_ids += [v.get("quotaId") or v.get("quotaMetric") or "" for v in d.get("violations") or []]
        elif t.endswith("RetryInfo"):
            m = re.match(r"([\d.]+)s", str(d.get("retryDelay") or ""))
            delay = float(m.group(1)) if m else None
    text = " ".join(quota_ids) + " " + str(err.get("message") or "")
    daily = re.search(r"per ?day|PerDay|daily|billing|credits|prepay", text, re.I) is not None
    return ("daily" if daily else "rate"), delay, (quota_ids[0] if quota_ids else str(err.get("message") or "")[:120])


def parse_json(text: str):
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        text = m.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = min([i for i in (text.find("{"), text.find("[")) if i >= 0], default=-1)
        if start < 0:
            raise
        end = max(text.rfind("}"), text.rfind("]"))
        return json.loads(text[start: end + 1])


class Gemini:
    def __init__(self, fetcher: Fetcher, api_key: str, scan_id: int | None = None):
        self.f = fetcher
        self.key = api_key
        self.scan_id = scan_id
        self.spent_usd = 0.0
        self.calls = 0
        self.searches = 0
        self.exhausted: str | None = None  # set once the quota is gone: later calls fail fast
        self.cooldown_until = 0.0  # shared back-off after a per-minute 429
        self.rate_limited = 0

    async def _post(self, url: str, body: dict, headers: dict, timeout: float, attempts: int = 4) -> dict:
        """POST with Gemini-aware 429 handling: stop for good on a daily quota, wait out a per-minute one."""
        for attempt in range(attempts):
            if self.exhausted:
                raise QuotaExhausted(self.exhausted)
            wait = self.cooldown_until - time.time()
            if wait > 0:
                await asyncio.sleep(wait)
            try:
                return await self.f.post_json(url, body, headers=headers, retries=2, timeout=timeout, retry_429=False)
            except RateLimited as exc:
                self.rate_limited += 1
                kind, delay, quota = classify_429(exc.body)
                if kind == "daily":
                    self.exhausted = f"Gemini quota exhausted ({quota})"
                    raise QuotaExhausted(self.exhausted) from exc
                delay = min(90.0, delay or exc.retry_after or 5.0 * (2 ** attempt))
                self.cooldown_until = max(self.cooldown_until, time.time() + delay)
        self.exhausted = "Gemini kept rate-limiting this key (per-minute limit) after several waits"
        raise QuotaExhausted(self.exhausted)

    async def generate(
        self,
        model: str,
        prompt: str,
        *,
        system: str | None = None,
        schema: dict | None = None,
        thinking: str | None = "low",
        search: bool = False,
        max_output: int = 4096,
    ) -> tuple[object, dict]:
        body: dict = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"maxOutputTokens": max_output},
        }
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        if thinking and model.startswith("gemini-3"):
            body["generationConfig"]["thinkingConfig"] = {"thinkingLevel": thinking}
        if schema is not None:
            body["generationConfig"]["responseMimeType"] = "application/json"
            body["generationConfig"]["responseJsonSchema"] = schema
        if search:
            body["tools"] = [{"googleSearch": {}}]

        headers = {"x-goog-api-key": self.key, "Content-Type": "application/json"}
        try:
            data = await self._post(API.format(model=model), body, headers, timeout=120)
        except QuotaExhausted:
            raise
        except Exception as exc:
            msg = str(exc)
            # Some models refuse JSON schema together with tools: retry with JSON in plain text.
            if search and schema is not None and "400" in msg:
                body["generationConfig"].pop("responseMimeType", None)
                body["generationConfig"].pop("responseJsonSchema", None)
                body["contents"][0]["parts"][0]["text"] += (
                    "\n\nReturn ONLY a JSON object matching this JSON schema, no prose:\n" + json.dumps(schema)
                )
                data = await self._post(API.format(model=model), body, headers, timeout=120)
            else:
                raise LLMError(msg[:400]) from exc

        usage = data.get("usageMetadata", {}) or {}
        inp = int(usage.get("promptTokenCount") or 0) + int(usage.get("toolUsePromptTokenCount") or 0)
        out = int(usage.get("candidatesTokenCount") or 0) + int(usage.get("thoughtsTokenCount") or 0)
        cands = data.get("candidates") or []
        if not cands:
            raise LLMError(f"no candidates: {json.dumps(data.get('promptFeedback', {}))[:200]}")
        cand = cands[0]
        gm = cand.get("groundingMetadata") or {}
        queries = gm.get("webSearchQueries") or []
        sources = [
            {"title": (c.get("web") or {}).get("title"), "url": (c.get("web") or {}).get("uri")}
            for c in gm.get("groundingChunks") or []
            if c.get("web")
        ]
        p_in, p_out = price_for(model)
        cost = inp / 1e6 * p_in + out / 1e6 * p_out
        if queries:
            used = storage.month_usage()["searches"]
            billable = max(0, used + len(queries) - GROUNDING_FREE_QUERIES_PER_MONTH) - max(0, used - GROUNDING_FREE_QUERIES_PER_MONTH)
            cost += billable * GROUNDING_USD_PER_QUERY
        storage.log_usage("gemini", model, inp, out, len(queries), cost, self.scan_id)
        self.spent_usd += cost
        self.calls += 1
        self.searches += len(queries)

        parts = (cand.get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        meta = {"input_tokens": inp, "output_tokens": out, "cost_usd": cost, "queries": queries,
                "sources": sources, "finish": cand.get("finishReason")}
        if schema is not None:
            try:
                return parse_json(text), meta
            except (json.JSONDecodeError, ValueError) as exc:
                raise LLMError(f"unparseable JSON ({cand.get('finishReason')}): {text[:200]}") from exc
        return text, meta

    async def search_json(self, model: str, prompt: str, schema: dict, thinking: str = "low") -> tuple[dict, dict]:
        """Grounded (Google Search) call through the Interactions API.

        A response schema suppresses citations, so the JSON is requested in a
        fenced block instead and parsed; citations come back as annotations.
        """
        body = {
            "model": model,
            "input": prompt + "\n\nAfter researching, first write 3-6 short dated findings in plain sentences, citing "
            "your sources. Then end with a ```json fenced block matching this JSON schema:\n" + json.dumps(schema),
            "tools": [{"type": "google_search"}],
            "store": False,
            "generation_config": {"thinking_level": thinking},
        }
        headers = {"x-goog-api-key": self.key, "Api-Revision": API_REVISION}
        try:
            data = await self._post(INTERACTIONS, body, headers, timeout=150)
        except QuotaExhausted:
            raise
        except Exception as exc:
            raise LLMError(str(exc)[:400]) from exc
        usage = data.get("usage") or {}
        inp = int(usage.get("total_input_tokens") or 0) + int(usage.get("total_tool_use_tokens") or 0)
        out = int(usage.get("total_output_tokens") or 0) + int(usage.get("total_thought_tokens") or 0)
        n_search = sum(int(g.get("count") or 0) for g in usage.get("grounding_tool_count") or [] if g.get("type") == "google_search")
        queries, sources, text = [], [], ""
        for step in data.get("steps") or []:
            if step.get("type") == "google_search_call":
                queries += (step.get("arguments") or {}).get("queries") or []
            elif step.get("type") == "model_output":
                for c in step.get("content") or []:
                    if c.get("type", "text") == "text":
                        text += c.get("text", "")
                        for a in c.get("annotations") or []:
                            if a.get("url") and not any(x["url"] == a["url"] for x in sources):
                                sources.append({"title": a.get("title"), "url": a["url"]})
        n_search = n_search or len(queries)
        p_in, p_out = price_for(model)
        cost = inp / 1e6 * p_in + out / 1e6 * p_out
        if n_search:
            used = storage.month_usage()["searches"]
            billable = max(0, used + n_search - GROUNDING_FREE_QUERIES_PER_MONTH) - max(0, used - GROUNDING_FREE_QUERIES_PER_MONTH)
            cost += billable * GROUNDING_USD_PER_QUERY
        storage.log_usage("gemini", model, inp, out, n_search, cost, self.scan_id)
        self.spent_usd += cost
        self.calls += 1
        self.searches += n_search
        meta = {"input_tokens": inp, "output_tokens": out, "cost_usd": cost, "queries": queries, "sources": sources}
        blocks = re.findall(r"```(?:json)?\s*(.*?)```", text, re.S)
        try:
            return parse_json(blocks[-1] if blocks else text), meta
        except (json.JSONDecodeError, ValueError) as exc:
            raise LLMError(f"unparseable JSON from grounded call: {text[:200]}") from exc
