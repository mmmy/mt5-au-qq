from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.models import AlertItem
from app.trade_repository import TradeRepository


@pytest.fixture
def strategy_issue_api(tmp_path: Path) -> Iterator[tuple[TestClient, Path]]:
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
    try:
        yield client, database
    finally:
        client.close()


def test_strategy_issues_use_saved_prices_and_survive_restart(strategy_issue_api: tuple[TestClient, Path]) -> None:
    client, database = strategy_issue_api
    resonance = "回调 · 5 分钟与 2 分钟共振"
    fractal = "回调 · 30 分钟收盘形态确认与 2 分钟穿价后的分型"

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
    assert saved["resolved"] is False
    assert saved["description"] == body["description"]
    assert saved["cause"] == ""
    assert datetime.fromisoformat(saved["occurred_at"]) == datetime(2026, 8, 23, 15, 58, tzinfo=timezone.utc)
    assert datetime.fromisoformat(saved["created_at"]).utcoffset() == timezone.utc.utcoffset(None)
    assert client.post("/api/strategy-issues", json=body).json() == saved

    cause = "确认形态未收盘\n信号仍在等待"
    retired_body = dict(
        body, category=fractal, occurred_at="2026-08-23T23:58:59+08:00", cause=cause, request_id=str(uuid4()),
    )
    assert client.post("/api/strategy-issues", json=retired_body).status_code == 400
    assert client.put(f"/api/strategy-issues/{saved['id']}", json={
        key: value for key, value in retired_body.items() if key != "request_id"
    }).status_code == 400

    response = client.post("/api/strategy-issues", json=dict(retired_body, category=resonance))
    assert response.status_code == 201
    second = {**response.json(), "category": fractal}
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("UPDATE strategy_issues SET category = ? WHERE id = ?", (fractal, second["id"]))
    assert client.post("/api/strategy-issues", json=retired_body).json() == second
    assert second["cause"] == cause

    breakout = client.post("/api/strategy-issues", json=dict(
        body, request_id=str(uuid4()), category="突破", alert_id=12, price="4650",
        occurred_at="2026-08-24T00:00:00+08:00",
    ))
    assert breakout.status_code == 201 and breakout.json()["alert_id"] == 12

    without_category = {key: value for key, value in body.items() if key != "category"}
    without_category["request_id"] = str(uuid4())
    response = client.post("/api/strategy-issues", json=without_category)
    assert response.status_code == 201
    unclassified = response.json()
    assert unclassified["category"] is None
    for empty_category in (None, "", "  "):
        duplicate = client.post("/api/strategy-issues", json=dict(without_category, category=empty_category))
        assert duplicate.status_code == 201 and duplicate.json() == unclassified

    invalid_data = dict(without_category, request_id=str(uuid4()))
    assert client.post("/api/strategy-issues", json=dict(invalid_data, price="4666")).status_code == 400
    assert client.post("/api/strategy-issues", json=dict(invalid_data, alert_id=12)).status_code == 400
    for field in ("alert_id", "price", "occurred_at", "description"):
        missing_field = {key: value for key, value in invalid_data.items() if key != field}
        assert client.post("/api/strategy-issues", json=missing_field).status_code == 422
    for change in ({"category": "回调"}, {"category": "其他"}, {"alert_id": None}, {"price": 4600},
                   {"description": "  "}, {"resolved": "true"}, {"cause": "原" * 2001},
                   {"occurred_at": "2026-08-23T23:58"}):
        assert client.post("/api/strategy-issues", json={**invalid_data, **change}).status_code == 422

    restarted = TradeRepository(database)
    restarted.initialize()
    client.app.state.trading_service = SimpleNamespace(repository=restarted)
    assert client.get("/api/strategy-issues").json() == [breakout.json(), unclassified, second, saved]
    params = {
        "category": resonance, "price": "4620.125", "occurred_at": "2026-08-23T15:58:00Z",
    }
    assert client.get("/api/strategy-issues", params=params).json() == [saved]
    assert client.get("/api/strategy-issues", params={**params, "category": fractal}).json() == [second]
    for wrong_filter in ({"category": "突破"}, {"price": "4600"}):
        assert client.get("/api/strategy-issues", params={**params, **wrong_filter}).json() == []
    assert client.get("/api/strategy-issues", params={"occurred_at": "2026-08-23T23:58:30+08:00"}).json() == [
        unclassified, second, saved,
    ]
    assert client.get("/api/strategy-issues", params={"occurred_at": "2026-08-23T23:59:00+08:00"}).json() == []

    evening = "2026-08-23T23:58:00+08:00"
    midnight_utc = "2026-08-23T16:00:00Z"
    assert client.get("/api/strategy-issues", params={"occurred_from": evening, "occurred_to": midnight_utc}).json() == [
        breakout.json(), unclassified, second, saved,
    ]
    assert client.get("/api/strategy-issues", params={"occurred_from": evening, "occurred_to": evening}).json() == [
        unclassified, second, saved,
    ]
    assert client.get("/api/strategy-issues", params={"occurred_from": midnight_utc}).json() == [breakout.json()]
    assert client.get("/api/strategy-issues", params={"occurred_to": evening}).json() == [
        unclassified, second, saved,
    ]
    reversed_range = client.get("/api/strategy-issues", params={"occurred_from": midnight_utc, "occurred_to": evening})
    assert reversed_range.status_code == 400

    edits = {key: value for key, value in retired_body.items() if key != "request_id"}
    retired_record = f"/api/strategy-issues/{second['id']}"
    response = client.put(retired_record, json=dict(edits, resolved=True))
    assert response.status_code == 200 and response.json() == {**second, "resolved": True}
    response = client.put(retired_record, json=dict(edits, category=resonance))
    assert response.status_code == 200 and response.json()["category"] == resonance
    assert client.get("/api/strategy-issues", params={"category": fractal}).json() == []


