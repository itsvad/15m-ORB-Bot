"""Telegram control bot: pushes trade alerts and exposes /status /pause /resume /flatten.

Only the configured TELEGRAM_CHAT_ID may issue control commands - everyone else's messages
are ignored. /flatten requires a /flatten_confirm within 30s to avoid a fat-fingered close.
"""
from __future__ import annotations

import logging
import time

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

from orb_bot.config import Settings
from orb_bot.engine.bot import TradingEngine
from orb_bot.strategy.decisions import Decision

logger = logging.getLogger("orb_bot.telegram")

_ALERT_KINDS = {
    "entry_filled",
    "stop_moved",
    "partial_exit",
    "trade_closed",
    "day_skipped",
    "entries_cancelled",
    "news_lockout",
}

_FLATTEN_CONFIRM_WINDOW_S = 30


class TelegramControlBot:
    def __init__(self, settings: Settings, engine: TradingEngine):
        self.settings = settings
        self.engine = engine
        self.app: Application | None = None
        self._flatten_requested_at: float | None = None
        engine.add_listener(self._on_decision)

    def _authorized(self, update: Update) -> bool:
        chat_id = str(update.effective_chat.id) if update.effective_chat else ""
        return bool(self.settings.telegram_chat_id) and chat_id == self.settings.telegram_chat_id

    async def _reply(self, update: Update, text: str) -> None:
        if update.message:
            await update.message.reply_text(text)

    async def cmd_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update):
            return
        s = self.engine.status()
        trade = s.active_trade
        lines = [
            f"Mode: {s.mode.upper()}{' (PAUSED)' if s.paused else ''}",
            f"Symbol: {s.symbol}  Day state: {s.day_state}",
            f"Broker connected: {s.connected}",
            f"Trades today: {s.trades_today}",
            f"Last bar: {s.last_bar_ts}",
        ]
        if trade:
            lines.append(
                f"Open: {trade['side'].upper()} {trade['remaining_qty']}/{trade['qty']} "
                f"@ {trade['entry_price']} stop {trade['stop_price']} "
                f"({trade['state']}, BE={trade['breakeven_moved']}, partial={trade['partial_done']})"
            )
        else:
            lines.append("Open: none")
        if s.news:
            next_event = s.news.get("next_event")
            if next_event:
                lines.append(f"Next news lockout: {next_event['title']} @ {next_event['time']}")
            if s.news.get("financial_juice_last_error"):
                lines.append(f"Financial Juice fetch error: {s.news['financial_juice_last_error']}")
        if s.errors:
            lines.append("Recent errors: " + "; ".join(s.errors))
        await self._reply(update, "\n".join(lines))

    async def cmd_pause(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update):
            return
        self.engine.pause()
        await self._reply(update, "Paused. Open positions are still managed; no new entries will be taken.")

    async def cmd_resume(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update):
            return
        self.engine.resume()
        await self._reply(update, "Resumed.")

    async def cmd_flatten(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update):
            return
        self._flatten_requested_at = time.monotonic()
        await self._reply(
            update,
            f"This will immediately close any open position and cancel working orders.\n"
            f"Send /flatten_confirm within {_FLATTEN_CONFIRM_WINDOW_S}s to proceed.",
        )

    async def cmd_flatten_confirm(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update):
            return
        if (
            self._flatten_requested_at is None
            or time.monotonic() - self._flatten_requested_at > _FLATTEN_CONFIRM_WINDOW_S
        ):
            await self._reply(update, "No pending /flatten request (or it expired). Send /flatten first.")
            return
        self._flatten_requested_at = None
        self.engine.request_flatten()
        await self._reply(update, "EMERGENCY FLATTEN confirmed - closing on next bar.")

    async def cmd_help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update):
            return
        await self._reply(
            update,
            "/status - bot + position status\n"
            "/pause - stop taking new entries (open trades still managed)\n"
            "/resume - resume taking new entries\n"
            "/flatten - close open position + cancel orders (requires /flatten_confirm)\n"
            "/help - this message",
        )

    async def _on_decision(self, decision: Decision) -> None:
        if decision.kind not in _ALERT_KINDS or not self.app or not self.settings.telegram_chat_id:
            return
        prefix = "[DRY RUN] " if self.settings.is_dry_run else ""
        try:
            await self.app.bot.send_message(
                chat_id=self.settings.telegram_chat_id, text=f"{prefix}{decision.message}"
            )
        except Exception:
            logger.exception("Failed to send Telegram alert")

    async def start(self) -> None:
        if not self.settings.telegram_bot_token:
            logger.warning("TELEGRAM_BOT_TOKEN not set - Telegram control bot disabled")
            return
        self.app = Application.builder().token(self.settings.telegram_bot_token).build()
        self.app.add_handler(CommandHandler("status", self.cmd_status))
        self.app.add_handler(CommandHandler("pause", self.cmd_pause))
        self.app.add_handler(CommandHandler("resume", self.cmd_resume))
        self.app.add_handler(CommandHandler("flatten", self.cmd_flatten))
        self.app.add_handler(CommandHandler("flatten_confirm", self.cmd_flatten_confirm))
        self.app.add_handler(CommandHandler("help", self.cmd_help))
        await self.app.initialize()
        await self.app.start()
        await self.app.updater.start_polling()
        logger.info("Telegram control bot started")

    async def stop(self) -> None:
        if self.app:
            await self.app.updater.stop()
            await self.app.stop()
            await self.app.shutdown()
