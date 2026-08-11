from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator

from orb_bot.strategy.models import Bar


class MarketDataFeed(ABC):
    """Produces a stream of closed 1-min OHLC bars for the engine to feed into the strategy."""

    @abstractmethod
    def bars(self) -> AsyncIterator[Bar]:
        """Async-iterate closed bars indefinitely (live feeds) or until exhausted (replay)."""
