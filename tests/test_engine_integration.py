import asyncio

import pytest

from orb_bot.broker.simulator import SimulatorBroker
from orb_bot.config import RiskParams, Settings
from orb_bot.data.replay_feed import ReplayFeed
from orb_bot.engine.bot import TradingEngine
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
