from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.alert_service import AlertService
from app.alert_template import (
    PRICE_INPUTS,
    REQUIRED_WEBHOOK_PLACEHOLDERS,
    SIGNAL_DISTANCE_INPUTS,
    SIGNAL_INPUTS,
    AlertTemplateBuilder,
)
from app.config import Settings
from app.main import create_app


def test_manual_template_url_controls_display_and_new_alerts(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("TRADINGVIEW_WEBHOOK_URL", "https://old.example.test/ignored")
    settings = replace(Settings.from_env(), payload_file=tmp_path / "payload.json")
    builder = AlertTemplateBuilder(settings.payload_file)
    app = create_app(settings)
    app.state.alert_template_builder = builder
    submitted = []

    async def list_alerts():
        return []

    async def create_alert(document):
        submitted.append(document["payload"])
        return len(submitted)

    app.state.alert_service = AlertService(
        SimpleNamespace(list_alerts=list_alerts, create_alert=create_alert),
        builder,
        name_prefix="TEST::",
    )
    client = TestClient(app, base_url="http://browser.example.test")
    inputs = {"in_0": "自动", "in_1": 30, "in_2": 1}
    for enabled, price in PRICE_INPUTS:
        inputs.update({enabled: False, price: 0})
    inputs.update({key: False for pair in SIGNAL_INPUTS.values() for key in pair})
    inputs.update(dict.fromkeys(SIGNAL_DISTANCE_INPUTS.values(), 0))
    payload = {
        "resolution": "2",
        "symbol": "XAUUSD",
        "message": json.dumps(REQUIRED_WEBHOOK_PLACEHOLDERS),
        "conditions": [{"series": [{"study": "StrategyScript@fixture", "inputs": inputs}]}],
    }

    for url in ("http://192.0.2.10/first", "https://hooks.example.test/new?source=alerts", None):
        if url is None:
            payload.pop("web_hook")
        else:
            payload["web_hook"] = url
        settings.payload_file.write_text(json.dumps({"payload": payload}), encoding="utf-8")

        assert client.get("/api/tradingview/setup").json()["webhook_url"] == (url or "")
        assert client.post("/api/alerts", json={"prices": "4600"}).status_code == 200
        assert submitted[-1].get("web_hook") == url
        assert ("web_hook" in submitted[-1]) == (url is not None)


def test_webhook_url_is_empty_when_template_is_missing(tmp_path) -> None:
    assert AlertTemplateBuilder(tmp_path / "payload.json").webhook_url() == ""
