from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.models import AlertItem
from app.trade_repository import TradeRepository


def test_strategy_issues_use_saved_prices_and_survive_restart(tmp_path: Path) -> None:
    resonance = "回调 · 5 分钟与 2 分钟共振"
    fractal = "回调 · 30 分钟收盘形态确认与 2 分钟穿价后的分型"
    database = tmp_path / "strategy-issues.db"
    repository = TradeRepository(database)
    repository.initialize()
    for alert_id, prices in [(11, ["4600", "4620.125"]), (12, ["4650"])]:
        repository.upsert_alert_config(
            alert_id=alert_id, prices=prices, side="自动", valid_bars=30, start_time_ms=1000,
            end_time_ms=3601000, resolution="2", create_time="2026-08-23T04:00:00Z",
        )
    repository.remember_alerts([AlertItem(alert_id=11, name="test", active=True, symbol="XAUUSD", resolution="2")])
    repository.mark_alert_deleted(11)
    app = create_app(replace(Settings.from_env(), management_allowed_ips=frozenset()))
    app.state.trading_service = SimpleNamespace(repository=repository)
    client = TestClient(app)

    options = client.get("/api/strategy-issues/alert-options")
    assert options.status_code == 200
    assert {item["alert_id"]: item["prices"] for item in options.json()} == {11: ["4600", "4620.125"], 12: ["4650"]}

    body = {
        "category": resonance, "price": "4620.125", "alert_id": 11,
        "occurred_at": "2026-08-23T23:58:42+08:00", "description": "预期有信号\n实际没有",
        "request_id": str(uuid4()),
    }
    first = client.post("/api/strategy-issues", json=body)
    assert first.status_code == 201
    saved = first.json()
    assert saved["price"] == "4620.125" and saved["alert_id"] == 11
    assert saved["description"] == body["description"]
    assert datetime.fromisoformat(saved["occurred_at"]) == datetime(2026, 8, 23, 15, 58, tzinfo=timezone.utc)
    assert datetime.fromisoformat(saved["created_at"]).utcoffset() == timezone.utc.utcoffset(None)
    assert client.post("/api/strategy-issues", json=body).json() == saved

    second = client.post("/api/strategy-issues", json=dict(
        body, category=fractal, occurred_at="2026-08-23T23:58:59+08:00", request_id=str(uuid4()),
    ))
    assert second.status_code == 201 and second.json()["category"] == fractal

    breakout = client.post("/api/strategy-issues", json=dict(
        body, request_id=str(uuid4()), category="突破", alert_id=12, price="4650",
        occurred_at="2026-08-24T00:00:00+08:00",
    ))
    assert breakout.status_code == 201 and breakout.json()["alert_id"] == 12

    invalid_data = dict(body, request_id=str(uuid4()))
    assert client.post("/api/strategy-issues", json=dict(invalid_data, price="4666")).status_code == 400
    assert client.post("/api/strategy-issues", json=dict(invalid_data, alert_id=12)).status_code == 400
    for field in ("alert_id", "price", "occurred_at"):
        missing_field = {key: value for key, value in invalid_data.items() if key != field}
        assert client.post("/api/strategy-issues", json=missing_field).status_code == 422
    for change in ({"category": "回调"}, {"category": "其他"}, {"alert_id": None}, {"price": 4600}, {"description": "  "},
                   {"occurred_at": "2026-08-23T23:58"}):
        assert client.post("/api/strategy-issues", json={**invalid_data, **change}).status_code == 422

    restarted = TradeRepository(database)
    restarted.initialize()
    app.state.trading_service = SimpleNamespace(repository=restarted)
    assert client.get("/api/strategy-issues").json() == [breakout.json(), second.json(), saved]
    params = {
        "category": resonance, "price": "4620.125", "occurred_at": "2026-08-23T15:58:00Z",
    }
    assert client.get("/api/strategy-issues", params=params).json() == [saved]
    assert client.get("/api/strategy-issues", params={**params, "category": fractal}).json() == [second.json()]
    for wrong_filter in ({"category": "突破"}, {"price": "4600"}):
        assert client.get("/api/strategy-issues", params={**params, **wrong_filter}).json() == []
    assert client.get("/api/strategy-issues", params={"occurred_at": "2026-08-23T23:58:30+08:00"}).json() == [second.json(), saved]
    assert client.get("/api/strategy-issues", params={"occurred_at": "2026-08-23T23:59:00+08:00"}).json() == []
