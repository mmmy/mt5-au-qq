from contextlib import closing
import csv
from datetime import datetime, timedelta, timezone
import sqlite3
import sys
from types import SimpleNamespace

import pytest

from scripts import sync_forexcom_xauusd as sync


UTC = timezone.utc


def candle(opened, close=4201.0):
    return dict(time=int(sync.server_epoch(opened)), open=4200.0, high=4202.0, low=4199.0,
                close=close, tick_volume=15, spread=9, real_volume=0)


class FakeMT5:
    TIMEFRAME_M2 = 2
    RES_E_NOT_FOUND = -4

    def __init__(self):
        self.server = "FOREX.comGlobal-Demo"
        self.rates = []
        self.requests = []
        self.fail_after = None
        self.error = (-10005, "IPC timeout")
        self.detached = False

    def initialize(self, *args, **kwargs):
        return True

    def account_info(self):
        return SimpleNamespace(server=self.server)

    def terminal_info(self):
        return SimpleNamespace(connected=True)

    def symbol_info(self, symbol):
        return SimpleNamespace(name=symbol, currency_base="USD", currency_profit="USD",
                               path=f"Gold/Silver - Spot\\{symbol}", select=True)

    def copy_rates_range(self, symbol, timeframe, start, end):
        self.requests.append((symbol, timeframe, start, end))
        if self.fail_after is not None and len(self.requests) > self.fail_after:
            return None
        return [rate for rate in self.rates if start <= rate["time"] <= end]

    def last_error(self):
        return self.error

    def shutdown(self):
        self.detached = True


def test_cli_exports_provider_metadata_and_upserts_existing_candles(monkeypatch, tmp_path):
    base = datetime(2025, 11, 24, tzinfo=UTC)
    terminal = FakeMT5()
    terminal.rates = [candle(base), candle(base + timedelta(days=7)), candle(base + timedelta(days=8))]
    output = tmp_path / "gold.csv"
    monkeypatch.setitem(sys.modules, "MetaTrader5", terminal)
    monkeypatch.setattr(sys, "argv", [
        "sync_forexcom_xauusd.py", "--start", "2025-11-24", "--end", "2025-12-02",
        "--database", str(tmp_path / "gold.db"), "--csv", str(output),
    ])

    assert sync.main() == 0
    terminal.rates[0]["close"] = 4200.5
    assert sync.main() == 0

    with output.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert [row["time_utc"] for row in rows] == ["2025-11-24T00:00:00Z", "2025-12-01T00:00:00Z"]
    assert rows[0]["time_mt5"] == "2025-11-24T02:00:00+02:00"
    assert rows[0]["close"] == "4200.5"
    assert rows[0]["source"] == "FOREX.com MT5"
    assert rows[0]["server"] == terminal.server
    assert rows[0]["minutes"] == "2"
    assert terminal.requests[0][3] + 1 == terminal.requests[1][2]
    assert terminal.detached


def test_incremental_sync_keeps_existing_coverage_and_excludes_the_forming_bar():
    now = datetime(2025, 12, 1, 0, 5, tzinfo=UTC)
    terminal = FakeMT5()
    series = (terminal.server, "XAUUSD", 2)
    prior = now.replace(minute=0)
    new_closed = now.replace(minute=2)
    forming = now.replace(minute=4)
    terminal.rates = [candle(prior, 4200.5), candle(new_closed), candle(forming)]
    args = SimpleNamespace(start=None, end=None, history_days=None)

    with closing(sqlite3.connect(":memory:")) as database:
        database.execute(sync.CREATE_CANDLES)
        with database:
            database.execute(sync.UPSERT_CANDLE, (*series, int(sync.server_epoch(prior)), 4200, 4202, 4199, 4201, 0, 0, 0))
        sync.sync_history(terminal, database, series, args, now)
        rows = database.execute("SELECT open_time, close FROM forexcom_candles ORDER BY open_time").fetchall()

    assert terminal.requests[0][2] == int(sync.server_epoch(prior - timedelta(days=2)))
    assert rows == [(int(sync.server_epoch(prior)), 4200.5), (int(sync.server_epoch(new_closed)), 4201.0)]


def test_later_page_error_rolls_back_earlier_chunks():
    start = datetime(2025, 11, 24, tzinfo=UTC)
    end = start + timedelta(days=8)
    terminal = FakeMT5()
    terminal.rates = [candle(start)]
    terminal.fail_after = 1
    args = SimpleNamespace(start=start, end=end, history_days=None)

    with closing(sqlite3.connect(":memory:")) as database:
        database.execute(sync.CREATE_CANDLES)
        with pytest.raises(sync.SyncError, match="IPC timeout"):
            sync.sync_history(terminal, database, (terminal.server, "XAUUSD", 2), args, end)
        assert database.execute("SELECT COUNT(*) FROM forexcom_candles").fetchone() == (0,)


def test_other_brokers_are_rejected_before_downloading():
    terminal = FakeMT5()
    terminal.server = "OtherBroker-Demo"

    with pytest.raises(sync.SyncError, match="Select a FOREX.com MT5 server"):
        sync.read_source(terminal, "XAUUSD")
    assert terminal.requests == []


def test_usd_settlement_alone_does_not_identify_spot_gold():
    future = SimpleNamespace(name="Gold Futures", currency_base="USD", currency_profit="USD",
                             path=r"CFD\Metals Futures\Gold Futures")
    silver = FakeMT5().symbol_info("XAGUSD")
    assert not sync.is_spot_gold_usd(future)
    assert not sync.is_spot_gold_usd(silver)


@pytest.mark.parametrize(("broker_wall", "utc_text"), [
    ("2026-10-30T23:58:00", "2026-10-30T20:58:00Z"),
    ("2026-11-06T23:58:00", "2026-11-06T21:58:00Z"),
])
def test_mt5_time_conversion_uses_american_dst(broker_wall, utc_text):
    raw = int(datetime.fromisoformat(broker_wall).replace(tzinfo=UTC).timestamp())
    assert sync.utc_text(raw) == utc_text
    assert sync.server_epoch(sync.as_utc(utc_text)) == raw
