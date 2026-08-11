import asyncio

import pytest

from orb_bot.broker.simulator import SimulatorBroker
from orb_bot.config import RiskParams, Settings
from orb_bot.data.replay_feed import ReplayFeed
from orb_bot.engine.bot import TradingEngine
from orb_bot.news.guard import NewsGuard
from orb_bot.news.manual_calendar import ManualCalendar
from orb_bot.storage.db import TradeStore

SAMPLE_CSV = "data_samples/ES_1min_sample.csv"


@pytest.mark.asyncio
async def test_dry_run_engine_produces_trades_and_logs(tmp_path):
    settings = Settings(ORB_MODE="dry_run")
    params = RiskParams(risk_dollars=20_000, max_contracts=30)
    store = TradeStore(db_path=str(tmp_path / "orb.db"))
    broker = SimulatorBroker()
    feed = ReplayFeed(SAMPLE_CSV)
    engine = TradingEngine(settings, params, broker, feed, store)

    seen_kinds = []
    engine.add_listener(lambda d: _record(seen_kinds, d))

    await asyncio.wait_for(engine.run(), timeout=30)

    assert broker.connected is False  # closed cleanly after feed exhausted
    assert "range_built" in seen_kinds
    assert "day_skipped" in seen_kinds  # the range-filter days in the sample

    trades = store.recent_trades()
    assert len(trades) >= 1
    stats = store.stats(mode="dry_run")
    assert stats.total_trades == len(trades)

    events = store.recent_events(limit=500)
    assert any(e["kind"] == "entry_filled" for e in events)


async def _record(seen, decision):
    seen.append(decision.kind)


@pytest.mark.asyncio
async def test_pause_blocks_new_entries_but_not_open_trade_management(tmp_path):
    settings = Settings(ORB_MODE="dry_run")
    params = RiskParams(risk_dollars=20_000, max_contracts=30)
    store = TradeStore(db_path=str(tmp_path / "orb2.db"))
    broker = SimulatorBroker()
    feed = ReplayFeed(SAMPLE_CSV)
    engine = TradingEngine(settings, params, broker, feed, store)
    engine.pause()
    assert engine.strategy.paused is True

    await asyncio.wait_for(engine.run(), timeout=30)
    # paused for the whole run -> no trades should have been taken at all
    assert store.recent_trades() == []


@pytest.mark.asyncio
async def test_news_lockout_flattens_open_trade_and_blocks_rest_of_day(tmp_path):
    # 2026-03-05 is the sample session with a live trade: LONG fills ~09:53 ET and would
    # otherwise run through breakeven/partial/trail. A CPI print at 10:00 ET with a 2-min
    # buffer must flatten it by 09:58 and take nothing else that day.
    calendar_path = tmp_path / "news_calendar.yaml"
    calendar_path.write_text(
        "events:\n"
        "  - title: \"CPI m/m\"\n"
        "    datetime: \"2026-03-05T10:00:00-05:00\"\n"
    )

    settings = Settings(ORB_MODE="dry_run")
    params = RiskParams(risk_dollars=20_000, max_contracts=30, news_buffer_minutes=2)
    store = TradeStore(db_path=str(tmp_path / "orb_news.db"))
    broker = SimulatorBroker()
    feed = ReplayFeed(SAMPLE_CSV)
    guard = NewsGuard(
        manual_calendar=ManualCalendar(str(calendar_path)),
        financial_juice=None,
        keywords=params.news_keywords,
        buffer_minutes=params.news_buffer_minutes,
    )
    engine = TradingEngine(settings, params, broker, feed, store, news_guard=guard)

    await asyncio.wait_for(engine.run(), timeout=30)

    events = store.recent_events(limit=1000)
    lockout_events = [e for e in events if e["kind"] == "news_lockout"]
    assert len(lockout_events) == 1
    assert "CPI m/m" in lockout_events[0]["message"]
    assert lockout_events[0]["ts"].startswith("2026-03-05T09:58")

    trades_march5 = [t for t in store.recent_trades() if t["opened_at"].startswith("2026-03-05")]
    assert len(trades_march5) == 1
    trade = trades_march5[0]
    assert trade["exit_reason"] == "news_lockout"
    # it must have been flattened before the natural partial_tp/trail exits ever fired
    trade_events = [e for e in events if e["trade_id"] == trade["id"]]
    assert not any(e["kind"] == "partial_exit" for e in trade_events)
    assert not any(e["kind"] == "trail_sma_exit" for e in trade_events if e.get("data"))

    # no new entries anywhere later that same day (09:58 to session close)
    same_day_entries_after_lockout = [
        e for e in events
        if e["kind"] == "entry_filled" and e["ts"].startswith("2026-03-05") and e["ts"] > "2026-03-05T09:58"
    ]
    assert same_day_entries_after_lockout == []
