from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum


class Side(str, Enum):
    LONG = "long"
    SHORT = "short"


class DayState(str, Enum):
    WAITING_FOR_RANGE = "waiting_for_range"      # before/during 09:30-09:45
    RANGE_INVALID = "range_invalid"               # range built but outside 10-32pt filter
    ARMED = "armed"                                # range valid, stop orders live, no fill yet
    IN_TRADE = "in_trade"
    DONE_FOR_DAY = "done_for_day"                  # max trades hit or flattened


class TradeState(str, Enum):
    OPEN_FULL = "open_full"           # no scale-out yet
    RUNNER = "runner"                 # partial taken, trailing remainder
    CLOSED = "closed"


@dataclass
class Bar:
    ts: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


@dataclass
class OpeningRange:
    high: float | None = None
    low: float | None = None
    start: datetime | None = None
    end: datetime | None = None

    @property
    def size(self) -> float | None:
        if self.high is None or self.low is None:
            return None
        return round(self.high - self.low, 4)

    def update(self, bar: Bar) -> None:
        self.high = bar.high if self.high is None else max(self.high, bar.high)
        self.low = bar.low if self.low is None else min(self.low, bar.low)


@dataclass
class Fill:
    ts: datetime
    qty: int
    price: float
    reason: str


@dataclass
class Trade:
    id: str
    symbol: str
    side: Side
    entry_price: float
    initial_stop: float
    qty: int
    r_dollars: float  # $ risk for the full original position
    opened_at: datetime

    state: TradeState = TradeState.OPEN_FULL
    stop_price: float = 0.0
    remaining_qty: int = 0
    breakeven_moved: bool = False
    partial_done: bool = False
    trail_qty_target: int = 0
    sma_window: list[float] = field(default_factory=list)
    fills: list[Fill] = field(default_factory=list)
    closed_at: datetime | None = None
    realized_pnl: float = 0.0
    exit_reason: str | None = None

    def __post_init__(self) -> None:
        self.stop_price = self.initial_stop
        self.remaining_qty = self.qty

    @property
    def one_r_points(self) -> float:
        return abs(self.entry_price - self.initial_stop)

    def r_multiple(self, price: float) -> float:
        risk = self.one_r_points
        if risk == 0:
            return 0.0
        if self.side == Side.LONG:
            return (price - self.entry_price) / risk
        return (self.entry_price - price) / risk

    def price_at_r(self, r: float) -> float:
        risk = self.one_r_points
        if self.side == Side.LONG:
            return self.entry_price + r * risk
        return self.entry_price - r * risk

    @property
    def is_closed(self) -> bool:
        return self.state == TradeState.CLOSED
