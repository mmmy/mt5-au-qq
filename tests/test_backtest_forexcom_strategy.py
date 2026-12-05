from dataclasses import replace

import pytest

from scripts import backtest_forexcom_ticks as tick_replay
from scripts.backtest_forexcom_strategy import (
    Bar,
    HistoricalOrders,
    Level,
    LevelsAtClose,
    MINUTE,
    Parameters,
    Series,
    Signal,
    SignalState,
    five_minute_values,
    iso,
    shape_flags,
    signal_at,
    signal_bars,
)


P = Parameters(0, 720, "自动", 1, (100, 110), 2, 1, 3,
               (True,) * 5, (True, False, False, False, False), 0.5, 0.3, 0.5, 0.2, True)
LEVELS = (Level(100), Level(110))
NO_SIGNALS = (Signal(), Signal())
LONG_SIGNAL = (Signal(entry="entry signal"), Signal())


def bar(start, opening=102, high=103, low=101, close=102, minutes=2):
    return Bar(start * MINUTE, (start + minutes) * MINUTE, opening, high, low, close)


def test_price_levels_update_at_the_thirty_minute_close_and_reset_at_expiry():
    p = replace(P, start=0, bars=15)
    thirty = Series([bar(0, 102, 114, 101, 112, minutes=30)])
    state = LevelsAtClose(thirty, p, 2)
    assert state.update(bar(26)) == (Level(), Level())
    assert state.update(bar(28)) == LEVELS
    assert state.update(bar(30)) == LEVELS
    assert state.update(bar(32)) == (Level(), Level())


def test_five_minute_cross_uses_native_bars_and_previous_bar_mapping():
    thirty = Series([bar(0, minutes=30)])
    five = Series([bar(25, minutes=5), bar(30, 102, 103, 98, 99, minutes=5), bar(35, minutes=5)])
    values = five_minute_values(five, thirty, 1, P)
    assert values[five.at(34 * MINUTE, offset=1)][0] == float("inf")
    assert values[five.at(36 * MINUTE, offset=1)][0] == 0


def test_asymmetric_engulfing_and_pinbar_more_are_preserved():
    bars = [bar(0, 103, 104, 101, 102), bar(2, 102, 103.1, 98, 103)]
    assert shape_flags(bars, 1, 1, P)[-1]
    assert shape_flags(bars, 1, 1, P)[2]
    assert shape_flags(bars, 1, -1, P)[2]
    bars = [bar(0, 102, 104, 101, 103), bar(2, 103, 104, 101, 102)]
    assert not shape_flags(bars, 1, -1, P)[-1]


@pytest.mark.parametrize(("side", "level", "expected"), [
    (1, Level(100), "30m+1h多头共振+4h站上价格线"),
    (-1, Level(110), "30m+1h空头共振+4h站下价格线"),
])
def test_hour_confluence_uses_pattern_price_and_previous_h4(side, level, expected):
    state = SignalState()
    pattern = (True, False, False, False, False)
    higher = [(False, pattern), (True, pattern), (True, pattern)]
    current = bar(58, 103, 106, 101, 105)
    confluence_extreme = 99 if side == 1 else -112
    prior_h4 = bar(-240, 106, 110, 105, 109, minutes=240)
    result = signal_at(10, current, side, level, pattern, (float("inf"), ""), higher, confluence_extreme, prior_h4, state, P)
    assert result.entry == expected
    higher = [(False, pattern)] * 3
    result = signal_at(251, bar(60), side, level, pattern, (float("inf"), ""), higher, None, prior_h4, state, P)
    assert not result.entry


@pytest.mark.parametrize(("bottom_30m", "bottom_1h", "expected"), [
    (True, False, "30m形态+2m跌穿支撑后底分型"),
    (False, True, ""),
])
def test_long_cross_fractal_uses_the_closed_thirty_minute_pattern(bottom_30m, bottom_1h, expected):
    no_pattern = (False,) * 5
    higher = [(False, no_pattern), (True, (bottom_30m, *no_pattern[1:])),
              (False, (bottom_1h, *no_pattern[1:]))]
    state = SignalState(last_cross_fractal=2)
    signal = signal_at(20, bar(28), 1, Level(100), no_pattern, (float("inf"), ""),
                       higher, None, None, state, P)
    assert signal.raw == expected


