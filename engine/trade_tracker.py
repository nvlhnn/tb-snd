"""
Trade Tracker — SQLite persistence for live/paper trades.

Tracks every open and closed trade with full order metadata.
This is the source of truth for the risk manager's P&L calculations.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime, date
from enum import Enum
from pathlib import Path
from typing import List, Optional

from core.types import ZoneType

logger = logging.getLogger(__name__)

DB_PATH = Path(__file__).parent.parent / "data" / "trades.db"


class TradeStatus(str, Enum):
    OPEN       = "OPEN"       # Entry filled, managing position
    CLOSED_TP  = "CLOSED_TP"  # Closed at TP (win)
    CLOSED_SL  = "CLOSED_SL"  # Closed at SL (loss)
    CLOSED_BE  = "CLOSED_BE"  # Closed at breakeven
    CANCELLED  = "CANCELLED"  # Entry not filled / cancelled


@dataclass
class TradeRecord:
    """Full lifecycle record of one trade."""
    id: Optional[int]
    symbol: str
    direction: ZoneType
    entry_price: float
    stop_loss: float
    tp1: float
    tp2: float
    position_size: float
    risk_amount: float
    status: TradeStatus
    entry_time: datetime
    exit_time: Optional[datetime]
    exit_price: Optional[float]
    pnl_pct: float            # Realised P&L as fraction (e.g. 0.02 = +2%)
    pnl_usdt: float           # Realised P&L in USDT
    # Order IDs (for live trading)
    entry_order_id: Optional[str]
    sl_order_id: Optional[str]
    tp1_order_id: Optional[str]
    tp2_order_id: Optional[str]


class TradeTracker:
    """
    SQLite-backed tracker for live and paper trades.

    Usage:
        tracker = TradeTracker()
        trade_id = tracker.open_trade(record)
        tracker.close_trade(trade_id, exit_price, pnl_pct, pnl_usdt, status)
    """

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or str(DB_PATH)
        self._init_db()

    def _init_db(self) -> None:
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS trades (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol          TEXT    NOT NULL,
                    direction       TEXT    NOT NULL,
                    entry_price     REAL    NOT NULL,
                    stop_loss       REAL    NOT NULL,
                    tp1             REAL    NOT NULL,
                    tp2             REAL    NOT NULL,
                    position_size   REAL    NOT NULL,
                    risk_amount     REAL    NOT NULL,
                    status          TEXT    DEFAULT 'OPEN',
                    entry_time      TEXT    NOT NULL,
                    exit_time       TEXT,
                    exit_price      REAL,
                    pnl_pct         REAL    DEFAULT 0,
                    pnl_usdt        REAL    DEFAULT 0,
                    entry_order_id  TEXT,
                    sl_order_id     TEXT,
                    tp1_order_id    TEXT,
                    tp2_order_id    TEXT
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_trades_status ON trades(status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_trades_symbol ON trades(symbol, status)")
        logger.info("Trade DB initialised at %s", self.db_path)

    def open_trade(self, rec: TradeRecord) -> int:
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.execute("""
                INSERT INTO trades
                (symbol, direction, entry_price, stop_loss, tp1, tp2,
                 position_size, risk_amount, status, entry_time,
                 entry_order_id, sl_order_id, tp1_order_id, tp2_order_id)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (
                rec.symbol, rec.direction.value,
                rec.entry_price, rec.stop_loss, rec.tp1, rec.tp2,
                rec.position_size, rec.risk_amount, TradeStatus.OPEN.value,
                rec.entry_time.isoformat(),
                rec.entry_order_id, rec.sl_order_id,
                rec.tp1_order_id, rec.tp2_order_id,
            ))
            return cur.lastrowid

    def close_trade(
        self,
        trade_id: int,
        exit_price: float,
        pnl_pct: float,
        pnl_usdt: float,
        status: TradeStatus,
    ) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""
                UPDATE trades
                SET status=?, exit_time=?, exit_price=?, pnl_pct=?, pnl_usdt=?
                WHERE id=?
            """, (
                status.value, datetime.utcnow().isoformat(),
                exit_price, pnl_pct, pnl_usdt, trade_id,
            ))

    def update_orders(self, trade_id: int, **kwargs) -> None:
        """Update specific order ID fields (sl_order_id, tp1_order_id, etc.)."""
        allowed = {"sl_order_id", "tp1_order_id", "tp2_order_id", "entry_order_id", "status"}
        sets = {k: v for k, v in kwargs.items() if k in allowed}
        if not sets:
            return
        cols = ", ".join(f"{k}=?" for k in sets)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(f"UPDATE trades SET {cols} WHERE id=?", (*sets.values(), trade_id))

    def get_open_trades(self, symbol: Optional[str] = None) -> List[TradeRecord]:
        q = "SELECT * FROM trades WHERE status='OPEN'"
        params = []
        if symbol:
            q += " AND symbol=?"
            params.append(symbol)
        return self._fetch(q, params)

    def get_today_closed(self) -> List[TradeRecord]:
        today = date.today().isoformat()
        return self._fetch(
            "SELECT * FROM trades WHERE exit_time >= ? AND status != 'OPEN' AND status != 'CANCELLED'",
            [today],
        )

    def get_recent_closed(self, limit: int = 10) -> List[TradeRecord]:
        """Get the most recently closed trades regardless of day."""
        return self._fetch(
            "SELECT * FROM trades WHERE status != 'OPEN' AND status != 'CANCELLED' ORDER BY exit_time DESC LIMIT ?",
            [limit],
        )

    def get_stats(self) -> dict:
        with sqlite3.connect(self.db_path) as conn:
            total  = conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0]
            open_  = conn.execute("SELECT COUNT(*) FROM trades WHERE status='OPEN'").fetchone()[0]
            wins   = conn.execute("SELECT COUNT(*) FROM trades WHERE pnl_usdt > 0").fetchone()[0]
            losses = conn.execute("SELECT COUNT(*) FROM trades WHERE pnl_usdt < 0").fetchone()[0]
            total_pnl = conn.execute("SELECT COALESCE(SUM(pnl_usdt),0) FROM trades").fetchone()[0]
        return {
            "total": total, "open": open_,
            "wins": wins, "losses": losses,
            "total_pnl_usdt": round(total_pnl, 2),
        }

    def _fetch(self, query: str, params: list) -> List[TradeRecord]:
        records = []
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            for row in conn.execute(query, params).fetchall():
                records.append(TradeRecord(
                    id=row["id"], symbol=row["symbol"],
                    direction=ZoneType(row["direction"]),
                    entry_price=row["entry_price"], stop_loss=row["stop_loss"],
                    tp1=row["tp1"], tp2=row["tp2"],
                    position_size=row["position_size"], risk_amount=row["risk_amount"],
                    status=TradeStatus(row["status"]),
                    entry_time=datetime.fromisoformat(row["entry_time"]),
                    exit_time=datetime.fromisoformat(row["exit_time"]) if row["exit_time"] else None,
                    exit_price=row["exit_price"], pnl_pct=row["pnl_pct"], pnl_usdt=row["pnl_usdt"],
                    entry_order_id=row["entry_order_id"], sl_order_id=row["sl_order_id"],
                    tp1_order_id=row["tp1_order_id"], tp2_order_id=row["tp2_order_id"],
                ))
        return records
