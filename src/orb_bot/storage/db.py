"""SQLite-backed trade log + decision journal, and win-rate/profit-factor stats.

Kept as plain synchronous sqlite3 (fast, no server, single-writer) - the engine calls it via
asyncio.to_thread so it never blocks the event loop.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from orb_bot.strategy.decisions import Decision
from orb_bot.strategy.models import Trade

_SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
    id TEXT PRIMARY KEY,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    mode TEXT NOT NULL,
    entry_price REAL NOT NULL,
    initial_stop REAL NOT NULL,
    qty INTEGER NOT NULL,
    r_dollars REAL NOT NULL,
    opened_at TEXT NOT NULL,
    closed_at TEXT,
    exit_reason TEXT,
    realized_pnl REAL NOT NULL DEFAULT 0,
    state TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_id TEXT,
    mode TEXT NOT NULL,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    message TEXT NOT NULL,
    data TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
CREATE INDEX IF NOT EXISTS idx_trades_opened ON trades(opened_at);
"""


@dataclass
class Stats:
    total_trades: int
    wins: int
    losses: int
    scratches: int
    win_rate: float
    profit_factor: float | None
    gross_profit: float
    gross_loss: float
    net_pnl: float
    avg_r: float | None


class TradeStore:
    def __init__(self, db_path: str = "data/orb_bot.db"):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._lock = threading.Lock()
        conn = self._connect()
        conn.executescript(_SCHEMA)
        conn.commit()
        conn.close()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def upsert_trade(self, trade: Trade, mode: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO trades
                    (id, symbol, side, mode, entry_price, initial_stop, qty, r_dollars,
                     opened_at, closed_at, exit_reason, realized_pnl, state)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    closed_at=excluded.closed_at,
                    exit_reason=excluded.exit_reason,
                    realized_pnl=excluded.realized_pnl,
                    state=excluded.state
                """,
                (
                    trade.id,
                    trade.symbol,
                    trade.side.value,
                    mode,
                    trade.entry_price,
                    trade.initial_stop,
                    trade.qty,
                    trade.r_dollars,
                    trade.opened_at.isoformat(),
                    trade.closed_at.isoformat() if trade.closed_at else None,
                    trade.exit_reason,
                    trade.realized_pnl,
                    trade.state.value,
                ),
            )

    def log_decision(self, decision: Decision, mode: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO events (trade_id, mode, ts, kind, message, data) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    decision.data.get("trade_id"),
                    mode,
                    decision.ts.isoformat(),
                    decision.kind,
                    decision.message,
                    json.dumps(decision.data, default=str),
                ),
            )

    def recent_trades(self, limit: int = 100) -> list[dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM trades ORDER BY opened_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    def recent_events(self, limit: int = 200) -> list[dict]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    def stats(self, mode: str | None = None) -> Stats:
        with self._lock, self._connect() as conn:
            query = "SELECT realized_pnl, r_dollars FROM trades WHERE state='closed'"
            params: tuple = ()
            if mode:
                query += " AND mode=?"
                params = (mode,)
            rows = conn.execute(query, params).fetchall()

        pnls = [r["realized_pnl"] for r in rows]
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p < 0]
        scratches = [p for p in pnls if p == 0]
        gross_profit = sum(wins)
        gross_loss = abs(sum(losses))
        total = len(pnls)
        r_multiples = [
            r["realized_pnl"] / r["r_dollars"] for r in rows if r["r_dollars"]
        ]
        return Stats(
            total_trades=total,
            wins=len(wins),
            losses=len(losses),
            scratches=len(scratches),
            win_rate=(len(wins) / total * 100) if total else 0.0,
            profit_factor=(gross_profit / gross_loss) if gross_loss > 0 else None,
            gross_profit=gross_profit,
            gross_loss=gross_loss,
            net_pnl=sum(pnls),
            avg_r=(sum(r_multiples) / len(r_multiples)) if r_multiples else None,
        )
