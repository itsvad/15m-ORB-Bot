"""Orchestrator: wires a market data feed into the strategy, forwards decisions to the
broker/storage/notifier, and exposes the pause/resume/flatten/status controls used by the
Telegram bot and web UI.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone

from orb_bot.broker.base import Broker
from orb_bot.config import RiskParams, Settings, save_risk_params
from orb_bot.data.feed import MarketDataFeed
from orb_bot.news.guard import NewsGuard
from orb_bot.storage.db import TradeStore
from orb_bot.strategy.decisions import Decision
from orb_bot.strategy.models import Bar
from orb_bot.strategy.orb import OrbStrategy

logger = logging.getLogger("orb_bot.engine")

DecisionListener = Callable[[Decision], Awaitable[None]]


@dataclass
class EngineStatus:
    mode: str
    running: bool
    paused: bool
    connected: bool
    day_state: str
    symbol: str
    last_bar_ts: datetime | None
    trades_today: int
    active_trade: dict | None
    started_at: datetime | None
    flatten_pending: bool = False
    errors: list[str] = field(default_factory=list)
    news: dict | None = None


class TradingEngine:
    def __init__(
        self,
        settings: Settings,
        params: RiskParams,
        broker: Broker,
        feed: MarketDataFeed,
        store: TradeStore,
        news_guard: NewsGuard | None = None,
    ):
        self.settings = settings
        self.params = params
        self.strategy = OrbStrategy(params)
        self.broker = broker
        self.feed = feed
        self.store = store
        self.news_guard = news_guard

        self.listeners: list[DecisionListener] = []
        self.paused = False
        self.running = False
        self.started_at: datetime | None = None
        self.last_bar: Bar | None = None
        self._flatten_requested = False
        self._recent_errors: list[str] = []

    def add_listener(self, listener: DecisionListener) -> None:
        self.listeners.append(listener)

    def update_params(self, params: RiskParams) -> None:
        self.params = params
        self.strategy.update_params(params)
        if self.news_guard is not None:
            self.news_guard.update_settings(params.news_keywords, params.news_buffer_minutes)
        save_risk_params(params)
        logger.info("Risk parameters updated")

    def pause(self) -> None:
        self.paused = True
        self.strategy.paused = True
        logger.warning("Bot PAUSED - no new entries will be taken (open trades still managed)")

    def resume(self) -> None:
        self.paused = False
        self.strategy.paused = False
        logger.warning("Bot RESUMED")

    def request_flatten(self) -> None:
        self._flatten_requested = True
        logger.warning("EMERGENCY FLATTEN requested")

    def status(self) -> EngineStatus:
        trade = self.strategy.active_trade
        return EngineStatus(
            mode=self.settings.orb_mode,
            running=self.running,
            paused=self.paused,
            connected=getattr(self.broker, "connected", True),
            day_state=self.strategy.day_state.value,
            symbol=self.params.symbol,
            last_bar_ts=self.last_bar.ts if self.last_bar else None,
            trades_today=self.strategy.trades_today,
            active_trade=_trade_to_dict(trade) if trade and not trade.is_closed else None,
            started_at=self.started_at,
            flatten_pending=self._flatten_requested,
            errors=list(self._recent_errors[-10:]),
            news=self.news_guard.status() if self.news_guard is not None else None,
        )

    async def run(self) -> None:
        self.running = True
        self.started_at = datetime.now(timezone.utc)
        await self.broker.connect()
        try:
            async for bar in self.feed.bars():
                self.last_bar = bar

                if self._flatten_requested:
                    await self._do_flatten(bar)
                    self._flatten_requested = False

                if self.news_guard is not None and self.params.news_filter_enabled:
                    try:
                        await self.news_guard.refresh_if_needed(bar.ts)
                        due = self.news_guard.due_event(bar.ts)
                        if due is not None:
                            await self._do_news_lockout(bar, due.title)
                            self.news_guard.mark_triggered(due)
                    except Exception:
                        logger.exception("News guard raised while processing bar %s", bar.ts)
                        self._recent_errors.append(f"{bar.ts}: news guard error")

                try:
                    decisions = self.strategy.on_bar(bar)
                except Exception:
                    logger.exception("Strategy raised while processing bar %s", bar.ts)
                    self._recent_errors.append(f"{bar.ts}: strategy error")
                    continue

                for decision in decisions:
                    await self._handle_decision(decision)
        finally:
            self.running = False
            await self.broker.close()

    async def _handle_decision(self, decision: Decision) -> None:
        logger.info("[%s] %s", self.settings.orb_mode, decision.message)
        try:
            await self.broker.apply_decision(decision)
        except Exception:
            logger.exception("Broker failed to apply decision %s", decision.kind)
            self._recent_errors.append(f"broker error on {decision.kind}")

        await asyncio.to_thread(self.store.log_decision, decision, self.settings.orb_mode)
        if self.strategy.active_trade is not None:
            await asyncio.to_thread(
                self.store.upsert_trade, self.strategy.active_trade, self.settings.orb_mode
            )

        for listener in self.listeners:
            try:
                await listener(decision)
            except Exception:
                logger.exception("Decision listener raised")

    async def _do_flatten(self, bar: Bar) -> None:
        decision = self.strategy.flatten(bar.ts, bar.close)
        try:
            await self.broker.emergency_flatten(self.params.symbol)
        except Exception:
            logger.exception("Broker emergency_flatten failed")
            self._recent_errors.append("emergency_flatten failed")
        if decision is not None:
            await self._handle_decision(decision)
        else:
            logger.info("Flatten requested but no open position to close")

    async def _do_news_lockout(self, bar: Bar, event_title: str) -> None:
        decisions = self.strategy.lock_for_news(bar.ts, bar.close, event_title)
        try:
            await self.broker.emergency_flatten(self.params.symbol)
        except Exception:
            logger.exception("Broker emergency_flatten failed during news lockout")
            self._recent_errors.append("news lockout: emergency_flatten failed")
        for decision in decisions:
            await self._handle_decision(decision)


def _trade_to_dict(trade) -> dict:
    return {
        "id": trade.id,
        "symbol": trade.symbol,
        "side": trade.side.value,
        "entry_price": trade.entry_price,
        "stop_price": trade.stop_price,
        "qty": trade.qty,
        "remaining_qty": trade.remaining_qty,
        "state": trade.state.value,
        "breakeven_moved": trade.breakeven_moved,
        "partial_done": trade.partial_done,
        "realized_pnl": trade.realized_pnl,
        "opened_at": trade.opened_at.isoformat(),
    }
