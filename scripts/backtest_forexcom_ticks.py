"""Replay the saved alert through FOREX.com Bid quotes and compare signal timing."""

from __future__ import annotations

import argparse
from collections import defaultdict
import csv
from dataclasses import asdict, dataclass, fields
from datetime import datetime
import gzip
import json
from math import isfinite
from pathlib import Path

from scripts.backtest_forexcom_strategy import (
    Bar, HistoricalOrders, Level, MINUTE, Parameters, ROOT, Series, Trade,
    iso, load_series, signal_bars, write_csv,
)


@dataclass(frozen=True, slots=True)
class Quote:
    timestamp: int
    bid: float
    ask: float


def load_quotes(path: Path, native: Series, server: str, p: Parameters) -> dict[int, list[Quote]]:
    groups = defaultdict(list)
    previous = None
    with gzip.open(path, "rt", encoding="utf-8", newline="") as file:
        for row in csv.DictReader(file):
            if (row["server"], row["symbol"]) != (server, "XAUUSD"):
                raise ValueError("Tick broker or symbol does not match the native candles.")
            quote = Quote(int(row["time_utc_ms"]), float(row["bid"]), float(row["ask"]))
            if not (isfinite(quote.bid) and isfinite(quote.ask) and 0 < quote.bid <= quote.ask):
                raise ValueError(f"Invalid quote at {iso(quote.timestamp)}.")
            if previous is not None and quote.timestamp < previous:
                raise ValueError("Ticks must be in broker order.")
            previous = quote.timestamp
            groups[quote.timestamp // (2 * MINUTE) * (2 * MINUTE)].append(quote)
    if not groups:
        raise ValueError("The tick file is empty.")
    first_bar, last_bar = min(groups), max(groups)
    if first_bar > p.start or previous < p.end(2) + 2 * MINUTE:
        raise ValueError("Ticks must cover the alert interval and the candle that opens at expiration.")
    native_window = {bar.start: bar for bar in native.bars if first_bar <= bar.start <= last_bar}
    if groups.keys() != native_window.keys():
        raise ValueError("Tick data omits or adds candles inside the native M2 history window.")
    for opened, ticks in groups.items():
        bar = native_window[opened]
        bids = [tick.bid for tick in ticks]
        if (bids[0], max(bids), min(bids), bids[-1]) != (bar.open, bar.high, bar.low, bar.close):
            raise ValueError(f"Tick Bid OHLC disagrees with the native M2 candle at {iso(opened)}.")
    return dict(groups)


def replay_ticks(series, groups, p, live_from, *, live_signals):
    orders = HistoricalOrders(p)
    diagnostics = []
    for bar, close_levels, signals in signal_bars(series, p, live_from=live_from if live_signals else None):
        if bar.start > p.end(2) and not (orders.position or orders.next_entry):
            break
        ticks = groups.get(bar.start)
        if not ticks:
            if bar.end > p.start:
                break
            orders.levels, orders.previous_signals = close_levels, signals
            continue

        # Both the opening print and ticks before alert creation contribute to candle extremes.
        high = low = ticks[0].bid
        opening_levels = orders.levels if p.active(bar, 2) else (Level(), Level())
        submitted = []
        tested_long = tested_short = None
        for index, quote in enumerate(ticks):
            high, low = max(high, quote.bid), min(low, quote.bid)
            is_close = index == len(ticks) - 1
            timestamp = bar.end if is_close else quote.timestamp
            if timestamp < live_from:
                continue
            orders.fill_market(bar, quote.bid, quote.timestamp)
            if orders.position:
                order = orders.position.order
                if quote.bid * order.side <= order.stop * order.side:
                    orders.exit(bar, quote.bid, "stop", quote.timestamp)
            running = Bar(bar.start, bar.end, ticks[0].bid, high, low, quote.bid)
            submitted.extend(orders.submit_at(running, close_levels if is_close else opening_levels, timestamp))
            if orders.pending[1] is not None:
                tested_long = orders.pending[1][0]
            if orders.pending[-1] is not None:
                tested_short = orders.pending[-1][0]
        orders.levels, orders.previous_signals = close_levels, signals
        if p.active(bar, 2):
            diagnostics.append({
                "bar_utc": iso(bar.start), "ticks": len(ticks), "bid_low": low, "bid_high": high,
                "ask_low": min(tick.ask for tick in ticks),
                "support": close_levels[0].price or "", "resistance": close_levels[1].price or "",
                "raw_long": signals[0].raw, "raw_short": signals[1].raw,
                "entry_long": signals[0].entry, "entry_short": signals[1].entry,
                "last_tested_long": tested_long, "last_tested_short": tested_short,
                "submitted": "+".join("long" if order.side == 1 else "short" for order in submitted),
            })
    return orders, diagnostics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", required=True, type=Path)
    parser.add_argument("--ticks", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--server", default="FOREX.comGlobal-Demo 531")
    parser.add_argument("--data-dir", default=ROOT / "data", type=Path)
    args = parser.parse_args()
    try:
        record = json.loads(args.snapshot.read_text(encoding="utf-8-sig"))
        snapshot = record.get("chart_snapshot", record)
        p = Parameters.from_snapshot(snapshot)
        series = load_series(args.data_dir, args.server, p)
        groups = load_quotes(args.ticks, series[2], args.server, p)
        live_from = p.start
        if record.get("created_at"):
            live_from = max(live_from, round(datetime.fromisoformat(record["created_at"]).timestamp() * 1000))
        report = {
            "alert_id": record.get("alert_id"), "pine_version": snapshot["pine_version"],
            "server": args.server, "symbol": "XAUUSD",
            "start_utc": iso(p.start), "end_utc": iso(p.end(2)), "live_from_utc": iso(live_from),
            "quote_count": sum(map(len, groups.values())), "verified_m2_candles": len(groups),
            "first_quote_utc": iso(groups[min(groups)][0].timestamp),
            "last_quote_utc": iso(groups[max(groups)][-1].timestamp),
            "execution": "MT5 Bid quotes in source order, market fills at next quote, stop fills at first crossing quote, zero costs",
            "modes": {},
        }
        trades, diagnostics = [], []
        for mode, live_signals in (("historical_signals", False), ("realtime_signals", True)):
            orders, rows = replay_ticks(series, groups, p, live_from, live_signals=live_signals)
            if not rows:
                raise ValueError("The alert interval has no replayed candles.")
            trades.extend({"mode": mode, **asdict(trade)} for trade in orders.trades)
            diagnostics.extend({"mode": mode, **row} for row in rows)
            report["modes"][mode] = {
                "active_bars": len(rows), "closed_trades": len(orders.trades),
                "raw_long": sum(bool(row["raw_long"]) for row in rows),
                "raw_short": sum(bool(row["raw_short"]) for row in rows),
                "entry_long": sum(bool(row["entry_long"]) for row in rows),
                "entry_short": sum(bool(row["entry_short"]) for row in rows),
                "gross_price_points": round(sum(trade.gross_price_points for trade in orders.trades), 9),
                "open_position": asdict(orders.position) if orders.position else None,
                "pending_entry": asdict(orders.next_entry) if orders.next_entry else None,
                "pending_exit": orders.next_close,
            }
        args.output.mkdir(parents=True, exist_ok=True)
        rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        (args.output / "summary.json").write_text(rendered, encoding="utf-8")
        write_csv(args.output / "trades.csv", ["mode", *(field.name for field in fields(Trade))], trades)
        write_csv(args.output / "signals.csv", list(diagnostics[0]), diagnostics)
        print(rendered, end="")
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"Tick replay failed: {error}\n")


if __name__ == "__main__":
    main()
