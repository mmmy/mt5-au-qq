from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID

from app.alert_template import SIGNAL_DISTANCE_INPUTS, AlertTemplateBuilder, decimal_to_string, parse_prices
from app.errors import AlertNotFoundError, TemplateError, TradingViewError, ValidationError
from app.chart_snapshot import chart_snapshot
from app.models import AlertHistoryItem, AlertItem, AlertSignalSettings, CreateAlertResponse, DeleteAlertResponse
from app.trade_repository import TradeRepository
from app.tradingview import TradingViewClient


class AlertService:
    def __init__(
        self,
        client: TradingViewClient,
        template_builder: AlertTemplateBuilder,
        *,
        name_prefix: str,
        repository: TradeRepository | None = None,
    ) -> None:
        self.client = client
        self.template_builder = template_builder
        self.name_prefix = name_prefix
        self.repository = repository
        self._mutation_lock = asyncio.Lock()

    def get_signal_settings(self) -> AlertSignalSettings:
        saved = self.repository.get_runtime_setting("alert_signal_settings") if self.repository else None
        if saved is not None:
            settings = AlertSignalSettings.model_validate_json(saved)
            if any(getattr(settings, field) is None for field in SIGNAL_DISTANCE_INPUTS):
                return self._complete_signal_settings(settings, self.template_builder.signal_settings())
            return settings
        return self.template_builder.signal_settings()

    @staticmethod
    def _complete_signal_settings(settings: AlertSignalSettings, defaults: AlertSignalSettings) -> AlertSignalSettings:
        return settings.model_copy(update={
            field: getattr(defaults, field)
            for field in SIGNAL_DISTANCE_INPUTS if getattr(settings, field) is None
        })

    def save_signal_settings(self, settings: AlertSignalSettings) -> AlertSignalSettings:
        if self.repository is None:
            raise TemplateError("信号配置存储不可用")
        self.template_builder.signal_settings()
        settings = self._complete_signal_settings(settings, self.get_signal_settings())
        self.repository.set_runtime_setting("alert_signal_settings", settings.model_dump_json())
        return settings

    async def list_alerts(self) -> list[AlertItem]:
        alerts = await self.client.list_alerts()
        project_alerts = [self._to_alert_item(item) for item in alerts if self._is_project_alert(item)]
        if self.repository:
            configs = self.repository.get_alert_configs([item.alert_id for item in project_alerts])
            self.repository.remember_alerts([item for item in project_alerts if item.alert_id not in configs])
            project_alerts = [self._enrich_alert(item, configs.get(item.alert_id)) for item in project_alerts]
        project_alerts.sort(key=lambda item: item.create_time or "", reverse=True)
        return project_alerts

    async def list_alert_history(self) -> list[AlertHistoryItem]:
        try:
            current_alerts = await self.list_alerts()
        except TradingViewError:
            current_alerts = []
        if self.repository is None:
            return [AlertHistoryItem.model_validate(alert, from_attributes=True) for alert in current_alerts]

        current_status = {alert.alert_id: alert.active for alert in current_alerts}
        return [
            alert.model_copy(update={"active": False if alert.deleted_at else current_status.get(alert.alert_id)})
            for alert in self.repository.list_alert_history()
        ]

    async def create_alert(
        self,
        raw_prices: str,
        request_id: UUID,
        *,
        side: str = "自动",
        valid_bars: int | None = None,
        valid_hours: Decimal | None = None,
        start_time_ms: int | None = None,
        resolution: str = "2",
        email: bool = True,
        signal_settings: AlertSignalSettings | None = None,
    ) -> CreateAlertResponse:
        prices = parse_prices(raw_prices)
        price_strings = [decimal_to_string(price) for price in prices]
        name = self.name_prefix + request_id.hex

        async with self._mutation_lock:
            existing = await self._find_by_name(name)
            if existing is not None:
                if self.repository:
                    config = self.repository.get_alert_configs([existing.alert_id]).get(existing.alert_id)
                    existing = self._enrich_alert(existing, config)
                return CreateAlertResponse(created=False, prices=price_strings, alert=existing)

            template = self.template_builder.build(
                prices,
                name=name,
                side=side,
                valid_bars=valid_bars,
                valid_hours=valid_hours,
                start_time_ms=start_time_ms,
                resolution=resolution,
                email=email,
                signal_settings=(
                    self._complete_signal_settings(signal_settings, self.get_signal_settings())
                    if signal_settings is not None else self.get_signal_settings()
                ),
            )
            settings = self.template_builder.strategy_settings(template)
            signal_snapshot = self.template_builder.signal_settings_from_template(template)
            try:
                chart_inputs_snapshot = chart_snapshot(template)
            except ValidationError:
                # Keep existing alert creation compatible with older templates.
                chart_inputs_snapshot = None
            requested_hours = decimal_to_string(valid_hours) if valid_hours is not None else None
            alert_id = await self.client.create_alert(template)
            if alert_id is None:
                created_alert = await self._find_by_name(name)
                if created_alert is None:
                    raise TradingViewError("TradingView 已接受请求，但没有返回可确认的警报 ID")
            else:
                created_alert = self._alert_from_template(alert_id, template)

            created_alert = created_alert.model_copy(
                update={
                    "prices": price_strings,
                    "signal_settings": signal_snapshot,
                    "valid_hours": requested_hours,
                    "resolution": settings.resolution,
                    "side": settings.side,
                    "valid_bars": settings.valid_bars,
                    "start_time_ms": settings.start_time_ms,
                    "end_time_ms": settings.end_time_ms,
                    "email": email,
                }
            )
            if self.repository:
                self.repository.upsert_alert_config(
                    alert_id=created_alert.alert_id,
                    prices=price_strings,
                    side=settings.side,
                    valid_bars=settings.valid_bars,
                    start_time_ms=settings.start_time_ms,
                    end_time_ms=settings.end_time_ms,
                    resolution=settings.resolution,
                    signal_settings=signal_snapshot.model_dump(mode="json"),
                    valid_hours=requested_hours,
                    email=email,
                    chart_snapshot=chart_inputs_snapshot,
                    symbol=created_alert.symbol,
                    create_time=created_alert.create_time,
                )

            return CreateAlertResponse(created=True, prices=price_strings, alert=created_alert)

    async def get_chart_snapshot(self, alert_id: int) -> dict[str, Any]:
        # Check current ownership even when a local snapshot exists.
        alerts = await self.client.list_alerts()
        raw = next((a for a in alerts if str(a.get("alert_id")) == str(alert_id) and self._is_project_alert(a)), None)
        if raw is None:
            raise AlertNotFoundError()
        config = self.repository.get_alert_configs([alert_id]).get(alert_id) if self.repository else None
        if config and config.get("chart_snapshot"):
            return config["chart_snapshot"]
        # Older records may still carry the full snapshot in TradingView's response.
        # Never rebuild a historical alert from today's template/default settings.
        return chart_snapshot(raw)

    async def delete_alert(self, alert_id: int) -> DeleteAlertResponse:
        async with self._mutation_lock:
            alerts = await self.list_alerts()
            alert = next((item for item in alerts if item.alert_id == alert_id), None)
            if alert is None:
                raise AlertNotFoundError()
            if self.repository:
                self.repository.remember_alerts([alert])
            await self.client.delete_alerts([alert_id])
            if self.repository:
                self.repository.mark_alert_deleted(alert_id)
        return DeleteAlertResponse(deleted=True, alert_id=alert_id)

    async def _find_by_name(self, name: str) -> AlertItem | None:
        alerts = await self.client.list_alerts()
        for item in alerts:
            if item.get("name") == name and self._is_project_alert(item):
                return self._to_alert_item(item)
        return None

    def _is_project_alert(self, item: dict[str, Any]) -> bool:
        name = item.get("name")
        return isinstance(name, str) and name.startswith(self.name_prefix)

    @staticmethod
    def _to_alert_item(item: dict[str, Any]) -> AlertItem:
        try:
            alert_id = int(item.get("alert_id"))
        except (TypeError, ValueError) as exc:
            raise TradingViewError("TradingView 警报数据缺少有效 ID") from exc
        return AlertItem(
            alert_id=alert_id,
            name=str(item.get("name") or ""),
            active=bool(item.get("active")),
            symbol=AlertService._normalize_symbol(item.get("symbol")),
            resolution=str(item.get("resolution") or ""),
            create_time=AlertService._optional_string(item.get("create_time")),
            last_fire_time=AlertService._optional_string(item.get("last_fire_time")),
            email=AlertService._optional_bool(item.get("email")),
        )

    @staticmethod
    def _normalize_symbol(raw_symbol: Any) -> str:
        if not isinstance(raw_symbol, str):
            return ""
        encoded = raw_symbol[1:] if raw_symbol.startswith("=") else raw_symbol
        try:
            parsed = json.loads(encoded)
        except json.JSONDecodeError:
            return raw_symbol
        if isinstance(parsed, dict) and isinstance(parsed.get("symbol"), str):
            return parsed["symbol"]
        return raw_symbol

    @staticmethod
    def _optional_string(value: Any) -> str | None:
        return str(value) if value is not None else None

    @staticmethod
    def _optional_bool(value: Any) -> bool | None:
        return bool(value) if type(value) in (bool, int) else None

    @staticmethod
    def _enrich_alert(alert: AlertItem, config: dict[str, Any] | None) -> AlertItem:
        if not config:
            return alert
        return alert.model_copy(
            update={
                "prices": config.get("prices"),
                "signal_settings": AlertSignalSettings.model_validate(config["signal_settings"]) if config.get("signal_settings") is not None else None,
                "valid_hours": config.get("valid_hours"),
                "side": config.get("side"),
                "valid_bars": config.get("valid_bars"),
                "start_time_ms": config.get("start_time_ms"),
                "end_time_ms": config.get("end_time_ms"),
                "resolution": str(config.get("resolution") or alert.resolution),
                "email": AlertService._optional_bool(config.get("email")),
            }
        )

    @staticmethod
    def _alert_from_template(alert_id: int, template: dict[str, Any]) -> AlertItem:
        payload = template["payload"]
        resolution = payload.get("resolution")
        if not resolution:
            conditions = payload.get("conditions") or []
            if conditions:
                resolution = conditions[0].get("resolution")
        return AlertItem(
            alert_id=alert_id,
            name=str(payload.get("name") or ""),
            active=bool(payload.get("active", True)),
            symbol=AlertService._normalize_symbol(payload.get("symbol")),
            resolution=str(resolution or ""),
            create_time=datetime.now(timezone.utc).isoformat(),
            last_fire_time=None,
            email=AlertService._optional_bool(payload.get("email")),
        )
