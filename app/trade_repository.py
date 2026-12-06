from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app.errors import StrategyIssueNotFoundError, ValidationError
from app.models import (
    ACTIVE_STRATEGY_CATEGORIES,
    AlertHistoryItem,
    AlertItem,
    OrderItem,
    SignalItem,
    StrategyCategory,
    StrategyIssueAlertOption,
    StrategyIssueFields,
    StrategyIssueItem,
    StrategyIssueRequest,
)


TRADING_TIMEZONE = ZoneInfo("Asia/Shanghai")
STRATEGY_ISSUE_PRICE_EXISTS = """
    EXISTS (
        SELECT 1 FROM tv_alert_configs AS config, json_each(config.prices_json) AS price_option
        WHERE config.alert_id = :alert_id AND price_option.value = :price
    )
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def statistics_date_bounds(first_day: date, last_day: date, time_zone: ZoneInfo) -> tuple[datetime, datetime]:
    start = datetime.combine(first_day, time.min, tzinfo=time_zone)
    end = datetime.combine(last_day + timedelta(days=1), time.min, tzinfo=time_zone)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def strategy_issue_timestamp(value: datetime, *, end_of_minute: bool = False) -> str:
    try:
        utc = value.astimezone(timezone.utc)
        second, microsecond = (59, 999_999) if end_of_minute else (0, 0)
        return utc.replace(second=second, microsecond=microsecond).isoformat(timespec="microseconds")
    except (OverflowError, ValueError) as exc:
        raise ValidationError("问题时间超出支持范围") from exc


def strategy_issue_values(issue: StrategyIssueFields) -> dict[str, Any]:
    return {
        "category": issue.category or "",
        "category_is_retired": issue.category is not None and issue.category not in ACTIVE_STRATEGY_CATEGORIES,
        "price": issue.price,
        "occurred_at": strategy_issue_timestamp(issue.occurred_at),
        "description": issue.description,
        "cause": issue.cause,
        "alert_id": issue.alert_id,
        "resolved": issue.resolved,
    }


class TradeRepository:
    def __init__(self, database_file: Path) -> None:
        self.database_file = database_file

    def initialize(self) -> None:
        self.database_file.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS trade_signals (
                    signal_id TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    action TEXT NOT NULL,
                    status TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    error TEXT,
                    received_at TEXT NOT NULL,
                    executed_at TEXT,
                    hidden_at TEXT
                );

                CREATE TABLE IF NOT EXISTS trade_orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    signal_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    ticket INTEGER,
                    symbol TEXT NOT NULL,
                    volume REAL NOT NULL,
                    price REAL,
                    retcode INTEGER,
                    message TEXT,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY(signal_id) REFERENCES trade_signals(signal_id)
                );

                CREATE TABLE IF NOT EXISTS tv_alert_configs (
                    alert_id INTEGER PRIMARY KEY,
                    prices_json TEXT NOT NULL,
                    side TEXT NOT NULL,
                    valid_bars INTEGER NOT NULL,
                    start_time_ms INTEGER NOT NULL,
                    end_time_ms INTEGER NOT NULL,
                    resolution TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tv_alert_deletions (
                    alert_id INTEGER PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    resolution TEXT NOT NULL,
                    create_time TEXT,
                    email INTEGER,
                    deleted_at TEXT
                );

                CREATE TABLE IF NOT EXISTS strategy_issues (
                    id INTEGER PRIMARY KEY,
                    request_id TEXT NOT NULL UNIQUE,
                    category TEXT NOT NULL,
                    price TEXT NOT NULL,
                    occurred_at TEXT NOT NULL,
                    description TEXT NOT NULL,
                    cause TEXT NOT NULL DEFAULT '',
                    alert_id INTEGER,
                    resolved INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    deleted_at TEXT
                );

                CREATE TABLE IF NOT EXISTS runtime_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_trade_signals_received_at
                    ON trade_signals(received_at DESC);
                CREATE INDEX IF NOT EXISTS idx_trade_orders_signal_id
                    ON trade_orders(signal_id);
                CREATE INDEX IF NOT EXISTS idx_strategy_issues_occurred_at
                    ON strategy_issues(occurred_at DESC, id DESC);
                """
            )
            connection.execute("BEGIN IMMEDIATE")
            columns = {
                str(row["name"])
                for row in connection.execute("PRAGMA table_info(trade_signals)").fetchall()
            }
            if "hidden_at" not in columns:
                connection.execute("ALTER TABLE trade_signals ADD COLUMN hidden_at TEXT")
            if "client_id" not in columns:
                connection.execute("ALTER TABLE trade_signals ADD COLUMN client_id TEXT")
            if "parent_signal_id" not in columns:
                connection.execute("ALTER TABLE trade_signals ADD COLUMN parent_signal_id TEXT")
            alert_columns = {row["name"] for row in connection.execute("PRAGMA table_info(tv_alert_configs)")}
            for column in ("signal_settings_json", "valid_hours", "chart_snapshot_json", "symbol"):
                if column not in alert_columns:
                    connection.execute(f"ALTER TABLE tv_alert_configs ADD COLUMN {column} TEXT")
            if "email" not in alert_columns:
                connection.execute("ALTER TABLE tv_alert_configs ADD COLUMN email INTEGER")
            order_columns = {row["name"] for row in connection.execute("PRAGMA table_info(trade_orders)")}
            if "client_id" not in order_columns:
                connection.execute("ALTER TABLE trade_orders ADD COLUMN client_id TEXT NOT NULL DEFAULT 'A'")
            issue_columns = {row["name"] for row in connection.execute("PRAGMA table_info(strategy_issues)")}
            if "deleted_at" not in issue_columns:
                connection.execute("ALTER TABLE strategy_issues ADD COLUMN deleted_at TEXT")
            if "resolved" not in issue_columns:
                connection.execute("ALTER TABLE strategy_issues ADD COLUMN resolved INTEGER NOT NULL DEFAULT 0")
            if "cause" not in issue_columns:
                connection.execute("ALTER TABLE strategy_issues ADD COLUMN cause TEXT NOT NULL DEFAULT ''")

    def insert_fanout(self, *, signal_id: str, source: str, action: str, symbol: str,
                      payload: dict[str, Any], clients: list[tuple[str, str, bool]]) -> bool:
        """Persist the original signal and all client tasks in one transaction."""
        try:
            with self._connect() as connection:
                enabled = any(item[2] for item in clients)
                now = utc_now()
                connection.execute("""INSERT INTO trade_signals
                    (signal_id, source, action, status, symbol, payload_json, received_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (signal_id, source, action, "queued" if enabled else "blocked", symbol,
                     json.dumps(payload, ensure_ascii=False), now))
                for client_id, target_symbol, active in clients:
                    connection.execute("""INSERT INTO trade_signals
                        (signal_id, source, action, status, symbol, payload_json, received_at,
                         client_id, parent_signal_id, error)
                        VALUES (?, ?, ?, ?, ?, '{}', ?, ?, ?, ?)""",
                        (f"{signal_id}:{client_id}", source, action, "queued" if active else "blocked",
                         target_symbol, now, client_id, signal_id, None if active else "交易执行未启用"))
            return True
        except sqlite3.IntegrityError:
            return False

    def claim_signal(self, signal_id: str) -> bool:
        with self._connect() as connection:
            return connection.execute("UPDATE trade_signals SET status='running' WHERE signal_id=? AND status='queued'",
                                      (signal_id,)).rowcount == 1

    def recover_client_tasks(self, client_ids: list[str]) -> list[str]:
        with self._connect() as connection:
            rows = connection.execute("SELECT signal_id, status, client_id FROM trade_signals WHERE parent_signal_id IS NOT NULL AND status IN ('queued','running')").fetchall()
        queued = []
        for row in rows:
            if row["status"] == "running":
                self.update_signal_status(row["signal_id"], "failed", error="服务中断，交易结果不明确；需核对终端，不会自动重试")
            elif row["client_id"] not in client_ids:
                self.update_signal_status(row["signal_id"], "blocked", error="客户端配置已移除")
            else:
                queued.append(row["signal_id"])
        return queued

    def insert_signal(
        self,
        *,
        signal_id: str,
        source: str,
        action: str,
        status: str,
        symbol: str,
        payload: dict[str, Any],
    ) -> bool:
        try:
            with self._connect() as connection:
                connection.execute(
                    """
                    INSERT INTO trade_signals
                        (signal_id, source, action, status, symbol, payload_json, received_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (signal_id, source, action, status, symbol, json.dumps(payload, ensure_ascii=False), utc_now()),
                )
            return True
        except sqlite3.IntegrityError:
            return False

    def get_signal(self, signal_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM trade_signals WHERE signal_id = ?",
                (signal_id,),
            ).fetchone()
        return self._row_to_dict(row) if row else None

    def update_signal_status(self, signal_id: str, status: str, *, error: str | None = None) -> None:
        executed_at = utc_now() if status in {"success", "failed", "blocked", "expired", "ignored"} else None
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE trade_signals
                SET status = ?, error = ?, executed_at = COALESCE(?, executed_at)
                WHERE signal_id = ?
                """,
                (status, error, executed_at, signal_id),
            )
            row = connection.execute("SELECT parent_signal_id FROM trade_signals WHERE signal_id=?", (signal_id,)).fetchone()
            if row and row["parent_signal_id"]:
                parent = row["parent_signal_id"]
                children = connection.execute("SELECT client_id, status, error FROM trade_signals WHERE parent_signal_id=?", (parent,)).fetchall()
                statuses = {child["status"] for child in children}
                aggregate = ("running" if "running" in statuses else "queued" if "queued" in statuses
                             else "success" if statuses == {"success"} else "partial" if "success" in statuses
                             else "failed" if "failed" in statuses else "expired" if "expired" in statuses else "blocked")
                errors = "; ".join(f"{child['client_id']}: {child['error']}" for child in children if child["error"])
                connection.execute("UPDATE trade_signals SET status=?, error=?, executed_at=? WHERE signal_id=?",
                    (aggregate, errors or None, None if aggregate in {"running", "queued"} else utc_now(), parent))

    def list_signals(self, limit: int = 100) -> list[SignalItem]:
        safe_limit = min(max(limit, 1), 500)
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT signal_id, source, action, status, symbol, error, received_at, executed_at, payload_json
                FROM trade_signals
                WHERE hidden_at IS NULL AND parent_signal_id IS NULL
                ORDER BY received_at DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
            items = []
            for row in rows:
                item = self._row_to_dict(row)
                raw_payload = item.pop("payload_json")
                item["trigger_price"] = None
                item["exit_reason"] = None
                if item["source"] == "tradingview":
                    try:
                        payload = json.loads(raw_payload)
                        if isinstance(payload, dict) and item["action"] in {"close_long", "close_short"}:
                            item["exit_reason"] = (
                                "止损" if payload.get("alertMessage") == "__STOPLOSS" else "止盈"
                            )
                        raw_price = payload.get("price") if isinstance(payload, dict) else None
                        if isinstance(raw_price, (str, int, float)) and not isinstance(raw_price, bool):
                            price = str(raw_price).strip()
                            number = Decimal(price)
                            if number.is_finite() and number > 0:
                                item["trigger_price"] = price
                    except (ValueError, TypeError, InvalidOperation):
                        pass
                elif item["action"] in {"close_long", "close_short"}:
                    # Manual close signals do not carry TradingView metadata; by the
                    # configured rule, every close that is not a stop loss is take profit.
                    item["exit_reason"] = "止盈"
                children = connection.execute("SELECT client_id, status, symbol, error FROM trade_signals WHERE parent_signal_id=? ORDER BY client_id", (item["signal_id"],)).fetchall()
                item["executions"] = [self._row_to_dict(child) for child in children]
                items.append(SignalItem(**item))
        return items

    def clear_completed_signals(self) -> int:
        terminal_statuses = ("success", "partial", "failed", "blocked", "expired", "ignored")
        placeholders = ", ".join("?" for _ in terminal_statuses)
        with self._connect() as connection:
            cursor = connection.execute(
                f"""
                UPDATE trade_signals
                SET hidden_at = ?
                WHERE hidden_at IS NULL
                  AND parent_signal_id IS NULL
                  AND status IN ({placeholders})
                """,
                (utc_now(), *terminal_statuses),
            )
        return max(cursor.rowcount, 0)

    def list_queued_signal_ids(self) -> list[str]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT signal_id FROM trade_signals WHERE status = 'queued' ORDER BY received_at",
            ).fetchall()
        return [str(row["signal_id"]) for row in rows]

    def get_runtime_setting(self, key: str) -> str | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT value FROM runtime_settings WHERE key = ?",
                (key,),
            ).fetchone()
        return str(row["value"]) if row else None

    def set_runtime_setting(self, key: str, value: str) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO runtime_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (key, value, utc_now()),
            )

    def add_order(
        self,
        *,
        signal_id: str,
        action: str,
        ticket: int | None,
        symbol: str,
        volume: float,
        price: float | None,
        retcode: int | None,
        message: str | None,
        client_id: str = "A",
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO trade_orders
                    (signal_id, action, ticket, symbol, volume, price, retcode, message, created_at, client_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (signal_id, action, ticket, symbol, volume, price, retcode, message, utc_now(), client_id),
            )

    def list_orders(self, limit: int = 100) -> list[OrderItem]:
        safe_limit = min(max(limit, 1), 500)
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM trade_orders ORDER BY id DESC LIMIT ?",
                (safe_limit,),
            ).fetchall()
        return [OrderItem(**self._row_to_dict(row)) for row in rows]

    def trade_statistics(
        self, start_date: str, end_date: str, account: str | None = None, *, time_zone: ZoneInfo = TRADING_TIMEZONE
    ) -> dict[str, Any]:
        """Return successful close-signal statistics for inclusive local dates."""
        first_day = date.fromisoformat(start_date)
        last_day = date.fromisoformat(end_date)
        start, end = statistics_date_bounds(first_day, last_day, time_zone)
        with self._connect() as connection:
            rows = connection.execute(
                """
                WITH closes AS (
                    SELECT parent.signal_id, parent.action, parent.payload_json,
                           parent.received_at,
                           COALESCE(MIN(CASE WHEN child.status = 'success'
                               AND (? IS NULL OR child.client_id = ?) THEN child.executed_at END),
                               parent.executed_at, parent.received_at) AS executed_at,
                           COUNT(child.signal_id) AS child_count,
                           GROUP_CONCAT(CASE WHEN child.status = 'success' THEN child.client_id END) AS successful_clients
                    FROM trade_signals AS parent
                    LEFT JOIN trade_signals AS child ON child.parent_signal_id = parent.signal_id
                    WHERE parent.parent_signal_id IS NULL
                      AND parent.action IN ('close_long', 'close_short')
                      AND (parent.status IN ('success', 'partial') OR child.status = 'success')
                    GROUP BY parent.signal_id
                )
                SELECT * FROM closes
                WHERE julianday(executed_at) >= julianday(?) AND julianday(executed_at) < julianday(?)
                ORDER BY julianday(executed_at) DESC
                """,
                (account, account, start.isoformat(), end.isoformat()),
            ).fetchall()
            items: list[dict[str, Any]] = []
            for row in rows:
                try:
                    payload = json.loads(row["payload_json"] or "{}")
                except (TypeError, ValueError):
                    payload = {}
                stop = isinstance(payload, dict) and payload.get("alertMessage") == "__STOPLOSS"
                try:
                    timestamp = datetime.fromisoformat(row["executed_at"] or row["received_at"])
                    if timestamp.tzinfo is None:
                        timestamp = timestamp.replace(tzinfo=timezone.utc)
                    day = timestamp.astimezone(time_zone).date().isoformat()
                except (TypeError, ValueError):
                    continue
                clients = sorted(set((row["successful_clients"] or "").split(",")) - {""})
                if not row["child_count"]:
                    clients = ["A"]  # Single-terminal records created before fanout migration.
                if row["child_count"] and not clients:
                    continue
                if account and account not in clients:
                    continue
                items.append({"signal_id": row["signal_id"], "day": day, "reason": "止损" if stop else "止盈", "clients": clients})
        days: list[str] = []
        cursor = first_day
        while cursor <= last_day:
            days.append(cursor.isoformat())
            cursor += timedelta(days=1)
        daily = [{"date": day, "take_profit": sum(item["day"] == day and item["reason"] == "止盈" for item in items),
                  "stop_loss": sum(item["day"] == day and item["reason"] == "止损" for item in items), "net_profit": None} for day in days]
        return {
            "start_date": start_date, "end_date": end_date, "account": account,
            "net_profit": None, "profit_currency": None, "profit_available": False,
            "profit_status": "unavailable", "profit_by_currency": [],
            "take_profit_count": sum(item["reason"] == "止盈" for item in items),
            "stop_loss_count": sum(item["reason"] == "止损" for item in items),
            "total_signal_count": len(items), "daily": daily,
            "recent": items[:5], "recent_deals": [],
        }

    def close_order_reasons(self) -> dict[tuple[str, int], str]:
        """Match MT5 deal.order to the originating local close order, never by time/profit."""
        with self._connect() as connection:
            rows = connection.execute("""
                SELECT orders.client_id, orders.ticket, COALESCE(parent.payload_json, signals.payload_json) AS payload_json
                FROM trade_orders AS orders
                JOIN trade_signals AS signals ON signals.signal_id = orders.signal_id
                LEFT JOIN trade_signals AS parent ON parent.signal_id = signals.parent_signal_id
                WHERE orders.action IN ('close', 'close_long', 'close_short') AND orders.ticket IS NOT NULL
            """).fetchall()
        result = {}
        for row in rows:
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except (ValueError, TypeError):
                payload = {}
            result[(row["client_id"], int(row["ticket"]))] = (
                "止损" if isinstance(payload, dict) and payload.get("alertMessage") == "__STOPLOSS" else "止盈"
            )
        return result

    def upsert_alert_config(
        self,
        *,
        alert_id: int,
        prices: list[str],
        side: str,
        valid_bars: int,
        start_time_ms: int,
        end_time_ms: int,
        resolution: str,
        signal_settings: dict[str, Any] | None = None,
        valid_hours: str | None = None,
        email: bool | None = None,
        chart_snapshot: dict[str, Any] | None = None,
        symbol: str | None = None,
        create_time: str | None = None,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO tv_alert_configs
                    (alert_id, prices_json, side, valid_bars, start_time_ms, end_time_ms, resolution,
                     created_at, signal_settings_json, valid_hours, email, chart_snapshot_json, symbol)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(alert_id) DO UPDATE SET
                    prices_json = excluded.prices_json,
                    side = excluded.side,
                    valid_bars = excluded.valid_bars,
                    start_time_ms = excluded.start_time_ms,
                    end_time_ms = excluded.end_time_ms,
                    resolution = excluded.resolution,
                    signal_settings_json = COALESCE(excluded.signal_settings_json, tv_alert_configs.signal_settings_json),
                    valid_hours = COALESCE(excluded.valid_hours, tv_alert_configs.valid_hours),
                    email = COALESCE(excluded.email, tv_alert_configs.email),
                    chart_snapshot_json = COALESCE(excluded.chart_snapshot_json, tv_alert_configs.chart_snapshot_json),
                    symbol = COALESCE(excluded.symbol, tv_alert_configs.symbol)
                """,
                (
                    alert_id,
                    json.dumps(prices, ensure_ascii=False),
                    side,
                    valid_bars,
                    start_time_ms,
                    end_time_ms,
                    resolution,
                    create_time or utc_now(),
                    json.dumps(signal_settings, ensure_ascii=False) if signal_settings is not None else None,
                    valid_hours,
                    int(email) if email is not None else None,
                    json.dumps(chart_snapshot, ensure_ascii=False) if chart_snapshot is not None else None,
                    symbol,
                ),
            )

    def get_alert_configs(self, alert_ids: list[int]) -> dict[int, dict[str, Any]]:
        if not alert_ids:
            return {}
        placeholders = ", ".join("?" for _ in alert_ids)
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT * FROM tv_alert_configs WHERE alert_id IN ({placeholders})",
                alert_ids,
            ).fetchall()
        return {row["alert_id"]: self._decode_alert_config(row) for row in rows}

    def list_alert_history(self) -> list[AlertHistoryItem]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT history.alert_id, config.prices_json, config.side, config.valid_bars,
                       config.start_time_ms, config.end_time_ms, config.valid_hours,
                       config.signal_settings_json, config.chart_snapshot_json,
                       COALESCE(NULLIF(config.symbol, ''), deletion.symbol) AS symbol,
                       COALESCE(config.resolution, deletion.resolution) AS resolution,
                       COALESCE(config.email, deletion.email) AS email,
                       COALESCE(deletion.create_time, config.created_at) AS create_time,
                       deletion.deleted_at
                FROM (SELECT alert_id FROM tv_alert_configs UNION SELECT alert_id FROM tv_alert_deletions) AS history
                LEFT JOIN tv_alert_configs AS config USING (alert_id)
                LEFT JOIN tv_alert_deletions AS deletion USING (alert_id)
                ORDER BY julianday(COALESCE(deletion.create_time, config.created_at)) DESC, history.alert_id DESC
                """
            ).fetchall()
        history = []
        for row in rows:
            item = self._decode_alert_config(row)
            chart_snapshot = item.pop("chart_snapshot")
            item["symbol"] = item["symbol"] or (chart_snapshot or {}).get("symbol", "")
            history.append(AlertHistoryItem.model_validate(item))
        return history

    def remember_alerts(self, alerts: list[AlertItem]) -> None:
        if not alerts:
            return
        # The same metadata row retains the deletion time once TradingView confirms it.
        with self._connect() as connection:
            connection.executemany(
                """
                INSERT INTO tv_alert_deletions (alert_id, symbol, resolution, create_time, email)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(alert_id) DO NOTHING
                """,
                [(alert.alert_id, alert.symbol, alert.resolution, alert.create_time, alert.email) for alert in alerts],
            )

    def mark_alert_deleted(self, alert_id: int) -> None:
        with self._connect() as connection:
            connection.execute(
                "UPDATE tv_alert_deletions SET deleted_at = ? WHERE alert_id = ? AND deleted_at IS NULL",
                (utc_now(), alert_id),
            )

    def list_strategy_issue_alert_options(self) -> list[StrategyIssueAlertOption]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                """
                SELECT config.alert_id, config.prices_json, COALESCE(deletion.create_time, config.created_at) AS create_time
                FROM tv_alert_configs AS config
                LEFT JOIN tv_alert_deletions AS deletion USING (alert_id)
                ORDER BY julianday(COALESCE(deletion.create_time, config.created_at)) DESC, config.alert_id DESC
                """
            ).fetchall()
        options = []
        for row in rows:
            prices = json.loads(row["prices_json"])
            if prices:
                options.append(StrategyIssueAlertOption(
                    alert_id=row["alert_id"], create_time=row["create_time"], prices=prices,
                ))
        return options

    def create_strategy_issue(self, issue: StrategyIssueRequest) -> StrategyIssueItem | None:
        request_id = str(issue.request_id)
        values = strategy_issue_values(issue)
        with closing(self._connect()) as connection, connection:
            connection.execute(
                f"""
                INSERT INTO strategy_issues
                    (request_id, category, price, occurred_at, description, cause, alert_id, resolved, created_at)
                SELECT :request_id, :category, :price, :occurred_at, :description, :cause, :alert_id, :resolved, :created_at
                WHERE NOT :category_is_retired AND {STRATEGY_ISSUE_PRICE_EXISTS}
                ON CONFLICT(request_id) DO NOTHING
                """,
                {**values, "request_id": request_id, "created_at": utc_now()},
            )
            row = connection.execute("SELECT * FROM strategy_issues WHERE request_id = ?", (request_id,)).fetchone()
            if row and row["deleted_at"] is not None:
                raise StrategyIssueNotFoundError()
            if row is None and values["category_is_retired"]:
                raise ValidationError("该策略类别已停用，仅可保留在已有记录中。")
        return StrategyIssueItem.model_validate(dict(row)) if row else None

    def update_strategy_issue(self, issue_id: int, issue: StrategyIssueFields) -> StrategyIssueItem:
        values = strategy_issue_values(issue)
        for field in ("resolved", "cause"):
            if field not in issue.model_fields_set:
                values[field] = None
        with closing(self._connect()) as connection, connection:
            row = connection.execute(
                f"""
                UPDATE strategy_issues
                SET category = :category, price = :price, occurred_at = :occurred_at,
                    description = :description, alert_id = :alert_id,
                    resolved = COALESCE(:resolved, resolved), cause = COALESCE(:cause, cause)
                WHERE id = :issue_id AND deleted_at IS NULL
                    AND (NOT :category_is_retired OR category = :category)
                    AND {STRATEGY_ISSUE_PRICE_EXISTS}
                RETURNING *
                """,
                {**values, "issue_id": issue_id},
            ).fetchone()
            if row:
                return StrategyIssueItem.model_validate(dict(row))
            existing = connection.execute(
                "SELECT category FROM strategy_issues WHERE id = ? AND deleted_at IS NULL", (issue_id,),
            ).fetchone()
            if not existing:
                raise StrategyIssueNotFoundError()
            if values["category_is_retired"] and existing["category"] != values["category"]:
                raise ValidationError("该策略类别已停用，仅可保留在已有记录中。")
            raise ValidationError("请选择关联警报中保存的水平价。")

    def delete_strategy_issue(self, issue_id: int) -> None:
        with closing(self._connect()) as connection, connection:
            cursor = connection.execute(
                "UPDATE strategy_issues SET deleted_at = COALESCE(deleted_at, ?) WHERE id = ?",
                (utc_now(), issue_id),
            )
            if cursor.rowcount == 0:
                raise StrategyIssueNotFoundError()

    def list_strategy_issues(
        self,
        *,
        category: StrategyCategory | None,
        price: str | None,
        occurred_at: datetime | None,
        occurred_from: datetime | None = None,
        occurred_to: datetime | None = None,
    ) -> list[StrategyIssueItem]:
        occurred_minute = strategy_issue_timestamp(occurred_at)[:16] if occurred_at else None
        start = strategy_issue_timestamp(occurred_from) if occurred_from else None
        end = strategy_issue_timestamp(occurred_to, end_of_minute=True) if occurred_to else None
        if start is not None and end is not None and start > end:
            raise ValidationError("结束时间不能早于开始时间。")
        with closing(self._connect()) as connection:
            rows = connection.execute(
                """
                SELECT * FROM strategy_issues
                WHERE deleted_at IS NULL
                  AND (:category IS NULL OR category = :category)
                  AND (:price IS NULL OR price = :price)
                  AND (:occurred_minute IS NULL OR substr(occurred_at, 1, 16) = :occurred_minute)
                  AND (:start IS NULL OR occurred_at >= :start)
                  AND (:end IS NULL OR occurred_at <= :end)
                ORDER BY occurred_at DESC, id DESC
                """,
                {"category": category, "price": price, "occurred_minute": occurred_minute, "start": start, "end": end},
            ).fetchall()
        return [StrategyIssueItem.model_validate(dict(row)) for row in rows]

    def _decode_alert_config(self, row: sqlite3.Row) -> dict[str, Any]:
        item = self._row_to_dict(row)
        for column, field in (
            ("prices_json", "prices"),
            ("signal_settings_json", "signal_settings"),
            ("chart_snapshot_json", "chart_snapshot"),
        ):
            value = item.pop(column)
            item[field] = json.loads(value) if value is not None else None
        return item

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_file, timeout=10)
        connection.row_factory = sqlite3.Row
        return connection

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {key: row[key] for key in row.keys()}
