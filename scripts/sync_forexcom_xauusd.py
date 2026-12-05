"""Sync closed FOREX.com XAU/USD candles from a signed-in Windows MT5 terminal."""

from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
import csv
from datetime import datetime, timedelta, timezone
from importlib import import_module
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
from tempfile import NamedTemporaryFile
import time
from zoneinfo import ZoneInfo


UTC = timezone.utc
NEW_YORK = ZoneInfo("America/New_York")
SERVER_AHEAD_OF_NEW_YORK = timedelta(hours=7)
DATA_DIR = Path(__file__).resolve().parents[1] / "data"
TIMEFRAMES = {1: "M1", 2: "M2", 5: "M5", 15: "M15", 30: "M30", 60: "H1", 240: "H4"}
BAR_FIELDS = ("open", "high", "low", "close", "tick_volume", "spread", "real_volume")
CREATE_CANDLES = """
CREATE TABLE IF NOT EXISTS forexcom_candles (
    server TEXT NOT NULL,
    symbol TEXT NOT NULL,
    minutes INTEGER NOT NULL,
    open_time INTEGER NOT NULL,
    open REAL NOT NULL,
    high REAL NOT NULL,
    low REAL NOT NULL,
    close REAL NOT NULL,
    tick_volume INTEGER NOT NULL,
    spread INTEGER NOT NULL,
    real_volume INTEGER NOT NULL,
    PRIMARY KEY (server, symbol, minutes, open_time)
)
"""
UPSERT_CANDLE = """
INSERT INTO forexcom_candles VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(server, symbol, minutes, open_time) DO UPDATE SET
    open = excluded.open, high = excluded.high, low = excluded.low,
    close = excluded.close, tick_volume = excluded.tick_volume,
    spread = excluded.spread, real_volume = excluded.real_volume
"""
SERIES_FILTER = "WHERE server = ? AND symbol = ? AND minutes = ?"


class SyncError(RuntimeError):
    pass