def test_long_confluence_uses_the_lower_of_thirty_minute_pinbar_and_hourly_fractal():
    series = {
        2: Series([bar(58, 103, 105.2, 100.5, 105)]),
        5: Series([bar(55, 103, 105.2, 100.5, 105, minutes=5)]),
        15: Series([bar(45, 103, 105.2, 100.5, 105, minutes=15)]),
        30: Series([bar(30, 103, 105.2, 100.5, 105, minutes=30)]),
        60: Series([
            bar(-120, 102, 108, 101, 103, minutes=60),
            bar(-60, 103, 104, 99, 101, minutes=60),
            bar(0, 103, 106, 100.1, 105, minutes=60),
        ]),
        240: Series([bar(-240, 106, 110, 105, 109, minutes=240), bar(0, minutes=240)]),
    }
    _, levels, signals = next(signal_bars(series, P))
    assert levels[0].price == 100
    assert signals[0].entry == "30m+1h多头共振+4h站上价格线"


def test_short_confluence_uses_the_higher_of_thirty_minute_pinbar_and_hourly_fractal():
    series = {
        2: Series([bar(58, 107, 109.5, 104.8, 105)]),
        5: Series([bar(55, 107, 109.5, 104.8, 105, minutes=5)]),
        15: Series([bar(45, 107, 109.5, 104.8, 105, minutes=15)]),
        30: Series([bar(30, 107, 109.5, 104.8, 105, minutes=30)]),
        60: Series([
            bar(-120, 108, 109, 102, 107, minutes=60),
            bar(-60, 107, 111, 106, 109, minutes=60),
            bar(0, 107, 109.9, 104, 105, minutes=60),
        ]),
        240: Series([bar(-240, 104, 105, 100, 101, minutes=240), bar(0, minutes=240)]),
    }
    _, levels, signals = next(signal_bars(series, P))
    assert levels[1].price == 110
    assert signals[1].entry == "30m+1h空头共振+4h站下价格线"


def test_stop_fills_on_entry_bar_and_spent_level_cannot_resubmit():
    engine = HistoricalOrders(P)
    assert not engine.submit(bar(0), LEVELS, LONG_SIGNAL)
    assert not engine.submit(bar(2, low=101), LEVELS, NO_SIGNALS)
    assert engine.submit(bar(4, low=100.9), LEVELS, NO_SIGNALS)[0].stop == 99
    engine.fill(bar(6, 98, 100, 97, 99))
    trade = engine.trades[0]
    assert trade.entry_price == trade.exit_price == 98
    assert trade.reason == "stop"
    assert not engine.submit(bar(6), LEVELS, LONG_SIGNAL)
    assert not engine.submit(bar(8, low=100), LEVELS, NO_SIGNALS)


def test_level_change_cancels_pending_and_target_executes_next_open():
    engine = HistoricalOrders(P)
    engine.submit(bar(0), LEVELS, LONG_SIGNAL)
    engine.submit(bar(2), LEVELS, NO_SIGNALS)
    assert engine.pending[1][0] == 101
    changed = (Level(101), Level(110))
    assert not engine.submit(bar(4, low=100), changed, LONG_SIGNAL)
    assert engine.pending[1] is None
    assert engine.submit(bar(6, low=101.5), changed, NO_SIGNALS)
    engine.fill(bar(8, 103, 109, 102, 107))
    engine.submit(bar(8, 103, 109, 102, 107), changed, NO_SIGNALS)
    assert engine.position is not None
    engine.fill(bar(10, 107, 110, 106, 109))
    assert engine.trades[0].reason == "target"
    assert engine.trades[0].exit_price == 107


def test_tick_order_fills_on_next_quote_and_uses_the_trigger_tick_price_for_stop(monkeypatch):
    monkeypatch.setattr(tick_replay, "signal_bars", lambda *args, **kwargs: iter([
        (bar(0), LEVELS, LONG_SIGNAL),
        (bar(2), LEVELS, NO_SIGNALS),
    ]))
    ticks = {
        0: [tick_replay.Quote(0, 102, 103)],
        120_000: [tick_replay.Quote(120_000 + offset, bid, bid + 1)
                  for offset, bid in ((100, 101), (200, 100.9), (300, 100.8), (400, 97.5), (500, 102))],
    }
    engine, _ = tick_replay.replay_ticks({}, ticks, P, 0, live_signals=True)
    trade, = engine.trades
    assert trade.submitted_utc == iso(120_200)
    assert trade.entry_utc == iso(120_300)
    assert trade.entry_price == 100.8
    assert trade.initial_stop == 97.9
    assert trade.reason == "stop"
    assert trade.exit_utc == iso(120_400)
    assert trade.exit_price == 97.5
