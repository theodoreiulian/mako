"""The monitoring dashboard's API."""

import time

import pytest
from fastapi.testclient import TestClient

from remora.bot import ledger
from remora.server import app

H = {"X-Remora": "1"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "BOT_DIR", tmp_path)
    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "bot.sqlite3")
    with TestClient(app) as c:
        yield c


def test_every_endpoint_works_on_an_empty_ledger(client):
    assert client.get("/api/state").json()["status"] == "never_started"
    for p in ("/", "/api/equity?range=all", "/api/trades", "/api/signals", "/api/reviews"):
        assert client.get(p).status_code == 200, p


def test_status_goes_offline_when_the_engine_stops(client):
    live = {"ts": time.time(), "mode": "live", "equity_eur": 100, "adj_eur": 100, "eurusd": 1.1, "stops": {}}
    ledger.set_meta("live", live)
    assert client.get("/api/state").json()["status"] == "running"
    ledger.set_meta("live", {**live, "ts": time.time() - 600})
    assert client.get("/api/state").json()["status"] == "offline"


def test_controls_need_the_header_and_a_local_host(client):
    assert client.post("/api/control", json={"action": "pause"}).status_code == 403
    assert client.get("/api/state", headers={"host": "evil.example"}).status_code == 403
    assert client.post("/api/control", json={"action": "pause"}, headers=H).status_code == 200
    ledger.set_meta("live", {"ts": time.time(), "equity_eur": 1, "adj_eur": 1, "eurusd": 1.0})
    assert client.get("/api/state").json()["status"] == "paused"
    assert client.post("/api/control", json={"action": "sell"}, headers=H).status_code == 400
