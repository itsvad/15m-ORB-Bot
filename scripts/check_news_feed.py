"""Standalone validation tool for the news guard - run this before trusting the news filter.

    PYTHONPATH=src python scripts/check_news_feed.py

Prints today's events from the manual calendar and (if enabled) Financial Juice, which of
them match the configured keywords, and when each would trigger a lockout. Use this to sanity
check config/news_calendar.yaml entries and, if NEWS_FJ_ENABLED=true, to see whether the
Financial Juice scraper is actually parsing real events (see news/financial_juice.py for how
to fix its selectors if not).
"""
from __future__ import annotations

import asyncio
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from orb_bot.config import load_risk_params, settings  # noqa: E402
from orb_bot.news.financial_juice import FinancialJuiceProvider  # noqa: E402
from orb_bot.news.guard import NewsGuard  # noqa: E402
from orb_bot.news.manual_calendar import ManualCalendar  # noqa: E402
from orb_bot.news.models import matches_keywords  # noqa: E402


async def main() -> None:
    params = load_risk_params()
    tz = ZoneInfo(params.session_timezone)
    now = datetime.now(tz)

    manual = ManualCalendar(settings.news_manual_calendar_path)
    fj = (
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
    guard = NewsGuard(
        manual_calendar=manual,
        financial_juice=fj,
        keywords=params.news_keywords,
        buffer_minutes=params.news_buffer_minutes,
        refresh_seconds=settings.news_fj_refresh_seconds,
    )

    print(f"Keywords: {params.news_keywords}")
    print(f"Buffer: {params.news_buffer_minutes} min before each matching event")
    print(f"Manual calendar: {settings.news_manual_calendar_path}")
    print(f"Financial Juice: {'enabled - ' + settings.news_fj_url if fj else 'disabled'}\n")

    manual_events = manual.events_for(now.date())
    print(f"Manual calendar events today ({len(manual_events)}):")
    for e in manual_events:
        flag = "MATCH" if matches_keywords(e.title, params.news_keywords) else "     "
        print(f"  [{flag}] {e.time.strftime('%H:%M %Z')}  {e.title}")

    if fj:
        try:
            fj_events = await fj.fetch_events(now.date())
            print(f"\nFinancial Juice events parsed today ({len(fj_events)}):")
            for e in fj_events:
                flag = "MATCH" if matches_keywords(e.title, params.news_keywords) else "     "
                print(f"  [{flag}] {e.time.strftime('%H:%M %Z')}  {e.title}")
            if not fj_events:
                print("  (none parsed - selectors likely need adjusting, see "
                      "news/financial_juice.py docstring)")
        except Exception as exc:
            print(f"\nFinancial Juice fetch FAILED: {exc}")
            print("  Falling back to manual calendar only, as the live bot would.")

    await guard.refresh_if_needed(now)
    print(f"\nMerged + keyword-matched events today ({len(guard.todays_events)}):")
    for e in guard.todays_events:
        lockout_at = e.time.strftime("%H:%M")
        print(f"  {e.time.strftime('%H:%M %Z')}  {e.title}  (source={e.source}, "
              f"flatten by {lockout_at} minus {params.news_buffer_minutes}min)")

    due = guard.due_event(now)
    print(f"\nRight now ({now.strftime('%H:%M %Z')}): "
          f"{'LOCKOUT DUE for ' + due.title if due else 'no lockout due'}")


if __name__ == "__main__":
    asyncio.run(main())
