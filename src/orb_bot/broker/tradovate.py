"""Tradovate REST/WebSocket broker for live (and demo) trading.

STATUS: implemented against Tradovate's publicly documented REST API shapes
(https://api.tradovate.com/), but not yet exercised against a real account. Before ever
setting ORB_MODE=live:
  1. Point TRADOVATE_ENV=demo at a Tradovate demo/paper account and run a full session.
  2. Verify order placement, stop modification, partial liquidation, and emergency flatten
     all behave as expected in the Tradovate web/desktop trader alongside this bot.
  3. Only then consider TRADOVATE_ENV=live with real capital, starting at minimum size.

Order model: the strategy's "armed" decision produces two opposite stop orders (the OCO
breakout entries). Once the strategy's bar-driven simulation determines one side filled, we
cancel the other side and place a separate protective stop order for the position (Tradovate
stop orders become market orders on trigger - there is no native bracket, so the protective
stop is a second order we manage ourselves). Partial exits use `order/placeorder` with a
Market order for the scale-out quantity; breakeven/trailing adjustments use
`order/modifyorder` on the protective stop.
"""
from __future__ import annotations

import logging
from typing import Any

import httpx

from orb_bot.broker.base import Broker
from orb_bot.config import Settings
from orb_bot.strategy.decisions import Decision
from orb_bot.strategy.models import Side

logger = logging.getLogger("orb_bot.broker.tradovate")

_ENV_HOSTS = {
    "demo": "https://demo.tradovateapi.com/v1",
    "live": "https://live.tradovateapi.com/v1",
}


class TradovateBroker(Broker):
    name = "tradovate"

    def __init__(self, settings: Settings):
        self.settings = settings
        self.base_url = _ENV_HOSTS[settings.tradovate_env]
        self._client = httpx.AsyncClient(base_url=self.base_url, timeout=10.0)
        self._access_token: str | None = None
        self._long_order_id: int | None = None
        self._short_order_id: int | None = None
        self._protective_stop_id: int | None = None
        self._current_side: Side | None = None
        self.connected = False

    @property
    def access_token(self) -> str | None:
        return self._access_token

    async def connect(self) -> None:
        payload = {
            "name": self.settings.tradovate_username,
            "password": self.settings.tradovate_password,
            "appId": self.settings.tradovate_app_id,
            "appVersion": self.settings.tradovate_app_version,
            "cid": self.settings.tradovate_cid,
            "sec": self.settings.tradovate_sec,
            "deviceId": self.settings.tradovate_device_id,
        }
        resp = await self._client.post("/auth/accesstokenrequest", json=payload)
        resp.raise_for_status()
        data = resp.json()
        if "accessToken" not in data:
            raise RuntimeError(f"Tradovate auth failed: {data}")
        self._access_token = data["accessToken"]
        self._client.headers["Authorization"] = f"Bearer {self._access_token}"
        self.connected = True
        logger.info("Connected to Tradovate (%s environment)", self.settings.tradovate_env)

    async def close(self) -> None:
        self.connected = False
        await self._client.aclose()

    async def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        resp = await self._client.post(path, json=body)
        resp.raise_for_status()
        return resp.json()

    async def _place_stop_order(self, action: str, qty: int, stop_price: float, symbol: str) -> int:
        body = {
            "accountId": int(self.settings.tradovate_account_id),
            "action": action,  # "Buy" | "Sell"
            "symbol": symbol,
            "orderQty": qty,
            "orderType": "Stop",
            "stopPrice": stop_price,
            "timeInForce": "GTC",
            "isAutomated": True,
        }
        result = await self._post("/order/placeorder", body)
        return result["orderId"]

    async def apply_decision(self, decision: Decision) -> None:
        d = decision.data
        try:
            if decision.kind == "armed":
                symbol = d.get("symbol", "ES")
                qty = d["qty"]
                self._long_order_id = await self._place_stop_order(
                    "Buy", qty, d["long_trigger"], symbol
                )
                self._short_order_id = await self._place_stop_order(
                    "Sell", qty, d["short_trigger"], symbol
                )
                logger.info("Placed OCO breakout stop orders: long=%s short=%s",
                            self._long_order_id, self._short_order_id)

            elif decision.kind == "entry_filled":
                self._current_side = Side(d["side"])
                cancel_id = self._short_order_id if self._current_side == Side.LONG else self._long_order_id
                if cancel_id is not None:
                    await self._post("/order/cancelorder", {"orderId": cancel_id})
                protective_action = "Sell" if self._current_side == Side.LONG else "Buy"
                self._protective_stop_id = await self._place_stop_order(
                    protective_action, d["qty"], d["stop"], d.get("symbol", "ES")
                )

            elif decision.kind == "stop_moved" and self._protective_stop_id is not None:
                await self._post(
                    "/order/modifyorder",
                    {"orderId": self._protective_stop_id, "stopPrice": d["new_stop"]},
                )

            elif decision.kind in ("partial_exit", "trade_closed"):
                if decision.kind == "trade_closed" and self._protective_stop_id is not None:
                    await self._post("/order/cancelorder", {"orderId": self._protective_stop_id})
                    self._protective_stop_id = None
                if d.get("reason") not in ("initial_stop", "breakeven_stop"):
                    close_action = "Sell" if self._current_side == Side.LONG else "Buy"
                    await self._post(
                        "/order/placeorder",
                        {
                            "accountId": int(self.settings.tradovate_account_id),
                            "action": close_action,
                            "symbol": d.get("symbol", "ES"),
                            "orderQty": d["qty"],
                            "orderType": "Market",
                            "isAutomated": True,
                        },
                    )
                if decision.kind == "trade_closed":
                    self._current_side = None
        except httpx.HTTPError:
            logger.exception("Tradovate order action failed for decision=%s", decision.kind)
            raise

    async def emergency_flatten(self, symbol: str) -> None:
        for order_id in (self._long_order_id, self._short_order_id, self._protective_stop_id):
            if order_id is not None:
                try:
                    await self._post("/order/cancelorder", {"orderId": order_id})
                except httpx.HTTPError:
                    logger.exception("Failed to cancel order %s during emergency flatten", order_id)
        await self._post(
            "/order/liquidateposition",
            {"accountId": int(self.settings.tradovate_account_id), "symbol": symbol},
        )
        self._long_order_id = self._short_order_id = self._protective_stop_id = None
        self._current_side = None
        logger.warning("EMERGENCY FLATTEN executed for %s", symbol)
