"""Combines the manual calendar and (optionally) the Financial Juice scraper into a single
"is a high-impact event due" check the engine polls once per bar.

Behavior:
  * Every `refresh_seconds` (or on a new session day), refreshes today's matching events from
    the manual calendar plus, if enabled, Financial Juice. A Financial Juice fetch failure
    (network error, parsing error, site changed) is logged and swallowed - the guard falls
    back to whatever the manual calendar has, it never raises out of refresh() and never
    silently disables the filter.
  * `due_event(now)` returns the earliest un-triggered matching event whose lockout window
    has started (now >= event.time - buffer_minutes), or None.
  * `mark_triggered(event)` records that the lockout for that event has already fired, so the
    engine doesn't re-flatten every bar for the rest of the day.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

from orb_bot.news.financial_juice import FinancialJuiceProvider
from orb_bot.news.manual_calendar import ManualCalendar
from orb_bot.news.models import NewsEvent, matches_keywords

logger = logging.getLogger("orb_bot.news.guard")


class NewsGuard:
    def __init__(
        self,
        manual_calendar: ManualCalendar,
        financial_juice: FinancialJuiceProvider | None,
        keywords: list[str],
        buffer_minutes: int,
        refresh_seconds: int = 900,
    ):
        self.manual_calendar = manual_calendar
        self.financial_juice = financial_juice
        self.keywords = keywords
        self.buffer_minutes = buffer_minutes
        self.refresh_seconds = refresh_seconds

        self._current_date: date | None = None
        self._todays_events: list[NewsEvent] = []
        self._triggered_ids: set[str] = set()
        self._last_refresh: datetime | None = None
        self._last_fj_error: str | None = None

    def update_settings(self, keywords: list[str], buffer_minutes: int) -> None:
        self.keywords = keywords
        self.buffer_minutes = buffer_minutes

    async def refresh_if_needed(self, now: datetime) -> None:
        stale = (
            self._last_refresh is None
            or (now - self._last_refresh).total_seconds() >= self.refresh_seconds
        )
        if self._current_date != now.date() or stale:
            await self._refresh(now)

    async def _refresh(self, now: datetime) -> None:
        if self._current_date != now.date():
            self._triggered_ids.clear()
            self._current_date = now.date()

        events = list(self.manual_calendar.events_for(now.date()))

        if self.financial_juice is not None:
            try:
                events += await self.financial_juice.fetch_events(now.date())
                self._last_fj_error = None
            except Exception as exc:
                self._last_fj_error = str(exc)
                logger.warning(
                    "Financial Juice fetch failed (%s) - falling back to manual calendar only",
                    exc,
                )

        seen_ids: set[str] = set()
        matched: list[NewsEvent] = []
        for e in events:
            if e.id in seen_ids:
                continue
            seen_ids.add(e.id)
            if matches_keywords(e.title, self.keywords):
                matched.append(e)

        self._todays_events = sorted(matched, key=lambda e: e.time)
        self._last_refresh = now

    @property
    def todays_events(self) -> list[NewsEvent]:
        return list(self._todays_events)

    def due_event(self, now: datetime) -> NewsEvent | None:
        for event in self._todays_events:
            if event.id in self._triggered_ids:
                continue
            if now >= event.time - timedelta(minutes=self.buffer_minutes):
                return event
        return None

    def mark_triggered(self, event: NewsEvent) -> None:
        self._triggered_ids.add(event.id)

    def status(self) -> dict:
        upcoming = [e for e in self._todays_events if e.id not in self._triggered_ids]
        next_event = upcoming[0] if upcoming else None
        return {
            "enabled": True,
            "todays_matching_events": [
                {"title": e.title, "time": e.time.isoformat(), "source": e.source}
                for e in self._todays_events
            ],
            "next_event": (
                {"title": next_event.title, "time": next_event.time.isoformat()}
                if next_event
                else None
            ),
            "financial_juice_last_error": self._last_fj_error,
        }
