from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any, Literal, get_args
from uuid import UUID, uuid4

from pydantic import AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field, StrictBool


class SignalTimeframes(BaseModel):
    model_config = ConfigDict(extra="forbid")

    minute_5: StrictBool
    minute_2: StrictBool


class AlertSignalSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fractal: SignalTimeframes
    pinbar: SignalTimeframes
    pinbar_more: SignalTimeframes
    insidebar: SignalTimeframes
    engulfing: SignalTimeframes
    # Optional for compatibility with configurations saved before price distances.
    price_delta: float | None = Field(default=None, ge=0, strict=True, allow_inf_nan=False)
    entry_delta: float | None = Field(default=None, ge=0, strict=True, allow_inf_nan=False)
    stop_delta: float | None = Field(default=None, ge=0, strict=True, allow_inf_nan=False)


class CreateAlertRequest(BaseModel):
    prices: str = Field(min_length=1, max_length=1000)
    side: Literal["自动", "看多", "看空"] = "自动"
    valid_bars: int | None = Field(default=None, ge=1, le=10_000)
    valid_hours: Decimal | None = Field(default=None, gt=0, le=40_000)
    start_time_ms: int | None = Field(default=None, gt=0)
    resolution: Literal["1", "2", "3", "5", "15", "30", "60", "120", "240"] = "2"
    email: StrictBool = True
    signal_settings: AlertSignalSettings | None = None
    request_id: UUID = Field(default_factory=uuid4)


class AlertParameters(BaseModel):
    alert_id: int
    symbol: str
    resolution: str
    prices: list[str] | None = None
    side: str | None = None
    valid_bars: int | None = None
    start_time_ms: int | None = None
    end_time_ms: int | None = None
    valid_hours: str | None = None
    email: bool | None = None
    signal_settings: AlertSignalSettings | None = None


class AlertItem(AlertParameters):
    name: str
    active: bool
    create_time: str | None = None
    last_fire_time: str | None = None


class AlertHistoryItem(AlertParameters):
    active: bool | None = None
    create_time: str | None = None
    deleted_at: str | None = None


class CreateAlertResponse(BaseModel):
    created: bool
    prices: list[str]
    alert: AlertItem


class DeleteAlertResponse(BaseModel):
    deleted: bool
    alert_id: int


ActiveStrategyCategory = Literal["回调 · 5 分钟与 2 分钟共振", "突破"]
ACTIVE_STRATEGY_CATEGORIES = get_args(ActiveStrategyCategory)
StrategyCategory = Literal[
    ActiveStrategyCategory,
    "回调 · 30 分钟收盘形态确认与 2 分钟穿价后的分型",
]


def empty_strategy_category_as_none(value: Any) -> Any:
    return None if isinstance(value, str) and not value.strip() else value


OptionalStrategyCategory = Annotated[StrategyCategory | None, BeforeValidator(empty_strategy_category_as_none)]


