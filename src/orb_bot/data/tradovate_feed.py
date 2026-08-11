"""Live 1-min bar feed built from Tradovate's real-time market-data WebSocket.

STATUS: implemented against Tradovate's documented `md/subscribeQuote` websocket protocol
but not yet exercised against a live connection - validate against a demo account before
relying on it. Tradovate streams individual trade/quote ticks; this class aggregates them
into 1-min OHLC bars locally rather than depending on the exact shape of Tradovate's
server-side chart-subscription API, which keeps the aggregation logic simple and testable.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import websockets

from orb_bot.strategy.models import Bar

logger = logging.getLogger("orb_bot.data.tradovate_feed")

_MD_WS_URL = {
    "demo": "wss://md-demo.tradovateapi.com/v1/websocket",
    "live": "wss://md.tradovateapi.com/v1/websocket",
}


class TradovateFeed:
    def __init__(self, access_token: str, symbol: str, env: str = "demo", tz_name: str = "America/New_York"):
        self.access_token = access_token
        self.symbol = symbol
        self.url = _MD_WS_URL[env]
        self.tz = ZoneInfo(tz_name)

    async def bars(self) -> AsyncIterator[Bar]:
        async with websockets.connect(self.url) as ws:
            await ws.send(f"authorize\n0\n\n{self.access_token}")
            await ws.recv()  # auth ack
            await ws.send(f'md/subscribequote\n1\n\n{{"symbol":"{self.symbol}"}}')
            heartbeat_task = asyncio.create_task(self._heartbeat(ws))

            cur_bar: Bar | None = None
            cur_minute: datetime | None = None

            try:
                async for raw in ws:
                    if not raw or raw[0] not in "ao":
                        continue
                    frames = json.loads(raw[1:]) if raw[1:] else []
                    for frame in frames:
                        if frame.get("e") != "md":
                            continue
                        for quote in frame.get("d", {}).get("quotes", []):
                            entries = quote.get("entries", {})
                            trade = entries.get("Trade")
                            if not trade or "price" not in trade:
                                continue
                            price = float(trade["price"])
                            now = datetime.now(timezone.utc).astimezone(self.tz)
                            minute = now.replace(second=0, microsecond=0)

                            if cur_bar is None or minute != cur_minute:
                                if cur_bar is not None:
                                    yield cur_bar
                                cur_minute = minute
                                cur_bar = Bar(ts=minute, open=price, high=price, low=price, close=price)
                            else:
                                cur_bar.high = max(cur_bar.high, price)
                                cur_bar.low = min(cur_bar.low, price)
                                cur_bar.close = price
            finally:
                heartbeat_task.cancel()

    async def _heartbeat(self, ws) -> None:  # pragma: no cover - Tradovate requires periodic 'h' pings
        while True:
            await asyncio.sleep(2.5)
            await ws.send("[]")
