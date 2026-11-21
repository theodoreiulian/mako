import json

import pytest

from remora.llm import gemini as G
from remora.net import RateLimited


def body(quota_id: str, delay: str = "7s") -> str:
    return json.dumps({"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "Quota exceeded", "details": [
        {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [{"quotaId": quota_id}]},
        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay}]}})


def test_classify_daily_vs_per_minute():
    assert G.classify_429(body("GenerateRequestsPerDayPerProjectPerModel"))[0] == "daily"
    kind, delay, _ = G.classify_429(body("GenerateRequestsPerMinutePerProjectPerModel", "12s"))
    assert kind == "rate" and delay == 12.0
    assert G.classify_429("not json")[0] == "rate"


class FakeFetcher:
    def __init__(self, bodies):
        self.bodies = list(bodies)
        self.calls = 0

    async def post_json(self, url, body, **kw):
        self.calls += 1
        b = self.bodies.pop(0)
        if isinstance(b, str):
            raise RateLimited("generativelanguage.googleapis.com", b, None)
        return b


async def test_daily_quota_stops_all_further_calls():
    f = FakeFetcher([body("GenerateRequestsPerDayPerProjectPerModel")] * 5)
    g = G.Gemini(f, "k")
    with pytest.raises(G.QuotaExhausted):
        await g._post("u", {}, {}, 10)
    with pytest.raises(G.QuotaExhausted):  # circuit open: no request is sent
        await g._post("u", {}, {}, 10)
    assert f.calls == 1


async def test_per_minute_limit_waits_then_succeeds(monkeypatch):
    slept = []

    async def fake_sleep(s):
        slept.append(s)

    monkeypatch.setattr(G.asyncio, "sleep", fake_sleep)
    f = FakeFetcher([body("GenerateRequestsPerMinutePerProjectPerModel", "3s"), {"ok": True}])
    g = G.Gemini(f, "k")
    assert await g._post("u", {}, {}, 10) == {"ok": True}
    assert g.exhausted is None and slept and 0 < slept[0] <= 3.0
