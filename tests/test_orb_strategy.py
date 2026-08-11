from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from orb_bot.config import RiskParams
from orb_bot.strategy.models import Bar
from orb_bot.strategy.orb import OrbStrategy

ET = ZoneInfo("America/New_York")


def mk_bar(hh, mm, o, h, l, c):
    ts = datetime(2026, 3, 2, hh, mm, tzinfo=ET)  # a Monday
    return Bar(ts=ts, open=o, high=h, low=l, close=c)


def base_params(**overrides) -> RiskParams:
    p = RiskParams(
        risk_dollars=100_000,
        point_value=50,
        max_contracts=20,
        trail_sma_period=3,
    )
    return p.model_copy(update=overrides)


def build_range_bars(low=5000.0, high=5020.0):
    """15 one-min bars from 9:30-9:44 oscillating inside [low, high]."""
    bars = []
    for i in range(15):
        mm = 30 + i
        mid = (low + high) / 2
        bars.append(mk_bar(9, mm, mid, high, low, mid))
    return bars


def test_range_filter_skips_out_of_band_range():
    strat = OrbStrategy(base_params(range_min_points=10, range_max_points=32))
    decisions = []
    for bar in build_range_bars(low=5000.0, high=5002.0):  # 2pt range, too small
        decisions += strat.on_bar(bar)
    decisions += strat.on_bar(mk_bar(9, 45, 5001, 5001, 5001, 5001))
    kinds = [d.kind for d in decisions]
    assert "day_skipped" in kinds
    assert strat.day_state.value == "range_invalid"


def test_long_breakout_entry_and_stop_math():
    strat = OrbStrategy(base_params(entry_offset_ticks=2, stop_offset_ticks=2, tick_size=0.25))
    for bar in build_range_bars(low=5000.0, high=5020.0):
        strat.on_bar(bar)
    decisions = strat.on_bar(mk_bar(9, 45, 5020, 5020, 5020, 5020))
    armed = [d for d in decisions if d.kind == "armed"][0]
    assert armed.data["long_trigger"] == 5020.5
    assert armed.data["short_trigger"] == 4999.5
    assert armed.data["long_stop"] == 4999.5

    # breakout bar above long trigger
    decisions = strat.on_bar(mk_bar(9, 46, 5020, 5021, 5019, 5020.6))
    filled = [d for d in decisions if d.kind == "entry_filled"][0]
    assert filled.data["side"] == "long"
    assert filled.data["entry"] == 5020.5
    assert strat.active_trade is not None
    assert strat.active_trade.qty > 0


def test_breakeven_and_partial_and_trail_flow():
    p = base_params(
        entry_offset_ticks=2,
        stop_offset_ticks=2,
        breakeven_trigger_r=1.0,
        breakeven_buffer_ticks=1,
        partial_tp_r=1.5,
        partial_tp_pct=0.9,
        trail_enabled=True,
        trail_sma_period=3,
        trail_max_r=2.0,
        risk_dollars=100_000,  # ensure plenty of qty
        max_contracts=20,
    )
    strat = OrbStrategy(p)
    for bar in build_range_bars(low=5000.0, high=5020.0):
        strat.on_bar(bar)
    strat.on_bar(mk_bar(9, 45, 5020, 5020, 5020, 5020))
    strat.on_bar(mk_bar(9, 46, 5020, 5021, 5019, 5020.6))
    trade = strat.active_trade
    assert trade is not None
    entry = trade.entry_price
    r = trade.one_r_points
    assert round(entry - trade.initial_stop, 2) == round(r, 2)

    # push to +1R -> breakeven move (bar low stays above entry so the tightened stop isn't hit)
    be_price = entry + r
    floor_1 = entry + 0.2 * r
    decisions = strat.on_bar(mk_bar(9, 47, floor_1, be_price + 0.5, floor_1, be_price))
    stop_moves = [d for d in decisions if d.kind == "stop_moved"]
    assert len(stop_moves) == 1
    new_stop = round(entry + p.breakeven_buffer_ticks * p.tick_size, 4)
    assert trade.stop_price == new_stop

    # push to +1.5R -> partial exit, becomes runner (bar low stays above the breakeven stop)
    tp_price = entry + 1.5 * r
    floor_2 = new_stop + 0.1
    decisions = strat.on_bar(mk_bar(9, 48, floor_2, tp_price + 0.5, floor_2, tp_price))
    partials = [d for d in decisions if d.kind == "partial_exit"]
    assert len(partials) == 1
    assert trade.state.value == "runner"
    assert trade.remaining_qty == p.trail_qty(trade.qty)

    # trail: descending closes below the SMA should trigger trail exit
    trail_decisions = []
    trail_decisions += strat.on_bar(mk_bar(9, 49, tp_price, tp_price + 0.2, tp_price - 0.2, tp_price - 0.1))
    trail_decisions += strat.on_bar(mk_bar(9, 50, tp_price, tp_price + 0.1, tp_price - 0.3, tp_price - 0.4))
    trail_decisions += strat.on_bar(mk_bar(9, 51, tp_price, tp_price - 0.3, tp_price - 1.0, tp_price - 0.9))
    closed = [d for d in trail_decisions if d.kind == "trade_closed"]
    assert len(closed) == 1
    assert closed[0].data["reason"] == "trail_sma_exit"
    assert trade.remaining_qty == 0