def test_strategy_issues_can_be_edited_and_deleted_after_upgrade(strategy_issue_api: tuple[TestClient, Path]) -> None:
    client, database = strategy_issue_api
    base = "/api/strategy-issues"
    original = {
        "category": "突破",
        "price": "4620.125",
        "alert_id": 11,
        "occurred_at": "2026-08-23T23:58:00+08:00",
        "description": "原问题说明",
        "request_id": str(uuid4()),
    }
    response = client.post(base, json=original)
    assert response.status_code == 201
    saved = response.json()
    record = f"{base}/{saved['id']}"

    # Start from the schema that deployed installations already have.
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("ALTER TABLE strategy_issues DROP COLUMN deleted_at")
        connection.execute("ALTER TABLE strategy_issues DROP COLUMN resolved")
        connection.execute("ALTER TABLE strategy_issues DROP COLUMN cause")
    upgraded = TradeRepository(database)
    upgraded.initialize()
    client.app.state.trading_service.repository = upgraded
    assert client.get(base).json() == [saved]

    edits = {
        "category": None,
        "price": "4650",
        "alert_id": 12,
        "occurred_at": "2026-08-24T00:01:12+08:00",
        "description": "修改后的说明",
        "cause": "修改后的原因",
        "resolved": True,
    }
    assert client.put(record, json=dict(edits, price="4620.125")).status_code == 400
    assert client.put(record, json=dict(edits, description="  ")).status_code == 422
    assert client.get(base).json() == [saved]

    response = client.put(record, json=edits)
    assert response.status_code == 200
    edited = response.json()
    assert edited == {
        **saved, **edits, "occurred_at": "2026-08-23T16:01:00Z",
    }
    assert client.put(record, json=edits).json() == edited
    previous_fields = {key: value for key, value in edits.items() if key not in ("resolved", "cause")}
    assert client.put(record, json=previous_fields).json() == edited
    cleared = client.put(record, json=dict(edits, resolved=False, cause=""))
    assert cleared.json() == {**edited, "resolved": False, "cause": ""}
    assert client.get(base, params={"category": original["category"]}).json() == []

    response = client.post(base, json=edits)
    assert response.status_code == 201
    other = response.json()
    assert other["id"] != saved["id"]
    assert other["resolved"] is True
    response = client.delete(record)
    assert response.status_code == 204 and response.content == b""
    assert client.delete(record).status_code == 204
    assert client.put(record, json=edits).status_code == 404
    assert client.post(base, json=original).status_code == 404
    assert client.delete(f"{base}/999").status_code == 404

    restarted = TradeRepository(database)
    restarted.initialize()
    client.app.state.trading_service.repository = restarted
    assert client.get(base).json() == [other]
    assert len(client.get(f"{base}/alert-options").json()) == 2
