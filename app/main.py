from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import FastAPI, HTTPException, Path, Query, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import AwareDatetime
from starlette.types import ASGIApp, Receive, Scope, Send

from app.alert_service import AlertService
from app.alert_template import AlertTemplateBuilder
from app.browser_sync import BrowserBridge, router as browser_sync_router
from app.config import Settings
from app.errors import AppError
from app.models import (
    AlertHistoryItem,
    AlertItem,
    AlertSignalSettings,
    ClearSignalsResponse,
    ClientVolumeRequest,
    ClientVolumeResponse,
    CreateAlertRequest,
    CreateAlertResponse,
    DeleteAlertResponse,
    EmergencyStopRequest,
    EmergencyStopResponse,
    HealthResponse,
    ManualActionResponse,
    OrderItem,
    SignalItem,
    StrategyCategory,
    StrategyIssueAlertOption,
    StrategyIssueFields,
    StrategyIssueItem,
    StrategyIssueRequest,
    TradeAction,
    TradingRuntimeStatus,
    TradingToggleResponse,
    TradingViewSetupResponse,
    TradingViewWebhook,
    TradeStatistics,
    WebhookResponse,
)
from app.multi_trading_service import MultiTradingService
from app.trade_repository import TRADING_TIMEZONE, TradeRepository
from app.tradingview import TradingViewClient


TRADINGVIEW_WEBHOOK_PATH = "/api/webhooks/tradingview"
StrategyIssueId = Annotated[int, Path(gt=0, le=9_223_372_036_854_775_807)]


class PublicAccess:
    def __init__(self, app: ASGIApp, management_ips: frozenset[str]) -> None:
        self.app = app
        self.management_ips = management_ips | {"127.0.0.1", "::1"}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            client = scope.get("client")
            can_manage = client is not None and client[0] in self.management_ips
            is_webhook = (
                scope["type"] == "http"
                and scope["method"] == "POST"
                and scope["path"] == TRADINGVIEW_WEBHOOK_PATH
            )
            if not can_manage and not is_webhook:
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await Response(status_code=404)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def cache_control_for_path(path: str) -> str | None:
    if path == "/" or path == "/index.html" or path.startswith("/api/"):
        return "no-store"
    if path.startswith("/static/"):
        return "no-cache, must-revalidate"
    return None


