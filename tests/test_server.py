"""The monitoring dashboard's API."""

import time

import pytest
from fastapi.testclient import TestClient

from mako.bot import ledger
from mako.server import app

H = {"X-Mako": "1"}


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


def test_demo_fills_every_view_without_touching_the_real_ledger(client, tmp_path, monkeypatch):
    from mako import demo

    monkeypatch.setattr(demo, "_tick", lambda: None)
    demo.start()
    assert tmp_path not in ledger.DB_PATH.parents and not ledger.rows("SELECT 1 FROM trades WHERE mode!='demo'")
    s = client.get("/api/state").json()
    assert s["mode"] == "demo" and s["status"] == "running" and len(s["positions"]) == 5
    assert s["account"]["margin_eur"] <= s["limits"]["max_margin_pct"] * s["account"]["equity_eur"]
    assert s["account"]["open_risk_eur"] <= s["limits"]["max_open_risk_pct"] * s["account"]["equity_eur"]
    assert client.get("/api/trades").json()["trades"] and client.get("/api/signals").json()["decisions"] and client.get("/api/reviews").json()["reviews"]


@pytest.mark.parametrize("day", range(7))
def test_demo_works_on_any_weekday(client, day):
    from mako import demo

    demo.fill(1798070400.0 + day * 86400 + 3600 * day * 3)
    assert client.get("/api/trades").json()["trades"]
