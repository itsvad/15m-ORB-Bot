from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from orb_bot.news.guard import NewsGuard
from orb_bot.news.models import NewsEvent, matches_keywords

ET = ZoneInfo("America/New_York")
KEYWORDS = ["CPI", "PPI", "Interest Rate", "FOMC"]


class FakeCalendar:
    def __init__(self, events):
        self._events = events

    def events_for(self, day: date):
        return [e for e in self._events if e.time.date() == day]


@pytest.mark.parametrize(
    "title,expected",
    [
        ("CPI m/m", True),
        ("Core CPI y/y", True),
        ("PPI m/m", True),
        ("FOMC Statement", True),
        ("FOMC Press Conference", True),
        ("Fed Interest Rate Decision", True),
        ("interest rate decision", True),  # case-insensitive
        ("Crude Oil Inventories", False),
        ("Unemployment Claims", False),
        ("Non-Farm Payrolls", False),
    ],
)
def test_matches_keywords(title, expected):
    assert matches_keywords(title, KEYWORDS) is expected


@pytest.mark.asyncio
async def test_due_event_fires_at_exactly_the_buffer_window():
    event = NewsEvent("CPI m/m", datetime(2026, 9, 11, 8, 30, tzinfo=ET), "manual")
    guard = NewsGuard(FakeCalendar([event]), None, KEYWORDS, buffer_minutes=2)

    await guard.refresh_if_needed(datetime(2026, 9, 11, 8, 27, tzinfo=ET))
    assert guard.due_event(datetime(2026, 9, 11, 8, 27, tzinfo=ET)) is None

    assert guard.due_event(datetime(2026, 9, 11, 8, 28, tzinfo=ET)) is not None
    assert guard.due_event(datetime(2026, 9, 11, 8, 30, tzinfo=ET)) is not None


@pytest.mark.asyncio
async def test_mark_triggered_prevents_refire_same_day():
    event = NewsEvent("FOMC Statement", datetime(2026, 9, 16, 14, 0, tzinfo=ET), "manual")
    guard = NewsGuard(FakeCalendar([event]), None, KEYWORDS, buffer_minutes=2)
    now = datetime(2026, 9, 16, 13, 59, tzinfo=ET)
    await guard.refresh_if_needed(now)

    due = guard.due_event(now)
    assert due is not None
    guard.mark_triggered(due)

    assert guard.due_event(datetime(2026, 9, 16, 14, 5, tzinfo=ET)) is None


@pytest.mark.asyncio
async def test_non_matching_events_never_trigger():
    event = NewsEvent("Crude Oil Inventories", datetime(2026, 9, 11, 10, 30, tzinfo=ET), "manual")
    guard = NewsGuard(FakeCalendar([event]), None, KEYWORDS, buffer_minutes=2)
    now = datetime(2026, 9, 11, 10, 30, tzinfo=ET)
    await guard.refresh_if_needed(now)
    assert guard.due_event(now) is None


@pytest.mark.asyncio
async def test_new_day_resets_triggered_state():
    day1_event = NewsEvent("CPI m/m", datetime(2026, 9, 11, 8, 30, tzinfo=ET), "manual")
    day2_event = NewsEvent("CPI m/m", datetime(2026, 9, 12, 8, 30, tzinfo=ET), "manual")
    guard = NewsGuard(FakeCalendar([day1_event, day2_event]), None, KEYWORDS, buffer_minutes=2)

    now1 = datetime(2026, 9, 11, 8, 30, tzinfo=ET)
    await guard.refresh_if_needed(now1)
    due1 = guard.due_event(now1)
    guard.mark_triggered(due1)

    now2 = datetime(2026, 9, 12, 8, 30, tzinfo=ET)
    await guard.refresh_if_needed(now2)
    assert guard.due_event(now2) is not None


@pytest.mark.asyncio
async def test_financial_juice_failure_falls_back_to_manual_only():
    class FailingProvider:
        async def fetch_events(self, day):
            raise RuntimeError("site unreachable")

    event = NewsEvent("PPI m/m", datetime(2026, 9, 10, 8, 30, tzinfo=ET), "manual")
    guard = NewsGuard(FakeCalendar([event]), FailingProvider(), KEYWORDS, buffer_minutes=2)
    now = datetime(2026, 9, 10, 8, 30, tzinfo=ET)
    await guard.refresh_if_needed(now)

    assert guard.due_event(now) is not None
    assert guard.status()["financial_juice_last_error"] == "site unreachable"
