"""Entrypoint: wires config -> broker -> feed -> engine -> storage -> Telegram -> web API,
then runs them all concurrently until interrupted.

    python -m orb_bot.main

ORB_MODE=dry_run (default): SimulatorBroker + a replay/synthetic feed. No real orders,
ever - every decision is logged and written to the trade log exactly as it would happen live.

ORB_MODE=live: TradovateBroker + the live Tradovate market-data feed. Only use this after
validating dry-run output and then a full session against TRADOVATE_ENV=demo.
"""
from __future__ import annotations

import asyncio
import logging
import signal
from pathlib import Path

import uvicorn

from orb_bot.api.server import create_app
from orb_bot.broker.simulator import SimulatorBroker
from orb_bot.broker.tradovate import TradovateBroker
from orb_bot.config import load_risk_params, settings
from orb_bot.data.feed import MarketDataFeed
from orb_bot.data.replay_feed import ReplayFeed
from orb_bot.data.synthetic_feed import SyntheticFeed
from orb_bot.data.tradovate_feed import TradovateFeed
from orb_bot.engine.bot import TradingEngine
from orb_bot.news.financial_juice import FinancialJuiceProvider
from orb_bot.news.guard import NewsGuard
from orb_bot.news.manual_calendar import ManualCalendar
from orb_bot.storage.db import TradeStore
from orb_bot.telegram.bot import TelegramControlBot

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("orb_bot.main")


def build_dry_run_feed() -> MarketDataFeed:
    if settings.feed_source in ("replay", "auto") and Path(settings.replay_csv_path).exists():
        logger.info("Dry-run feed: replaying %s", settings.replay_csv_path)
        return ReplayFeed(settings.replay_csv_path, tz_name=load_risk_params().session_timezone)
    if settings.feed_source == "replay":
        raise FileNotFoundError(f"REPLAY_CSV_PATH not found: {settings.replay_csv_path}")
    logger.info("Dry-run feed: synthetic random-walk (%s days)", settings.synthetic_days)
    return SyntheticFeed(num_days=settings.synthetic_days)


async def build_broker_and_feed(params) -> tuple:
    if settings.is_dry_run:
        return SimulatorBroker(), build_dry_run_feed()

    broker = TradovateBroker(settings)
    await broker.connect()
    feed = TradovateFeed(
        access_token=broker.access_token,
        symbol=params.symbol,
        env=settings.tradovate_env,
        tz_name=params.session_timezone,
    )
    return broker, feed


def build_news_guard(params) -> NewsGuard:
    financial_juice = (
        FinancialJuiceProvider(
            url=settings.news_fj_url,
            timezone=settings.news_fj_timezone,
            row_selector=settings.news_fj_row_selector,
            title_selector=settings.news_fj_title_selector,
            time_selector=settings.news_fj_time_selector,
        )
        if settings.news_financial_juice_enabled
        else None
    )
    if financial_juice is None:
        logger.warning(
            "NEWS_FJ_ENABLED=false - news guard running on the manual calendar "
            "(config/news_calendar.yaml) only"
        )
    return NewsGuard(
        manual_calendar=ManualCalendar(settings.news_manual_calendar_path),
        financial_juice=financial_juice,
        keywords=params.news_keywords,
        buffer_minutes=params.news_buffer_minutes,
        refresh_seconds=settings.news_fj_refresh_seconds,
    )


async def main() -> None:
    params = load_risk_params()
    store = TradeStore()
    broker, feed = await build_broker_and_feed(params)
    news_guard = build_news_guard(params)
    engine = TradingEngine(settings, params, broker, feed, store, news_guard=news_guard)

    telegram_bot = TelegramControlBot(settings, engine)
    app = create_app(settings, engine, store)
    api_config = uvicorn.Config(app, host=settings.api_host, port=settings.api_port, log_level="warning")
    api_server = uvicorn.Server(api_config)

    logger.info("Starting 15m ORB bot in %s mode", settings.orb_mode.upper())

    stop_event = asyncio.Event()

    def _signal_handler() -> None:
        logger.info("Shutdown signal received")
        stop_event.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, _signal_handler)

    tasks = [
        asyncio.create_task(engine.run(), name="engine"),
        asyncio.create_task(telegram_bot.start(), name="telegram"),
        asyncio.create_task(api_server.serve(), name="api"),
        asyncio.create_task(stop_event.wait(), name="stop_wait"),
    ]

    done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    api_server.should_exit = True
    await telegram_bot.stop()
    _, still_pending = await asyncio.wait(pending, timeout=5)
    for t in still_pending:
        t.cancel()
    await asyncio.gather(*pending, return_exceptions=True)

    for t in done:
        if t.get_name() != "stop_wait" and t.exception():
            logger.error("Task %s exited with error", t.get_name(), exc_info=t.exception())

    logger.info("Shutdown complete")


if __name__ == "__main__":
    asyncio.run(main())
