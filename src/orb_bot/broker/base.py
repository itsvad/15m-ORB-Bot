"""Broker interface.

The strategy (`orb_bot.strategy.orb.OrbStrategy`) is bar-driven: it decides internally,
from 1-min OHLC bars, when an entry would trigger, when a stop would be hit, and when a
scale-out/trail level is reached, and emits `Decision` records describing what happened.

A `Broker` is the execution layer that turns those decisions into side effects:
  * `SimulatorBroker` (dry-run) only logs/records them - no orders are ever sent anywhere.
  * `TradovateBroker` (live) mirrors them as real stop/bracket orders on the account so the
    live fills/stops match what the simulation decided, and reports back real fill prices.

This keeps strategy logic identical between dry-run and live - only the execution layer
changes.
"""
from __future__ import annotations

from abc import ABC, abstractmethod

from orb_bot.strategy.decisions import Decision


class Broker(ABC):
    name: str = "base"

    @abstractmethod
    async def connect(self) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...

    @abstractmethod
    async def apply_decision(self, decision: Decision) -> None:
        """React to a strategy decision (arm entries, fill, move stop, scale out, close, ...)."""

    @abstractmethod
    async def emergency_flatten(self, symbol: str) -> None:
        """Cancel all working orders and close any open position immediately, out-of-band
        from the normal decision flow (used by the Telegram/UI emergency-flatten control)."""
