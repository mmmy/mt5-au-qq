"""Replay strategy.pine on closed, native FOREX.com MT5 candles without a trading connection."""

from __future__ import annotations

import argparse
from bisect import bisect_right
import csv
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timezone
import json
from math import inf, isfinite
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
TIMEFRAMES = {2: "m2", 5: "m5", 15: "m15", 30: "m30", 60: "h1", 240: "h4"}
# Order matters when several shapes occur on the same bar.
SHAPE_INPUTS = (67, 70, 75, 80, 83)
MINUTE = 60_000
SOURCE = "FOREX.com MT5"


def iso(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp / 1000, timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class Parameters:
    start: int
    bars: int
    side: str
    quantity: float
    levels: tuple[float, ...]
    price_delta: float
    entry_delta: float
    stop_delta: float
    shapes_5m: tuple[bool, ...]
    shapes_2m: tuple[bool, ...]
    pinbar_long_shadow: float
    pinbar_short_shadow: float
    more_long_shadow: float
    more_upper_shadow: float
    engulf_three: bool

    @classmethod
    def from_snapshot(cls, snapshot: dict) -> Parameters:
        if (snapshot["schema"], snapshot["symbol"], str(snapshot["resolution"])) != (1, "FOREXCOM:XAUUSD", "2"):
            raise ValueError("A schema 1 FOREXCOM:XAUUSD 2-minute snapshot is required.")
        inputs = snapshot["inputs"]

        def read(index, kinds):
            key = f"in_{index}"
            value = inputs[key]
            if type(value) not in kinds or (type(value) in (int, float) and not isfinite(value)):
                raise ValueError(f"Invalid snapshot input {key}")
            return value

        def number(index):
            return read(index, (int, float))

        def flag(index):
            return read(index, (bool,))

        levels = [number(index + 1) if flag(index) else 0 for index in range(4, 64, 3)]
        result = cls(
            read(2, (int,)), read(1, (int,)), read(0, (str,)), number(3),
            tuple(sorted(price for price in levels if price > 0)),
            number(64), number(65), number(66),
            tuple(flag(index) for index in SHAPE_INPUTS),
            tuple(flag(index + 1) for index in SHAPE_INPUTS),
            number(73), number(74), number(78), number(79), flag(86),
        )
        if result.side not in ("自动", "看多", "看空") or result.bars <= 0 or result.quantity <= 0:
            raise ValueError("Invalid snapshot side, duration or quantity.")
        if min(result.price_delta, result.entry_delta, result.stop_delta) < 0:
            raise ValueError("Price distances must be nonnegative.")
        return result

    def end(self, minutes: int) -> int:
        return self.start + self.bars * minutes * MINUTE

    def active(self, bar: Bar, minutes: int) -> bool:
        return bar.end > self.start and bar.start <= self.end(minutes)


@dataclass(frozen=True)
class Bar:
    start: int
    end: int
    open: float
    high: float
    low: float
    close: float

    @property
    def body_top(self) -> float:
        return max(self.open, self.close)

    @property
    def body_bottom(self) -> float:
        return min(self.open, self.close)

    def body_third(self, side: int) -> float:
        third = abs(self.close - self.open) / 3
        return round(self.body_bottom + third if side == 1 else self.body_top - third, 9)


def load_bars(path: Path, timeframe: int, server: str) -> list[Bar]:
    bars = []
    with path.open(encoding="utf-8-sig", newline="") as file:
        for row in csv.DictReader(file):
            if (row["source"], row["server"], row["symbol"], int(row["minutes"])) != (SOURCE, server, "XAUUSD", timeframe):
                raise ValueError(f"Unexpected broker, instrument or timeframe in {path}")
            time = datetime.fromisoformat(row["time_utc"])
            if time.utcoffset() is None:
                raise ValueError(f"Missing UTC offset in {path}")
            start = int(time.timestamp() * 1000)
            bar = Bar(start, start + timeframe * MINUTE, *(float(row[key]) for key in ("open", "high", "low", "close")))
            if not all(isfinite(price) for price in (bar.open, bar.high, bar.low, bar.close)):
                raise ValueError(f"Non-finite OHLC value in {path} at {time}")
            if bar.low > bar.body_bottom or bar.high < bar.body_top or (bars and bar.start < bars[-1].end):
                raise ValueError(f"Invalid OHLC or overlapping candle in {path} at {time}")
            bars.append(bar)
    if not bars:
        raise ValueError(f"Empty K-line file: {path}")
    return bars


def shape_flags(bars: list[Bar], index: int, side: int, p: Parameters) -> tuple[bool, ...]:
    flags, _ = shape_flags_and_extreme(bars, index, side, p)
    return flags


def shape_flags_and_extreme(bars: list[Bar], index: int, side: int, p: Parameters) -> tuple[tuple[bool, ...], float]:
    bar = bars[index]
    prev = bars[index - 1] if index >= 1 else None
    prev2 = bars[index - 2] if index >= 2 else None
    prev3 = bars[index - 3] if index >= 3 else None
    # Mirror prices to share long/short comparisons. PBM and 2-bar engulfing
    # are intentionally asymmetric in the Pine source.
    lower = (lambda candle: candle.low) if side == 1 else (lambda candle: -candle.high)
    upper = (lambda candle: candle.high) if side == 1 else (lambda candle: -candle.low)
    up = bar.close * side > bar.open * side
    fractal = bool(prev2 and up and upper(prev) < upper(prev2) and lower(prev) < lower(prev2)
                   and upper(bar) > upper(prev) and lower(bar) > lower(prev)
                   and prev.close * side < prev2.open * side < bar.close * side)
    span = bar.high - bar.low
    upper_wick = round(bar.high - bar.body_top, 9)
    lower_wick = round(bar.body_bottom - bar.low, 9)
    upper_ratio = round(upper_wick / span, 9) if span else 0
    lower_ratio = round(lower_wick / span, 9) if span else 0
    major, minor = (lower_ratio, upper_ratio) if side == 1 else (upper_ratio, lower_ratio)
    pinbar = major > p.pinbar_long_shadow and 0 < minor < p.pinbar_short_shadow
    pinbar_more = upper_wick < p.more_upper_shadow and lower_ratio > p.more_long_shadow
    inside = bool(prev2 and prev.high <= prev2.high and prev.low >= prev2.low
                  and prev.body_top <= prev2.body_top and prev.body_bottom >= prev2.body_bottom
                  and (bar.close > prev2.body_top if side == 1 else bar.close < prev2.body_bottom))
    engulf_two = bool(prev and up and prev.close * side < prev.open * side
                      and bar.open * side <= prev.close * side
                      and (bar.close >= prev.open if side == 1 else bar.close < prev.open))
    engulf_three = bool(p.engulf_three and prev3 and up and prev.close * side > prev.open * side
                        and prev2.close * side < prev2.open * side
                        and prev.open * side <= prev3.close * side and bar.close * side > prev2.open * side)
    flags = (fractal, pinbar, pinbar_more, inside, engulf_two or engulf_three)
    # A minimum in the mirrored prices selects the maximum high for shorts.
    if inside or engulf_three:
        pattern_extreme = min(lower(bar), lower(prev), lower(prev2))
    elif fractal or engulf_two:
        pattern_extreme = min(lower(bar), lower(prev))
    else:
        pattern_extreme = lower(bar)
    return flags, pattern_extreme


@dataclass(frozen=True)
class Level:
    price: float = 0
    equal_opposite: bool = False

    def touches(self, bar: Bar, delta: float) -> bool:
        # In Pine v6 the comparisons against na are false before applying `not`.
        return self.price > 0 and (self.equal_opposite or bar.high >= self.price - delta and bar.low <= self.price + delta)


def levels(thirty_bar: Bar, p: Parameters) -> tuple[Level, Level]:
    long_filter, short_filter = thirty_bar.body_third(1), thirty_bar.body_third(-1)
    support = next((price for price in reversed(p.levels) if price <= long_filter), 0)
    resistance = next((price for price in p.levels if price >= short_filter), 0)
    return Level(support, support == resistance), Level(resistance, support == resistance)


class Series:
    def __init__(self, bars: list[Bar]):
        self.bars = bars
        self.starts = [bar.start for bar in bars]
        self.ends = {bar.end: bar for bar in bars}

    def at(self, timestamp: int, offset: int = 0) -> int:
        # Historical lookahead_on joins on the chart bar's open. The optional
        # history offset applies to the requested series, including across gaps.
        return bisect_right(self.starts, timestamp) - 1 - offset


class LevelsAtClose:
    def __init__(self, thirty: Series, p: Parameters, minutes: int):
        self.thirty, self.p, self.minutes = thirty, p, minutes
        self.current = Level(), Level()

    def update(self, bar: Bar) -> tuple[Level, Level]:
        thirty = self.thirty.ends.get(bar.end)
        if not self.p.active(bar, self.minutes):
            self.current = Level(), Level()
        elif thirty is not None:
            self.current = levels(thirty, self.p)
        return self.current


def crossed(bar: Bar, level: Level, side: int) -> bool:
    return bar.close * side < level.price * side < bar.open * side


def description(flags: tuple[bool, ...], enabled: tuple[bool, ...], side: int, prefix: str) -> str:
    names = ("底分型" if side == 1 else "顶分型", "PB", "PBM", "IB", "吞没")
    return next((prefix + name for name, present, allowed in zip(names, flags, enabled) if present and allowed), "")


@dataclass
class SignalState:
    last_cross: float = -inf
    last_cross_fractal: float = -inf
    last_five_signal: float = -inf
    last_five_message: str = ""
    last_raw: float = -inf
    last_raw_message: str = ""
    last_hour_confluence: float = -inf
    confluence_extreme: float = inf


@dataclass(frozen=True)
class Signal:
    raw: str = ""
    entry: str = ""


def signal_at(index, bar, side, level, flags, five, higher, confluence_extreme, confirmed_h4, state, p):
    if crossed(bar, level, side):
        state.last_cross = index
    if flags[0] and index - state.last_cross < 3:
        state.last_cross_fractal = index
    five_cross_age, five_message = five
    if five_message:
        state.last_five_signal, state.last_five_message = index, five_message

    (close15, shapes15), (close30, shapes30), (close60, shapes60) = higher
    same15 = close15 and any(shapes15)
    same30 = close30 and any(shapes30)
    same60 = close60 and any(shapes60)
    if same30 and same60 and confluence_extreme is not None:
        state.last_hour_confluence = index
        state.confluence_extreme = confluence_extreme

    if p.side == ("看空" if side == 1 else "看多"):
        return Signal()
    two_message = description(flags, p.shapes_2m, side, "2")
    raw = ""
    if five_cross_age < 5 and index - state.last_five_signal <= 3 and two_message and level.touches(bar, p.price_delta):
        raw = f"{state.last_five_message}+{two_message}"
    elif close30:
        # Pine's long branch deliberately reads the unshifted H1 fractal here.
        three_bar_shape = (shapes60[0] if side == 1 else shapes30[0]) or shapes30[3] or shapes30[4]
        one_bar_shape = shapes30[1] or shapes30[2]
        age = index - state.last_cross_fractal
        if (three_bar_shape and age < 36) or (one_bar_shape and age < 6):
            raw = "30m形态+2m跌穿支撑后底分型" if side == 1 else "30m形态+2m涨穿阻力后顶分型"
    if raw:
        state.last_raw, state.last_raw_message = index, raw

    entry = ""
    if (level.price > 0 and confirmed_h4 and index - state.last_hour_confluence <= 240
            and confirmed_h4.body_third(side) * side >= level.price * side
            and state.confluence_extreme < level.price * side):
        entry = "30m+1h多头共振+4h站上价格线" if side == 1 else "30m+1h空头共振+4h站下价格线"
    elif ((same15 and same30 and index - state.last_raw <= 45)
          or (same60 and (same15 or same30) and index - state.last_raw <= 90)):
        entry = state.last_raw_message
    return Signal(raw, entry)


def five_minute_values(series: Series, thirty: Series, side: int, p: Parameters):
    level_state = LevelsAtClose(thirty, p, 5)
    last_cross = -inf
    values = []
    for index, bar in enumerate(series.bars):
        level = level_state.update(bar)[side == -1]
        if crossed(bar, level, side):
            last_cross = index
        message = ""
        if level.touches(bar, p.price_delta):
            message = description(shape_flags(series.bars, index, side, p), p.shapes_5m, side, "5m")
        values.append((index - last_cross, message))
    return values


@dataclass(frozen=True)
class Entry:
    side: int
    level: float
    message: str
    submitted: str
    stop: float
    target: float | None


@dataclass(frozen=True)
class Position:
    order: Entry
    time: str
    price: float


@dataclass(frozen=True)
class Trade:
    side: str
    level: float
    signal: str
    submitted_utc: str
    entry_utc: str
    entry_price: float
    initial_stop: float
    target_trigger: float | None
    exit_bar_utc: str
    exit_price: float
    reason: str
    quantity: float
    gross_price_points: float
    exit_utc: str | None = None


class HistoricalOrders:
    def __init__(self, p: Parameters):
        self.p = p
        self.position: Position | None = None
        self.next_entry: Entry | None = None
        self.next_close = False
        self.used = {1: set(), -1: set()}
        self.levels = (Level(), Level())
        self.previous_signals = (Signal(), Signal())
        self.pending = {1: None, -1: None}
        self.trades: list[Trade] = []
        self.both_sides_submitted = 0

    def exit(self, bar: Bar, price: float, reason: str, timestamp: int | None = None):
        position = self.position
        order = position.order
        self.trades.append(Trade(
            "long" if order.side == 1 else "short", order.level, order.message, order.submitted,
            position.time, position.price, order.stop, order.target, iso(bar.start), price, reason, self.p.quantity,
            round((price - position.price) * order.side * self.p.quantity, 9),
            iso(timestamp) if timestamp is not None else None,
        ))
        self.position = None

    def fill_market(self, bar: Bar, price: float, timestamp: int):
        if self.next_close and self.position:
            self.exit(bar, price, "target", timestamp)
        self.next_close = False
        if self.next_entry:
            if self.position:
                # strategy.order nets the fixed quantity against an opposite position.
                self.exit(bar, price, "opposite_order", timestamp)
            else:
                self.position = Position(self.next_entry, iso(timestamp), price)
            self.next_entry = None

    def fill(self, bar: Bar):
        self.fill_market(bar, bar.open, bar.start)
        if self.position:
            order = self.position.order
            adverse = bar.low if order.side == 1 else bar.high
            if adverse * order.side <= order.stop * order.side:
                fill_price = min(bar.open, order.stop) if order.side == 1 else max(bar.open, order.stop)
                self.exit(bar, fill_price, "stop")

    def submit(self, bar: Bar, current_levels: tuple[Level, Level], signals: tuple[Signal, Signal]) -> list[Entry]:
        submitted = self.submit_at(bar, current_levels, bar.end)
        self.levels, self.previous_signals = current_levels, signals
        return submitted

    def submit_at(self, bar: Bar, current_levels: tuple[Level, Level], timestamp: int) -> list[Entry]:
        if self.position:
            order = self.position.order
            high_or_low = bar.high if order.side == 1 else bar.low
            self.next_close = bool(order.target and order.target > 0 and high_or_low * order.side >= order.target * order.side)

        submitted = []
        for index, side in enumerate((1, -1)):
            level, other = current_levels[index], current_levels[1 - index]
            same_position = self.position and self.position.order.side == side
            if same_position or not level.price or level.price in self.used[side] or level.price != self.levels[index].price:
                self.pending[side] = None
                continue
            previous = self.previous_signals[index].entry
            if previous and self.pending[side] is None:
                self.pending[side] = (round(level.price + side * self.p.entry_delta, 9), previous)
            adverse = bar.low if side == 1 else bar.high
            pending = self.pending[side]
            if pending is None or adverse * side >= pending[0] * side:
                continue
            self.used[side].add(level.price)
            target = round(other.price - side * self.p.price_delta, 9) if other.price and not level.equal_opposite else None
            submitted.append(Entry(side, level.price, pending[1], iso(timestamp),
                                   round(bar.close - side * self.p.stop_delta, 9), target))

        if submitted:
            # Resolve simultaneous historical OCA market submissions in Pine's source order.
            self.next_entry = submitted[0]
        self.both_sides_submitted += len(submitted) == 2
        return submitted


def signal_bars(series: dict[int, Series], p: Parameters, *, live_from: int | None = None):
    thirty, h4, two = series[30], series[240], series[2]
    level_state = LevelsAtClose(thirty, p, 2)
    states = [SignalState(), SignalState()]
    five = [five_minute_values(series[5], thirty, side, p) for side in (1, -1)]
    shape_cache = {minutes: [[shape_flags_and_extreme(series[minutes].bars, i, side, p)
                              for i in range(len(series[minutes].bars))] for side in (1, -1)]
                   for minutes in (15, 30, 60)}
    hour_so_far = None
    for index, bar in enumerate(two.bars):
        use_live = live_from is not None and bar.end > live_from
        current_levels = level_state.update(bar)
        five_index = series[5].at(bar.end - 1 if use_live else bar.start, offset=1)
        h4_index = h4.at(bar.start, offset=1)
        hour = series[60]
        hour_index = hour.at(bar.start)
        if live_from is not None and hour_index >= 0:
            opened = hour.bars[hour_index]
            if hour_so_far is None or hour_so_far.start != opened.start:
                hour_so_far = Bar(opened.start, opened.end, bar.open, bar.high, bar.low, bar.close)
            else:
                hour_so_far = Bar(opened.start, opened.end, hour_so_far.open,
                                  max(hour_so_far.high, bar.high), min(hour_so_far.low, bar.low), bar.close)
        signals = []
        for offset, side in enumerate((1, -1)):
            higher = []
            confirmed_pattern_extremes = []
            for minutes in (15, 30, 60):
                current = series[minutes]
                higher_index = current.at(bar.start)
                if higher_index < 0:
                    higher.append((False, (False,) * 5))
                    continue
                confirmed = current.bars[higher_index].end == bar.end
                flags, pattern_extreme = shape_cache[minutes][offset][higher_index]
                if minutes in (30, 60) and confirmed:
                    confirmed_pattern_extremes.append(pattern_extreme)
                if use_live and minutes == 60 and not confirmed:
                    # The 30m branch of Pine can inspect the still open hourly candle.
                    history = current.bars[max(0, higher_index - 3):higher_index] + [hour_so_far]
                    flags = shape_flags(history, len(history) - 1, side, p)
                higher.append((confirmed, flags))
            confluence_extreme = min(confirmed_pattern_extremes) if len(confirmed_pattern_extremes) == 2 else None
            signals.append(signal_at(
                index, bar, side, current_levels[offset], shape_flags(two.bars, index, side, p),
                five[offset][five_index] if five_index >= 0 else (inf, ""), higher,
                confluence_extreme, h4.bars[h4_index] if h4_index >= 0 else None, states[offset], p,
            ))
        yield bar, current_levels, tuple(signals)


def replay(series: dict[int, Series], p: Parameters):
    orders = HistoricalOrders(p)
    diagnostics = []
    for bar, current_levels, signals in signal_bars(series, p):
        orders.fill(bar)
        if bar.start > p.end(2) and orders.position is None:
            break
        submitted = orders.submit(bar, current_levels, tuple(signals))
        if p.active(bar, 2):
            diagnostics.append({
                "bar_utc": iso(bar.start), "low": bar.low, "high": bar.high,
                "support": current_levels[0].price or "", "resistance": current_levels[1].price or "",
                "raw_long": signals[0].raw, "raw_short": signals[1].raw,
                "entry_long": signals[0].entry, "entry_short": signals[1].entry,
                "wait_long": orders.pending[1][0] if orders.pending[1] else "",
                "wait_short": orders.pending[-1][0] if orders.pending[-1] else "",
                "submitted": "+".join("long" if order.side == 1 else "short" for order in submitted),
            })
    return orders, diagnostics


def write_csv(path: Path, columns, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def load_series(data_dir: Path, server: str, p: Parameters) -> dict[int, Series]:
    slug = re.sub(r"[^a-z0-9]+", "-", f"{server}-XAUUSD".casefold()).strip("-")
    series = {minutes: Series(load_bars(data_dir / f"forexcom_{slug}_{suffix}.csv", minutes, server))
              for minutes, suffix in TIMEFRAMES.items()}
    for minutes, data in series.items():
        warmup = 241 if minutes == 2 else 4
        if data.at(p.start - 1) < warmup - 1 or data.bars[-1].end <= p.end(2):
            raise ValueError(f"Native {minutes}-minute history must cover the alert window and indicator warm-up.")
    return series


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", required=True, type=Path, help="Saved alert JSON with chart_snapshot")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    parser.add_argument("--server", default="FOREX.comGlobal-Demo 531")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        record = json.loads(args.snapshot.read_text(encoding="utf-8-sig"))
        snapshot = record.get("chart_snapshot", record)
        p = Parameters.from_snapshot(snapshot)
        series = load_series(args.data_dir, args.server, p)
        orders, diagnostics = replay(series, p)
        if not diagnostics:
            raise ValueError("No FOREX.com candles in the alert window.")
        report = {
            "alert_id": record.get("alert_id"), "pine_version": snapshot["pine_version"],
            "source": SOURCE, "server": args.server, "symbol": snapshot["symbol"],
            "start_utc": iso(p.start), "end_utc": iso(p.end(2)), "parameters": asdict(p),
            "active_bars": len(diagnostics), "last_fire_utc": record.get("last_fire_time"),
            "data_through_utc": iso(series[2].bars[-1].end),
            "raw_long": sum(bool(row["raw_long"]) for row in diagnostics),
            "raw_short": sum(bool(row["raw_short"]) for row in diagnostics),
            "entry_long": sum(bool(row["entry_long"]) for row in diagnostics),
            "entry_short": sum(bool(row["entry_short"]) for row in diagnostics),
            "closed_trades": len(orders.trades),
            "gross_price_points": round(sum(trade.gross_price_points for trade in orders.trades), 9),
            "both_sides_submitted": orders.both_sides_submitted,
            "open_position": asdict(orders.position) if orders.position else None,
            "pending_exit": orders.next_close,
            "pending_entry": asdict(orders.next_entry) if orders.next_entry else None,
            "execution": "historical OHLC, market orders next open, zero costs, raw price points",
        }
        args.output.mkdir(parents=True, exist_ok=True)
        rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        (args.output / "summary.json").write_text(rendered, encoding="utf-8")
        write_csv(args.output / "trades.csv", [field.name for field in fields(Trade)], map(asdict, orders.trades))
        write_csv(args.output / "signals.csv", list(diagnostics[0]), diagnostics)
        print(rendered, end="")
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"Backtest failed: {error}\n")


if __name__ == "__main__":
    main()