class StrategyIssueFields(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    category: OptionalStrategyCategory = None
    price: str = Field(min_length=1, max_length=1000, strict=True)
    occurred_at: AwareDatetime
    description: str = Field(min_length=1, max_length=2000)
    cause: str = Field(default="", max_length=2000, strict=True)
    alert_id: int = Field(gt=0, le=9_223_372_036_854_775_807, strict=True)
    resolved: StrictBool = False


class StrategyIssueRequest(StrategyIssueFields):
    request_id: UUID = Field(default_factory=uuid4)


class StrategyIssueItem(BaseModel):
    id: int
    category: OptionalStrategyCategory
    price: str
    occurred_at: AwareDatetime
    description: str
    cause: str
    alert_id: int | None
    resolved: bool
    created_at: AwareDatetime


class StrategyIssueAlertOption(BaseModel):
    alert_id: int
    create_time: str
    prices: list[str]


class HealthResponse(BaseModel):
    status: str
    cookie_configured: bool
    payload_configured: bool


class TradeAction(StrEnum):
    OPEN_LONG = "open_long"
    OPEN_SHORT = "open_short"
    CLOSE_LONG = "close_long"
    CLOSE_SHORT = "close_short"
    REVERSE_TO_LONG = "reverse_to_long"
    REVERSE_TO_SHORT = "reverse_to_short"


class TradingViewWebhook(BaseModel):
    name: str
    side: str
    exchange: str = ""
    period: str = ""
    market_position: str = Field(alias="marketPosition")
    prev_market_position: str = Field(alias="prevMarketPosition")
    symbol: str
    price: str = ""
    timestamp: str
    size: str = ""
    position_size: str = Field(default="", alias="positionSize")
    order_id: str = Field(default="", alias="id")
    alert_message: str = Field(default="", alias="alertMessage")
    comment: str = ""
    qty_type: str = Field(default="", alias="qtyType")


class WebhookResponse(BaseModel):
    accepted: bool
    duplicate: bool
    signal_id: str
    action: str
    status: str


class SignalItem(BaseModel):
    signal_id: str
    source: str
    action: str
    status: str
    symbol: str
    trigger_price: str | None = None
    exit_reason: str | None = None
    error: str | None = None
    received_at: str
    executed_at: str | None = None
    executions: list[dict[str, Any]] = Field(default_factory=list)


class ClearSignalsResponse(BaseModel):
    cleared: int


class OrderItem(BaseModel):
    id: int
    signal_id: str
    action: str
    ticket: int | None = None
    symbol: str
    volume: float
    price: float | None = None
    retcode: int | None = None
    message: str | None = None
    created_at: str
    client_id: str = "A"


class TradeStatistics(BaseModel):
    start_date: str
    end_date: str
    net_profit: float | None = None
    profit_currency: str | None = None
    profit_available: bool = False
    history_available: bool = False
    profit_status: str = "unavailable"
    profit_by_currency: list[dict[str, Any]] = Field(default_factory=list)
    profit_currency_missing_clients: list[str] = Field(default_factory=list)
    take_profit_count: int = 0
    stop_loss_count: int = 0
    total_signal_count: int = 0
    daily: list[dict[str, Any]] = Field(default_factory=list)
    recent: list[dict[str, Any]] = Field(default_factory=list)
    recent_deals: list[dict[str, Any]] = Field(default_factory=list)
    closed_deal_count: int = 0
    account: str | None = None


class Mt5Status(BaseModel):
    initialized: bool
    connected: bool
    terminal_trade_allowed: bool
    account_trade_allowed: bool
    account_trade_expert: bool
    demo_account: bool
    account_trade_mode: Literal["demo", "contest", "real", "unknown"] = "unknown"
    server: str | None = None
    login_masked: str | None = None
    symbol: str
    symbol_available: bool
    bid: float | None = None
    ask: float | None = None
    volume_min: float | None = None
    volume_max: float | None = None
    volume_step: float | None = None
    owned_long_positions: int = 0
    owned_short_positions: int = 0
    error: str | None = None


class ClientRuntimeStatus(BaseModel):
    client_id: str
    enabled: bool
    volume: float
    max_volume: float | None = None
    mt5: Mt5Status


class ClientVolumeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    volume: float = Field(gt=0, strict=True, allow_inf_nan=False)


class ClientVolumeResponse(BaseModel):
    client_id: str
    volume: float
    max_volume: float | None = None
    message: str


class EmergencyStopRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    emergency_sl_distance: float = Field(ge=0, strict=True, allow_inf_nan=False)


class EmergencyStopResponse(EmergencyStopRequest):
    message: str


class TradingRuntimeStatus(BaseModel):
    enabled: bool
    webhook_url: str
    volume: float
    max_volume: float | None = None
    emergency_sl_distance: float
    demo_only: bool
    mt5: Mt5Status
    clients: list[ClientRuntimeStatus] = Field(default_factory=list)


class TradingViewSetupResponse(BaseModel):
    webhook_url: str
    message: str


class TradingToggleResponse(BaseModel):
    enabled: bool
    message: str


class ManualActionResponse(BaseModel):
    accepted: bool
    signal_id: str
    action: TradeAction
    status: Literal["queued"]


class ErrorDetail(BaseModel):
    code: str
    message: str


JsonObject = dict[str, Any]