def test_small_size_closes_full_at_partial_target_when_trail_disabled():
    p = base_params(
        entry_offset_ticks=2,
        stop_offset_ticks=2,
        partial_tp_r=1.5,
        trail_enabled=False,
        risk_dollars=100_000,
    )
    strat = OrbStrategy(p)
    for bar in build_range_bars(low=5000.0, high=5020.0):
        strat.on_bar(bar)
    strat.on_bar(mk_bar(9, 45, 5020, 5020, 5020, 5020))
    strat.on_bar(mk_bar(9, 46, 5020, 5021, 5019, 5020.6))
    trade = strat.active_trade
    entry = trade.entry_price
    r = trade.one_r_points
    tp_price = entry + 1.5 * r
    decisions = strat.on_bar(mk_bar(9, 47, entry, tp_price + 0.5, entry, tp_price))
    closed = [d for d in decisions if d.kind == "trade_closed"]
    assert len(closed) == 1
    assert closed[0].data["reason"] == "full_tp_no_trail"
    assert closed[0].data["qty"] == trade.qty


def test_lock_for_news_closes_open_trade_and_blocks_rest_of_day():
    strat = OrbStrategy(base_params(entry_offset_ticks=2, stop_offset_ticks=2))
    for bar in build_range_bars(low=5000.0, high=5020.0):
        strat.on_bar(bar)
    strat.on_bar(mk_bar(9, 45, 5020, 5020, 5020, 5020))
    strat.on_bar(mk_bar(9, 46, 5020, 5021, 5019, 5020.6))
    trade = strat.active_trade
    assert trade is not None and not trade.is_closed

    decisions = strat.lock_for_news(mk_bar(9, 47, 0, 0, 0, 0).ts, 5025.0, "CPI m/m")
    kinds = [d.kind for d in decisions]
    assert "news_lockout" in kinds
    assert trade.is_closed
    assert trade.exit_reason == "news_lockout"
    assert strat.day_state.value == "done_for_day"
    assert strat.news_lock_reason == "CPI m/m"

    # further bars the same day must not arm/enter anything
    later_decisions = strat.on_bar(mk_bar(10, 30, 5025, 5040, 5025, 5040))
    assert later_decisions == []


def test_lock_for_news_with_no_open_trade_still_blocks_day():
    strat = OrbStrategy(base_params(range_min_points=100))  # force range filter to skip
    for bar in build_range_bars(low=5000.0, high=5020.0):
        strat.on_bar(bar)
    strat.on_bar(mk_bar(9, 45, 5020, 5020, 5020, 5020))
    assert strat.day_state.value == "range_invalid"

    decisions = strat.lock_for_news(mk_bar(9, 46, 0, 0, 0, 0).ts, 5020.0, "FOMC Statement")
    assert strat.active_trade is None
    assert strat.day_state.value == "done_for_day"
    assert any(d.kind == "news_lockout" for d in decisions)


def test_news_lock_resets_on_a_new_day():
    strat = OrbStrategy(base_params())
    for bar in build_range_bars(low=5000.0, high=5020.0):
        strat.on_bar(bar)
    strat.on_bar(mk_bar(9, 45, 5020, 5020, 5020, 5020))
    strat.lock_for_news(mk_bar(9, 46, 0, 0, 0, 0).ts, 5020.0, "PPI m/m")
    assert strat.news_lock_reason == "PPI m/m"

    next_day_bar = Bar(
        ts=datetime(2026, 3, 3, 9, 30, tzinfo=ET), open=5020, high=5021, low=5019, close=5020
    )
    strat.on_bar(next_day_bar)
    assert strat.news_lock_reason is None
    assert strat.day_state.value == "waiting_for_range"