def as_utc(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("use an ISO date or timestamp") from error
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def server_epoch(value: datetime) -> float:
    # FOREX.com MT5 numbers its bars on the server clock, which closes the day at 17:00 New York.
    offset = value.astimezone(NEW_YORK).utcoffset() + SERVER_AHEAD_OF_NEW_YORK
    return value.timestamp() + offset.total_seconds()


def server_datetime(timestamp: int) -> datetime:
    wall_time = datetime.fromtimestamp(timestamp, UTC).replace(tzinfo=None)
    new_york_time = (wall_time - SERVER_AHEAD_OF_NEW_YORK).replace(tzinfo=NEW_YORK)
    offset = new_york_time.utcoffset() + SERVER_AHEAD_OF_NEW_YORK
    return wall_time.replace(tzinfo=timezone(offset))


def utc_text(timestamp: int) -> str:
    return server_datetime(timestamp).astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def is_spot_gold_usd(symbol) -> bool:
    if symbol.currency_profit != "USD":
        return False
    if symbol.currency_base == "XAU":
        return True
    # FOREX.com uses USD as both currencies for its spot metals CFDs.
    group = symbol.path.partition("\\")[0].casefold()
    return group == "gold/silver - spot" and symbol.name.upper().split(".", 1)[0] == "XAUUSD"


def read_source(mt5, requested_symbol: str) -> tuple[str, str]:
    account = mt5.account_info()
    terminal = mt5.terminal_info()
    if account is None or terminal is None or not terminal.connected or not account.server:
        raise SyncError("Sign in to a FOREX.com account in the Windows MT5 terminal first.")
    server = account.server.strip()
    if not re.sub(r"[^a-z0-9]", "", server.casefold()).startswith("forexcom"):
        raise SyncError(f"Select a FOREX.com MT5 server. The terminal is connected to {server!r}.")

    symbol = mt5.symbol_info(requested_symbol)
    if symbol is None or not is_spot_gold_usd(symbol):
        candidates = [entry.name for entry in mt5.symbols_get() or () if is_spot_gold_usd(entry)]
        if candidates:
            raise SyncError(f"Pass the correct XAU/USD name with --symbol. Available: {', '.join(candidates)}.")
        raise SyncError(f"Server {server!r} does not list an accessible XAU/USD symbol.")
    if not symbol.select and not mt5.symbol_select(symbol.name, True):
        raise SyncError(f"Could not select {symbol.name}: {mt5.last_error()}")
    return server, symbol.name


def fetch_page(mt5, symbol: str, minutes: int, start: datetime, end: datetime, now: datetime):
    timeframe = getattr(mt5, f"TIMEFRAME_{TIMEFRAMES[minutes]}")
    # The terminal accepts inclusive bounds in its own timestamp scale.
    end_second = math.ceil(server_epoch(end)) - 1
    start_second = math.ceil(server_epoch(start))
    last_closed_open = server_epoch(now - timedelta(minutes=minutes))
    if start_second > end_second:
        return []

    rates = mt5.copy_rates_range(symbol, timeframe, start_second, end_second)
    if rates is None:
        code, message = mt5.last_error()
        if code == mt5.RES_E_NOT_FOUND:
            return []
        raise SyncError(f"MT5 history request {start.isoformat()} to {end.isoformat()} failed ({code}: {message}).")

    candles = []
    for rate in rates:
        opened = int(rate["time"])
        if not start_second <= opened <= min(end_second, last_closed_open):
            continue
        prices = tuple(float(rate[field]) for field in BAR_FIELDS[:4])
        opening, high, low, close = prices
        if not all(math.isfinite(price) and price > 0 for price in prices) or not (
            low <= min(opening, close) <= max(opening, close) <= high
        ):
            raise SyncError(f"MT5 returned invalid OHLC at {utc_text(opened)}.")
        counts = tuple(int(rate[field]) for field in BAR_FIELDS[4:])
        candles.append((opened, *prices, *counts))
    return candles


@contextmanager
def write_transaction(database: sqlite3.Connection):
    with database:
        database.execute("BEGIN IMMEDIATE")
        yield


def sync_history(mt5, database: sqlite3.Connection, series: tuple[str, str, int], args, now: datetime) -> None:
    server, symbol, minutes = series
    with write_transaction(database):
        latest, = database.execute(
            f"SELECT MAX(open_time) FROM forexcom_candles {SERIES_FILTER}", series
        ).fetchone()
        latest_utc = server_datetime(latest).astimezone(UTC) if latest is not None else None
        end = min(args.end, now) if args.end else now
        if args.start is not None:
            start = args.start
        elif args.history_days is not None:
            start = end - timedelta(days=args.history_days)
        elif latest_utc is None or latest_utc >= end:
            start = end - timedelta(days=365)
        else:
            start = latest_utc - timedelta(days=2)
        if start >= end:
            raise SyncError("The requested start must precede the end and the current time.")

        fetched = 0
        empty_pages = []
        page_start = start
        while page_start < end:
            page_end = min(page_start + timedelta(days=7), end)
            candles = fetch_page(mt5, symbol, minutes, page_start, page_end, now)
            account = mt5.account_info()
            if account is None or account.server.strip() != server:
                raise SyncError("The terminal disconnected or switched servers during the request. Retry the sync.")
            if candles:
                database.executemany(UPSERT_CANDLE, ((*series, *bar) for bar in candles))
                fetched += len(candles)
            else:
                empty_pages.append((page_start, page_end))
            page_start = page_end
        if not fetched:
            raise SyncError("The requested range returned no closed candles. Check the dates and MT5 history availability.")

        first, last = database.execute(
            f"SELECT MIN(open_time), MAX(open_time) FROM forexcom_candles {SERIES_FILTER} AND open_time >= ? AND open_time < ?",
            (*series, math.ceil(server_epoch(start)), math.ceil(server_epoch(end))),
        ).fetchone()

    for page_start, page_end in empty_pages:
        print(f"No closed candles returned for {page_start.isoformat()} to {page_end.isoformat()}.", file=sys.stderr)
    print(f"Received {fetched} candles from {series[0]} {symbol} {TIMEFRAMES[minutes]}.")
    print(f"Requested UTC [{start.isoformat()}, {end.isoformat()}).")
    print(f"Stored UTC range {utc_text(first)} to {utc_text(last)}.")


def export_csv(database: sqlite3.Connection, series: tuple[str, str, int], destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    count = 0
    try:
        with write_transaction(database):
            with NamedTemporaryFile(
                mode="w", encoding="utf-8", newline="", dir=destination.parent, delete=False
            ) as temporary:
                temporary_path = Path(temporary.name)
                writer = csv.writer(temporary)
                writer.writerow(("time_utc", "time_mt5", *BAR_FIELDS, "source", "server", "symbol", "minutes"))
                records = database.execute(
                    f"SELECT open_time, {', '.join(BAR_FIELDS)} FROM forexcom_candles {SERIES_FILTER} ORDER BY open_time",
                    series,
                )
                for timestamp, *fields in records:
                    writer.writerow((utc_text(timestamp), server_datetime(timestamp).isoformat(timespec="seconds"),
                                     *fields, "FOREX.com MT5", *series))
                    count += 1
            os.replace(temporary_path, destination)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    print(f"Exported {count} candles to {destination.resolve()}.")


def run_once(args) -> None:
    try:
        mt5 = import_module("MetaTrader5")
    except ImportError as error:
        raise SyncError("Install the project requirements on the Windows machine running MT5.") from error

    options = (str(args.terminal),) if args.terminal else ()
    if not mt5.initialize(*options, timeout=10000):
        raise SyncError(f"Could not connect to the Windows MT5 terminal: {mt5.last_error()}")
    try:
        server, symbol = read_source(mt5, args.symbol)
        series = server, symbol, args.minutes
        name = re.sub(r"[^a-z0-9]+", "-", f"{server}-{symbol}".casefold()).strip("-")
        destination = args.csv or DATA_DIR / f"forexcom_{name}_{TIMEFRAMES[args.minutes].lower()}.csv"
        if destination.resolve() == args.database.resolve():
            raise SyncError("Choose different paths for the CSV and SQLite database.")
        args.database.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(args.database, timeout=30)) as database:
            database.execute(CREATE_CANDLES)
            sync_history(mt5, database, series, args, datetime.now(UTC))
            export_csv(database, series, destination)
    finally:
        mt5.shutdown()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--terminal", type=Path, help="path to the FOREX.com terminal64.exe")
    parser.add_argument("--symbol", default="XAUUSD", help="exact MT5 symbol (default XAUUSD)")
    parser.add_argument("--minutes", type=int, choices=TIMEFRAMES, default=2, help="native MT5 period (default 2)")
    parser.add_argument("--start", type=as_utc, help="inclusive UTC ISO date or timestamp")
    parser.add_argument("--end", type=as_utc, help="exclusive UTC ISO date or timestamp")
    parser.add_argument("--history-days", type=int, help="backfill this many days (first sync defaults to 365)")
    parser.add_argument("--database", type=Path, default=DATA_DIR / "forexcom_history.db")
    parser.add_argument("--csv", type=Path, help="override the per-server CSV path under data/")
    parser.add_argument("--watch", action="store_true", help="run now and repeat hourly until Ctrl+C")
    args = parser.parse_args()
    if args.history_days is not None and args.history_days < 1:
        parser.error("--history-days must be positive")
    if args.start is not None and args.history_days is not None:
        parser.error("choose one of --start and --history-days")
    if args.watch and any(value is not None for value in (args.start, args.end, args.history_days)):
        parser.error("run historical backfills once before starting --watch")

    try:
        while True:
            try:
                run_once(args)
            except (OSError, sqlite3.Error, SyncError) as error:
                print(f"Sync failed: {error}", file=sys.stderr)
                if not args.watch:
                    return 1
            if not args.watch:
                return 0
            time.sleep(3600)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