def create_app(settings: Settings | None = None) -> FastAPI:
    app_settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        repository = TradeRepository(app_settings.database_file)
        repository.initialize()
        client = TradingViewClient(
            app_settings.cookie_file,
            origin=app_settings.tradingview_origin,
            timeout_seconds=app_settings.request_timeout_seconds,
        )
        template_builder = AlertTemplateBuilder(app_settings.payload_file)
        app.state.alert_template_builder = template_builder
        app.state.alert_service = AlertService(
            client,
            template_builder,
            name_prefix=app_settings.alert_name_prefix,
            repository=repository,
        )
        app.state.trading_service = MultiTradingService(repository, app_settings)
        app.state.browser_bridge = BrowserBridge(app_settings.database_file, app.state.alert_service)
        app.state.trading_service.start()
        try:
            yield
        finally:
            try:
                await app.state.browser_bridge.shutdown()
            finally:
                app.state.trading_service.stop()

    app = FastAPI(title="MT5 AU QQ", version="0.1.0", lifespan=lifespan)
    app.state.settings = app_settings
    app.include_router(browser_sync_router)
    if app_settings.management_allowed_ips:
        app.add_middleware(PublicAccess, management_ips=app_settings.management_allowed_ips)

    @app.middleware("http")
    async def add_cache_control_header(request: Request, call_next):
        response = await call_next(request)
        cache_control = cache_control_for_path(request.url.path)
        if cache_control:
            response.headers["Cache-Control"] = cache_control
        return response

    @app.exception_handler(AppError)
    async def handle_app_error(_request: Request, error: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=error.status_code,
            content={"detail": {"code": error.code, "message": error.message}},
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_request: Request, error: RequestValidationError) -> JSONResponse:
        # Invalid floats (NaN/Infinity) cannot be echoed in a JSON error response.
        details = [
            {key: item[key] for key in ("type", "loc", "msg")}
            for item in error.errors()
        ]
        return JSONResponse(status_code=422, content={"detail": details})

    @app.get("/api/alerts", response_model=list[AlertItem])
    async def list_alerts(request: Request) -> list[AlertItem]:
        return await request.app.state.alert_service.list_alerts()

    @app.get("/api/alerts/history", response_model=list[AlertHistoryItem])
    async def list_alert_history(request: Request) -> list[AlertHistoryItem]:
        return await request.app.state.alert_service.list_alert_history()

    @app.post("/api/alerts", response_model=CreateAlertResponse)
    async def create_alert(data: CreateAlertRequest, request: Request) -> CreateAlertResponse:
        return await request.app.state.alert_service.create_alert(
            data.prices,
            data.request_id,
            side=data.side,
            valid_bars=data.valid_bars,
            valid_hours=data.valid_hours,
            start_time_ms=data.start_time_ms,
            resolution=data.resolution,
            email=data.email,
            signal_settings=data.signal_settings,
        )

    @app.get("/api/alerts/signal-settings", response_model=AlertSignalSettings)
    async def get_signal_settings(request: Request) -> AlertSignalSettings:
        return request.app.state.alert_service.get_signal_settings()

    @app.put("/api/alerts/signal-settings", response_model=AlertSignalSettings)
    async def save_signal_settings(data: AlertSignalSettings, request: Request) -> AlertSignalSettings:
        return request.app.state.alert_service.save_signal_settings(data)

    @app.delete("/api/alerts/{alert_id}", response_model=DeleteAlertResponse)
    async def delete_alert(alert_id: int, request: Request) -> DeleteAlertResponse:
        return await request.app.state.alert_service.delete_alert(alert_id)

    @app.get("/api/strategy-issues/alert-options", response_model=list[StrategyIssueAlertOption])
    def strategy_issue_alert_options(request: Request) -> list[StrategyIssueAlertOption]:
        return request.app.state.trading_service.repository.list_strategy_issue_alert_options()

    @app.get("/api/strategy-issues", response_model=list[StrategyIssueItem])
    def list_strategy_issues(
        request: Request,
        category: StrategyCategory | None = None,
        price: str | None = Query(default=None, min_length=1, max_length=1000),
        occurred_at: AwareDatetime | None = None,
        occurred_from: AwareDatetime | None = None,
        occurred_to: AwareDatetime | None = None,
    ) -> list[StrategyIssueItem]:
        return request.app.state.trading_service.repository.list_strategy_issues(
            category=category, price=price, occurred_at=occurred_at, occurred_from=occurred_from, occurred_to=occurred_to,
        )

    @app.post("/api/strategy-issues", response_model=StrategyIssueItem, status_code=status.HTTP_201_CREATED)
    def create_strategy_issue(data: StrategyIssueRequest, request: Request) -> StrategyIssueItem:
        issue = request.app.state.trading_service.repository.create_strategy_issue(data)
        if issue is None:
            raise HTTPException(status_code=400, detail="请选择关联警报中保存的水平价。")
        return issue

    @app.put("/api/strategy-issues/{issue_id}", response_model=StrategyIssueItem)
    def update_strategy_issue(issue_id: StrategyIssueId, data: StrategyIssueFields, request: Request) -> StrategyIssueItem:
        return request.app.state.trading_service.repository.update_strategy_issue(issue_id, data)

    @app.delete("/api/strategy-issues/{issue_id}", status_code=status.HTTP_204_NO_CONTENT)
    def delete_strategy_issue(issue_id: StrategyIssueId, request: Request) -> Response:
        request.app.state.trading_service.repository.delete_strategy_issue(issue_id)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.get("/api/health", response_model=HealthResponse)
    async def health(request: Request) -> HealthResponse:
        current_settings: Settings = request.app.state.settings
        return HealthResponse(
            status="ok",
            cookie_configured=current_settings.cookie_file.is_file() and current_settings.cookie_file.stat().st_size > 0,
            payload_configured=current_settings.payload_file.is_file() and current_settings.payload_file.stat().st_size > 0,
        )

    @app.post(
        TRADINGVIEW_WEBHOOK_PATH,
        response_model=WebhookResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    async def tradingview_webhook(data: TradingViewWebhook, request: Request) -> WebhookResponse:
        return request.app.state.trading_service.ingest_webhook(data)

    @app.get("/api/tradingview/setup", response_model=TradingViewSetupResponse)
    async def tradingview_setup(request: Request) -> TradingViewSetupResponse:
        template: AlertTemplateBuilder = request.app.state.alert_template_builder
        return TradingViewSetupResponse(webhook_url=template.webhook_url(), message=template.webhook_message())

    @app.get("/api/trading/status", response_model=TradingRuntimeStatus)
    async def trading_status(request: Request) -> TradingRuntimeStatus:
        webhook_url = request.app.state.alert_template_builder.webhook_url()
        return await request.app.state.trading_service.runtime_status(webhook_url=webhook_url)

    @app.put("/api/trading/emergency-stop", response_model=EmergencyStopResponse)
    async def set_emergency_stop(data: EmergencyStopRequest, request: Request) -> EmergencyStopResponse:
        return request.app.state.trading_service.set_emergency_stop(data.emergency_sl_distance)

    @app.put("/api/trading/clients/{client_id}/volume", response_model=ClientVolumeResponse)
    async def set_client_volume(client_id: str, data: ClientVolumeRequest, request: Request) -> ClientVolumeResponse:
        return await request.app.state.trading_service.set_client_volume(client_id, data.volume)

    @app.post("/api/trading/clients/{client_id}/enable", response_model=TradingToggleResponse)
    async def enable_client(client_id: str, request: Request):
        return await request.app.state.trading_service.toggle_client(client_id, True)

    @app.post("/api/trading/clients/{client_id}/disable", response_model=TradingToggleResponse)
    async def disable_client(client_id: str, request: Request):
        return await request.app.state.trading_service.toggle_client(client_id, False)

    @app.post(
        "/api/mt5/actions/{action}",
        response_model=ManualActionResponse,
        status_code=status.HTTP_202_ACCEPTED,
    )
    async def manual_mt5_action(action: TradeAction, request: Request, client_id: str | None = None) -> ManualActionResponse:
        return request.app.state.trading_service.submit_manual_action(action, client_id=client_id)

    @app.get("/api/trade-signals", response_model=list[SignalItem])
    async def trade_signals(request: Request, limit: int = Query(default=100, ge=1, le=500)) -> list[SignalItem]:
        return request.app.state.trading_service.repository.list_signals(limit)

    @app.get("/api/trade-signals/{signal_id}/payload")
    async def trade_signal_payload(signal_id: str, request: Request) -> dict[str, str]:
        signal = request.app.state.trading_service.repository.get_signal(signal_id)
        if (
            signal is None
            or signal["source"] != "tradingview"
            or signal["parent_signal_id"] is not None
            or signal["hidden_at"] is not None
        ):
            raise HTTPException(status_code=404, detail="找不到这条 TradingView 信号记录。")
        return {"payload_json": signal["payload_json"]}

    @app.post("/api/trade-signals/clear", response_model=ClearSignalsResponse)
    async def clear_trade_signals(request: Request) -> ClearSignalsResponse:
        cleared = request.app.state.trading_service.repository.clear_completed_signals()
        return ClearSignalsResponse(cleared=cleared)

    @app.get("/api/trade-orders", response_model=list[OrderItem])
    async def trade_orders(request: Request, limit: int = Query(default=100, ge=1, le=500)) -> list[OrderItem]:
        return request.app.state.trading_service.repository.list_orders(limit)

    @app.get("/api/trade-statistics", response_model=TradeStatistics)
    async def trade_statistics(
        request: Request,
        start_date: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
        end_date: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
        account: str | None = Query(default=None, pattern=r"^[A-Za-z0-9_-]{1,32}$"),
        time_zone: str | None = Query(default=None, max_length=128),
    ) -> TradeStatistics:
        try:
            display_zone = TRADING_TIMEZONE if time_zone is None else ZoneInfo(time_zone)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise HTTPException(status_code=400, detail="时区必须是有效的 IANA 时区名称") from exc
        today = datetime.now(display_zone).date()
        try:
            end = date.fromisoformat(end_date) if end_date else today
            start = date.fromisoformat(start_date) if start_date else end - timedelta(days=6)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="日期必须使用 YYYY-MM-DD 格式") from exc
        if start > end:
            raise HTTPException(status_code=400, detail="开始日期不能晚于结束日期")
        if end > today:
            raise HTTPException(status_code=400, detail="结束日期不能晚于今天")
        if (end - start).days > 365:
            raise HTTPException(status_code=400, detail="统计范围不能超过 366 天")
        service: MultiTradingService = request.app.state.trading_service
        if account is not None and account not in service.workers:
            raise HTTPException(status_code=404, detail="未知 MT5 客户端")
        return TradeStatistics(**await service.trade_statistics(
            start.isoformat(), end.isoformat(), account, time_zone=display_zone
        ))

    app.mount("/static", StaticFiles(directory=app_settings.static_dir), name="static")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(app_settings.static_dir / "index.html")

    return app


app = create_app()
