"""Best-effort scraper for Financial Juice's public economic calendar.

STATUS: NOT VALIDATED. This was written without being able to load financialjuice.com from
the development environment (network egress to that domain was blocked), so the CSS
selectors and time-parsing below are an educated guess at their markup, not a confirmed
integration. Before trusting this in production:

  1. Run `python -m orb_bot.news.financial_juice` (see the CLI at the bottom of this file) -
     it fetches the page and prints every row it manages to parse as a NewsEvent.
  2. Open https://www.financialjuice.com/calendar in a browser, view source / inspect the
     calendar table, and compare against what step 1 printed.
  3. If rows are missing or titles/times look wrong, update NEWS_FJ_ROW_SELECTOR /
     NEWS_FJ_TITLE_SELECTOR / NEWS_FJ_TIME_SELECTOR / NEWS_FJ_TIMEZONE in .env (all CSS
     selectors, no code changes needed) and re-run step 1 until it matches.

Until validated, the news guard's manual calendar (config/news_calendar.yaml) is the more
reliable source for scheduled releases like FOMC/CPI/PPI, and the guard merges both - a
mis-scraped or unreachable Financial Juice page degrades to manual-calendar-only rather than
silently disabling the news filter (see news/guard.py).
"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime
from zoneinfo import ZoneInfo

import httpx
from bs4 import BeautifulSoup

from orb_bot.news.models import NewsEvent

logger = logging.getLogger("orb_bot.news.financial_juice")

_TIME_RE = re.compile(r"(\d{1,2}):(\d{2})\s*(am|pm)?", re.IGNORECASE)


class FinancialJuiceProvider:
    def __init__(
        self,
        url: str,
        timezone: str,
        row_selector: str,
        title_selector: str,
        time_selector: str,
        timeout: float = 10.0,
    ):
        self.url = url
        self.tz = ZoneInfo(timezone)
        self.row_selector = row_selector
        self.title_selector = title_selector
        self.time_selector = time_selector
        self.timeout = timeout

    async def fetch_events(self, day: date) -> list[NewsEvent]:
        """Best-effort: fetches the calendar page and returns events parsed for `day`.
        Financial Juice's default page load shows the current day/week, so this is only
        meaningful for day == today; the news guard only ever calls it that way.
        """
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.get(self.url, headers={"User-Agent": "Mozilla/5.0"})
            resp.raise_for_status()
        return self._parse(resp.text, day)

    def _parse(self, html: str, day: date) -> list[NewsEvent]:
        soup = BeautifulSoup(html, "html.parser")
        rows = soup.select(self.row_selector)
        events: list[NewsEvent] = []
        for row in rows:
            title_el = row.select_one(self.title_selector)
            time_el = row.select_one(self.time_selector)
            if not title_el or not time_el:
                continue
            title = title_el.get_text(strip=True)
            event_time = self._parse_time(time_el.get_text(strip=True), day)
            if not title or event_time is None:
                continue
            events.append(NewsEvent(title=title, time=event_time, source="financial_juice"))
        return events

    def _parse_time(self, text: str, day: date) -> datetime | None:
        m = _TIME_RE.search(text)
        if not m:
            return None
        hour, minute, ampm = int(m.group(1)), int(m.group(2)), m.group(3)
        if ampm:
            ampm = ampm.lower()
            if ampm == "pm" and hour != 12:
                hour += 12
            if ampm == "am" and hour == 12:
                hour = 0
        if not (0 <= hour <= 23):
            return None
        return datetime(day.year, day.month, day.day, hour, minute, tzinfo=self.tz)


async def _cli() -> None:  # pragma: no cover - manual validation tool, see module docstring
    import sys

    from orb_bot.config import settings

    provider = FinancialJuiceProvider(
        url=settings.news_fj_url,
        timezone=settings.news_fj_timezone,
        row_selector=settings.news_fj_row_selector,
        title_selector=settings.news_fj_title_selector,
        time_selector=settings.news_fj_time_selector,
    )
    today = datetime.now(provider.tz).date()
    try:
        events = await provider.fetch_events(today)
    except Exception as exc:
        print(f"FAILED to fetch/parse {settings.news_fj_url}: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc

    if not events:
        print("No events parsed. Selectors likely need adjusting - see this file's docstring.")
        return
    print(f"Parsed {len(events)} event(s) for {today}:")
    for e in sorted(events, key=lambda ev: ev.time):
        print(f"  {e.time.strftime('%H:%M %Z')}  {e.title}")


if __name__ == "__main__":  # pragma: no cover
    import asyncio

    asyncio.run(_cli())
