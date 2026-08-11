"""Replays 1-min OHLC bars from a CSV file - the default feed for dry-run mode.

CSV columns (header required): timestamp,open,high,low,close,volume
`timestamp` must be ISO-8601 and either carry a UTC offset or be interpreted as the
configured session timezone if naive.
"""
from __future__ import annotations

import asyncio
import csv
from collections.abc import AsyncIterator
from datetime import datetime
from zoneinfo import ZoneInfo

from orb_bot.data.feed import MarketDataFeed
from orb_bot.strategy.models import Bar


class ReplayFeed(MarketDataFeed):
    def __init__(self, csv_path: str, tz_name: str = "America/New_York", speed: float = 0.0):
        """speed: seconds to sleep between bars. 0 = as fast as possible (for testing/backtests)."""
        self.csv_path = csv_path
        self.tz = ZoneInfo(tz_name)
        self.speed = speed

    async def bars(self) -> AsyncIterator[Bar]:
        with open(self.csv_path, newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                ts = datetime.fromisoformat(row["timestamp"])
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=self.tz)
                yield Bar(
                    ts=ts,
                    open=float(row["open"]),
                    high=float(row["high"]),
                    low=float(row["low"]),
                    close=float(row["close"]),
                    volume=float(row.get("volume") or 0.0),
                )
                if self.speed > 0:
                    await asyncio.sleep(self.speed)
