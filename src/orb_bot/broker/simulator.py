from __future__ import annotations

import logging

from orb_bot.broker.base import Broker
from orb_bot.strategy.decisions import Decision

logger = logging.getLogger("orb_bot.broker.simulator")


class SimulatorBroker(Broker):
    """Dry-run broker: never places a real order. Every decision the strategy makes is
    simply logged (the engine layer is responsible for persisting it to the trade log and
    forwarding it to Telegram/UI). Fills/exits are already computed by the strategy against
    bar data, so this class has nothing to do but record that it "would have" acted.
    """

    name = "simulator"

    def __init__(self) -> None:
        self.connected = False

    async def connect(self) -> None:
        self.connected = True
        logger.info("SimulatorBroker connected (DRY RUN - no real orders will be placed)")

    async def close(self) -> None:
        self.connected = False

    async def apply_decision(self, decision: Decision) -> None:
        logger.info("[DRY RUN] %s: %s", decision.kind, decision.message)

    async def emergency_flatten(self, symbol: str) -> None:
        logger.warning("[DRY RUN] emergency_flatten(%s) - no real position to close", symbol)
