"""15-min Opening Range Breakout strategy state machine.

Pure decision logic: given a stream of 1-min bars it decides when to arm entries, fill
trades, move stops, scale out, and trail — and emits `Decision` records describing what
happened. It never touches a broker directly; the engine translates decisions into real
or simulated orders and into log/alert output. This keeps the strategy deterministic and
unit-testable against a fixed bar sequence.

Simulation note: intrabar fills/stops are evaluated against each bar's OHLC. If both the
long and short breakout triggers are touched within the same bar, we cannot know which was
hit first without tick data, so we infer direction from the bar's open->close movement.
Live trading against real Tradovate stop orders does not have this ambiguity.
"""
from __future__ import annotations

import uuid
from collections import deque
from datetime import date, datetime, time as dtime, timedelta
from zoneinfo import ZoneInfo

from orb_bot.config import RiskParams
from orb_bot.strategy.decisions import Decision
from orb_bot.strategy.models import Bar, DayState, Fill, OpeningRange, Side, Trade, TradeState
from orb_bot.strategy.sizing import compute_qty


def _hhmm(s: str) -> dtime:
    h, m = s.split(":")
    return dtime(int(h), int(m))


class OrbStrategy:
    def __init__(self, params: RiskParams):
        self.params = params
        self.tz = ZoneInfo(params.session_timezone)
        self.current_date: date | None = None
        self.day_state: DayState = DayState.WAITING_FOR_RANGE
        self.range = OpeningRange()
        self.range_end_time: dtime | None = None
        self.long_trigger = self.short_trigger = 0.0
        self.long_stop = self.short_stop = 0.0
        self.armed_qty = 0
        self.risk_points = 0.0
        self.trades_today = 0
        self.active_trade: Trade | None = None
        self._sma_window: deque[float] = deque(maxlen=params.trail_sma_period)
        self.paused = False
        self.news_lock_reason: str | None = None

    def update_params(self, params: RiskParams) -> None:
        """Hot-swap risk parameters. Only affects future days/decisions, not an open trade's
        already-computed entry/stop math (safety: avoid moving live risk under a live order)."""
        self.params = params
        self.tz = ZoneInfo(params.session_timezone)
        self._sma_window = deque(self._sma_window, maxlen=params.trail_sma_period)

    def _reset_day(self, session_date: date) -> None:
        self.current_date = session_date
        self.day_state = DayState.WAITING_FOR_RANGE
        self.range = OpeningRange()
        self.trades_today = 0
        self.active_trade = None
        self._sma_window.clear()
        self.news_lock_reason = None

        open_t = _hhmm(self.params.session_open)
        range_start = datetime.combine(session_date, open_t, tzinfo=self.tz)
        range_end = range_start + timedelta(minutes=self.params.opening_range_minutes)
        self.range.start = range_start
        self.range.end = range_end

    def on_bar(self, bar: Bar) -> list[Decision]:
        local_ts = bar.ts.astimezone(self.tz)
        session_date = local_ts.date()
        decisions: list[Decision] = []

        if self.current_date != session_date:
            self._reset_day(session_date)

        if (self.paused or not self.params.enabled) and self.day_state != DayState.IN_TRADE:
            # A currently open trade is always managed (stop/breakeven/trail/exit) even while
            # paused - pausing only blocks *new* range-building/arming/entries. Resuming
            # mid-opening-range on the same day may produce an incomplete range for that day.
            return decisions

        if local_ts < self.range.start:
            return decisions

        if self.day_state == DayState.WAITING_FOR_RANGE:
            if local_ts < self.range.end:
                self.range.update(bar)
                return decisions
            decisions.extend(self._finalize_range(local_ts))
            if self.day_state == DayState.ARMED:
                decisions.extend(self._check_entries(bar, local_ts))
            return decisions

        if self.day_state == DayState.ARMED:
            decisions.extend(self._check_entries(bar, local_ts))
            return decisions

        if self.day_state == DayState.IN_TRADE and self.active_trade is not None:
            decisions.extend(self._manage_trade(bar, local_ts))
            return decisions

        return decisions

    def _finalize_range(self, ts: datetime) -> list[Decision]:
        p = self.params
        size = self.range.size or 0.0
        decisions = [
            Decision(
                "range_built",
                ts,
                f"Opening range built: {self.range.low:.2f}-{self.range.high:.2f} "
                f"({size:.2f}pts)",
                {"high": self.range.high, "low": self.range.low, "size": size},
            )
        ]

        if size < p.range_min_points or size > p.range_max_points:
            self.day_state = DayState.RANGE_INVALID
            decisions.append(
                Decision(
                    "day_skipped",
                    ts,
                    f"Range {size:.2f}pts outside filter [{p.range_min_points}, "
                    f"{p.range_max_points}] - no trade today",
                    {"size": size, "reason": "range_filter"},
                )
            )
            return decisions

        offset = p.entry_offset_ticks * p.tick_size
        stop_offset = p.stop_offset_ticks * p.tick_size
        self.long_trigger = round(self.range.high + offset, 4)
        self.short_trigger = round(self.range.low - offset, 4)
        self.long_stop = round(self.range.low - stop_offset, 4)
        self.short_stop = round(self.range.high + stop_offset, 4)
        self.risk_points = round(self.long_trigger - self.long_stop, 4)

        self.armed_qty = compute_qty(self.risk_points, p)
        if self.armed_qty <= 0:
            self.day_state = DayState.RANGE_INVALID
            decisions.append(
                Decision(
                    "day_skipped",
                    ts,
                    "Computed position size is 0 contracts at current risk settings - no trade today",
                    {"reason": "qty_zero", "risk_points": self.risk_points},
                )
            )
            return decisions

        self.day_state = DayState.ARMED
        decisions.append(
            Decision(
                "armed",
                ts,
                f"Entries armed: LONG {self.long_trigger:.2f}/stop {self.long_stop:.2f} | "
                f"SHORT {self.short_trigger:.2f}/stop {self.short_stop:.2f} | qty {self.armed_qty}",
                {
                    "symbol": p.symbol,
                    "long_trigger": self.long_trigger,
                    "short_trigger": self.short_trigger,
                    "long_stop": self.long_stop,
                    "short_stop": self.short_stop,
                    "qty": self.armed_qty,
                    "risk_points": self.risk_points,
                },
            )
        )
        return decisions

    def _check_entries(self, bar: Bar, ts: datetime) -> list[Decision]:
        p = self.params
        long_hit = bar.high >= self.long_trigger
        short_hit = bar.low <= self.short_trigger

        if not long_hit and not short_hit:
            close_t = _hhmm(p.session_close)
            if ts.time() >= close_t:
                self.day_state = DayState.DONE_FOR_DAY
                return [
                    Decision(
                        "entries_cancelled",
                        ts,
                        "No breakout by session close - entries cancelled for the day",
                        {},
                    )
                ]
            return []

        if long_hit and short_hit:
            side = Side.LONG if bar.close >= bar.open else Side.SHORT
        elif long_hit:
            side = Side.LONG
        else:
            side = Side.SHORT

        entry_price = self.long_trigger if side == Side.LONG else self.short_trigger
        stop_price = self.long_stop if side == Side.LONG else self.short_stop
        qty = self.armed_qty
        risk_dollars = self.risk_points * p.point_value * qty

        trade = Trade(
            id=str(uuid.uuid4())[:8],
            symbol=p.symbol,
            side=side,
            entry_price=entry_price,
            initial_stop=stop_price,
            qty=qty,
            r_dollars=risk_dollars,
            opened_at=ts,
        )
        self.active_trade = trade
        self.trades_today += 1
        self.day_state = DayState.IN_TRADE
        self._sma_window.clear()

        return [
            Decision(
                "entry_filled",
                ts,
                f"{side.value.upper()} filled {qty}x{p.symbol} @ {entry_price:.2f}, "
                f"stop {stop_price:.2f}, risk ${risk_dollars:,.2f}",
                {
                    "trade_id": trade.id,
                    "symbol": p.symbol,
                    "side": side.value,
                    "qty": qty,
                    "entry": entry_price,
                    "stop": stop_price,
                    "risk_dollars": risk_dollars,
                },
            )
        ]

    def _favorable_extreme(self, trade: Trade, bar: Bar) -> float:
        return bar.high if trade.side == Side.LONG else bar.low

    def _adverse_extreme(self, trade: Trade, bar: Bar) -> float:
        return bar.low if trade.side == Side.LONG else bar.high

    def _stop_hit(self, trade: Trade, bar: Bar) -> bool:
        adverse = self._adverse_extreme(trade, bar)
        return adverse <= trade.stop_price if trade.side == Side.LONG else adverse >= trade.stop_price

    def _close_trade(self, trade: Trade, ts: datetime, price: float, qty: int, reason: str) -> Decision:
        sign = 1 if trade.side == Side.LONG else -1
        pnl = sign * (price - trade.entry_price) * qty * self.params.point_value
        trade.realized_pnl += pnl
        trade.remaining_qty -= qty
        trade.fills.append(Fill(ts, qty, price, reason))
        closed_out = trade.remaining_qty <= 0
        if closed_out:
            trade.state = TradeState.CLOSED
            trade.closed_at = ts
            trade.exit_reason = reason
            self.day_state = DayState.DONE_FOR_DAY
            # Trade object is intentionally kept on self.active_trade (not nulled) so the
            # engine can read its final state after processing the closing decision; the
            # day_state guard above prevents it from being touched again this session.
        return Decision(
            "trade_closed" if closed_out else "partial_exit",
            ts,
            f"{'Closed' if closed_out else 'Scaled out'} {qty}x{trade.symbol} @ {price:.2f} "
            f"({reason}), pnl ${pnl:,.2f}",
            {
                "trade_id": trade.id,
                "symbol": trade.symbol,
                "qty": qty,
                "price": price,
                "reason": reason,
                "pnl": pnl,
                "total_realized_pnl": trade.realized_pnl,
                "remaining_qty": trade.remaining_qty,
            },
        )

    def _manage_trade(self, bar: Bar, ts: datetime) -> list[Decision]:
        trade = self.active_trade
        assert trade is not None
        p = self.params
        decisions: list[Decision] = []

        if self._stop_hit(trade, bar):
            reason = "breakeven_stop" if trade.breakeven_moved else "initial_stop"
            decisions.append(self._close_trade(trade, ts, trade.stop_price, trade.remaining_qty, reason))
            return decisions

        if trade.state == TradeState.RUNNER:
            cap_price = trade.price_at_r(p.trail_max_r)
            fav = self._favorable_extreme(trade, bar)
            reached_cap = fav >= cap_price if trade.side == Side.LONG else fav <= cap_price
            if reached_cap:
                decisions.append(self._close_trade(trade, ts, cap_price, trade.remaining_qty, "trail_max_r_cap"))
                return decisions

        if trade.state == TradeState.OPEN_FULL and not trade.breakeven_moved:
            fav = self._favorable_extreme(trade, bar)
            be_price = trade.price_at_r(p.breakeven_trigger_r)
            reached_be = fav >= be_price if trade.side == Side.LONG else fav <= be_price
            if reached_be:
                buffer_pts = p.breakeven_buffer_ticks * p.tick_size
                new_stop = (
                    trade.entry_price + buffer_pts
                    if trade.side == Side.LONG
                    else trade.entry_price - buffer_pts
                )
                trade.stop_price = round(new_stop, 4)
                trade.breakeven_moved = True
                decisions.append(
                    Decision(
                        "stop_moved",
                        ts,
                        f"Stop moved to breakeven+{p.breakeven_buffer_ticks}tick @ {trade.stop_price:.2f} "
                        f"(hit +{p.breakeven_trigger_r}R)",
                        {
                            "trade_id": trade.id,
                            "symbol": trade.symbol,
                            "new_stop": trade.stop_price,
                            "reason": "breakeven",
                        },
                    )
                )

        if trade.state == TradeState.OPEN_FULL and not trade.partial_done:
            fav = self._favorable_extreme(trade, bar)
            tp_price = trade.price_at_r(p.partial_tp_r)
            reached_tp = fav >= tp_price if trade.side == Side.LONG else fav <= tp_price
            if reached_tp:
                trail_qty = p.trail_qty(trade.qty)
                if trail_qty <= 0:
                    full_tp_price = trade.price_at_r(p.full_tp_r)
                    decisions.append(
                        self._close_trade(trade, ts, full_tp_price, trade.remaining_qty, "full_tp_no_trail")
                    )
                    return decisions
                exit_qty = trade.qty - trail_qty
                trade.partial_done = True
                trade.trail_qty_target = trail_qty
                trade.state = TradeState.RUNNER
                decisions.append(self._close_trade(trade, ts, tp_price, exit_qty, "partial_tp"))
                if trade.is_closed:
                    return decisions

        if trade.state == TradeState.RUNNER:
            self._sma_window.append(bar.close)
            if len(self._sma_window) >= p.trail_sma_period:
                sma = sum(self._sma_window) / len(self._sma_window)
                exit_signal = bar.close < sma if trade.side == Side.LONG else bar.close > sma
                if exit_signal:
                    decisions.append(
                        self._close_trade(trade, ts, bar.close, trade.remaining_qty, "trail_sma_exit")
                    )

        return decisions

    def flatten(self, ts: datetime, price: float, reason: str = "manual_flatten") -> Decision | None:
        """Force-close the active trade (e.g. emergency flatten from Telegram/UI)."""
        if self.active_trade is None or self.active_trade.is_closed:
            return None
        trade = self.active_trade
        return self._close_trade(trade, ts, price, trade.remaining_qty, reason)

    def lock_for_news(self, ts: datetime, price: float, event_title: str) -> list[Decision]:
        """Flatten any open position/pending entries and block new entries for the rest of
        the session day (the news guard calls this ahead of high-impact releases). Idempotent
        against day_state - safe to call even if there's nothing open (e.g. still ARMED with
        no fill, or already DONE_FOR_DAY)."""
        decisions: list[Decision] = []
        if self.active_trade is not None and not self.active_trade.is_closed:
            decisions.append(self._close_trade(
                self.active_trade, ts, price, self.active_trade.remaining_qty, "news_lockout"
            ))
        self.day_state = DayState.DONE_FOR_DAY
        self.news_lock_reason = event_title
        decisions.append(
            Decision(
                "news_lockout",
                ts,
                f"News lockout: '{event_title}' - flattened and blocking new entries for the "
                f"rest of the day",
                {"event_title": event_title},
            )
        )
        return decisions
