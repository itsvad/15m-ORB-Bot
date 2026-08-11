"""Generates a synthetic random-walk 1-min bar stream covering full trading sessions.

Useful for smoke-testing the whole pipeline (engine, broker, Telegram, UI, trade log) without
needing a real historical CSV. Not intended to represent realistic ES price action - just
enough structure (an opening range plus a directional drift) to regularly produce breakouts.
"""
from __future__ import annotations

import asyncio
import random
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from orb_bot.data.feed import MarketDataFeed
from orb_bot.strategy.models import Bar


class SyntheticFeed(MarketDataFeed):
    def __init__(
        self,
        tz_name: str = "America/New_York",
        start_date: datetime | None = None,
        num_days: int = 5,
        session_open: str = "09:30",
        session_close: str = "16:00",
        base_price: float = 5000.0,
        bar_volatility_points: float = 1.5,
        seed: int | None = 7,
        speed: float = 0.0,
    ):
        self.tz = ZoneInfo(tz_name)
        self.start_date = start_date or datetime.now(self.tz)
        self.num_days = num_days
        oh, om = (int(x) for x in session_open.split(":"))
        ch, cm = (int(x) for x in session_close.split(":"))
        self.open_h, self.open_m = oh, om
        self.close_h, self.close_m = ch, cm
        self.base_price = base_price
        self.vol = bar_volatility_points
        self.rng = random.Random(seed)
        self.speed = speed

    async def bars(self) -> AsyncIterator[Bar]:
        price = self.base_price
        day = self.start_date.date()
        days_emitted = 0
        while days_emitted < self.num_days:
            if day.weekday() < 5:  # skip weekends
                session_start = datetime(
                    day.year, day.month, day.day, self.open_h, self.open_m, tzinfo=self.tz
                )
                session_end = datetime(
                    day.year, day.month, day.day, self.close_h, self.close_m, tzinfo=self.tz
                )
                # bias the first 15 minutes tighter, then let a drift regime take over so
                # breakouts and range-filter skips both occur across a multi-day run
                drift = self.rng.uniform(-0.15, 0.15)
                ts = session_start
                while ts < session_end:
                    o = price
                    step = self.rng.gauss(drift, self.vol)
                    c = o + step
                    h = max(o, c) + abs(self.rng.gauss(0, self.vol * 0.4))
                    l = min(o, c) - abs(self.rng.gauss(0, self.vol * 0.4))
                    price = c
                    yield Bar(ts=ts, open=round(o, 2), high=round(h, 2), low=round(l, 2), close=round(c, 2))
                    if self.speed > 0:
                        await asyncio.sleep(self.speed)
                    ts += timedelta(minutes=1)
                days_emitted += 1
            day = day + timedelta(days=1)
