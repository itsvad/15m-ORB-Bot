"""A hand-maintained economic calendar - the reliable fallback (and, until the Financial
Juice scraper is validated, the primary source) for scheduled high-impact releases.

FOMC/CPI/PPI dates are published by the Fed and BLS months in advance, so keeping a short
YAML file up to date is realistically more dependable than scraping a live page. See
config/news_calendar.yaml for the format and official sources to pull dates from.
"""
from __future__ import annotations

import logging
from datetime import date, datetime
from pathlib import Path

import yaml

from orb_bot.news.models import NewsEvent

logger = logging.getLogger("orb_bot.news.manual_calendar")


class ManualCalendar:
    def __init__(self, path: str):
        self.path = Path(path)

    def events_for(self, day: date) -> list[NewsEvent]:
        if not self.path.exists():
            return []
        try:
            raw = yaml.safe_load(self.path.read_text()) or {}
        except Exception:
            logger.exception("Failed to parse manual news calendar %s", self.path)
            return []

        events = []
        for entry in raw.get("events", []) or []:
            try:
                ts = datetime.fromisoformat(str(entry["datetime"]))
                if ts.date() != day:
                    continue
                events.append(NewsEvent(title=str(entry["title"]), time=ts, source="manual"))
            except Exception:
                logger.warning("Skipping malformed manual calendar entry: %r", entry)
        return events
