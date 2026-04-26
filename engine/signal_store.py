"""
Signal Store — SQLite persistence for entry signals.

Stores every generated entry signal so the engine can:
  - Avoid re-firing signals on the same zone
  - Track signal status (pending → triggered / expired)
  - Provide history for analysis
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import List, Optional

from core.types import ZoneType

logger = logging.getLogger(__name__)

DB_PATH = Path(__file__).parent.parent / "data" / "signals.db"


class SignalStatus(str, Enum):
    PENDING   = "PENDING"    # Waiting for order placement
    TRIGGERED = "TRIGGERED"  # Order was placed
    EXPIRED   = "EXPIRED"    # Zone invalidated before order
    CANCELLED = "CANCELLED"  # Manually cancelled


@dataclass
class EntrySignalRecord:
    """Persisted entry signal with full trade spec."""
    id: Optional[int]
    symbol: str
    direction: ZoneType
    signal_type: str
    zone_origin_time: datetime
    entry_price: float
    stop_loss: float
    tp1: float
    tp2: float
    position_size: float
    risk_amount: float
    risk_pct: float
    quality_score: int
    status: SignalStatus
    created_at: datetime
    updated_at: Optional[datetime] = None


class SignalStore:
    """
    SQLite-backed store for entry signals.

    Usage:
        store = SignalStore()
        store.save(signal_record)
        pending = store.get_pending(symbol="BTC/USDT")
    """

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or str(DB_PATH)
        self._init_db()

    def _init_db(self) -> None:
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS signals (
                    id               INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol           TEXT    NOT NULL,
                    direction        TEXT    NOT NULL,
                    signal_type      TEXT    NOT NULL,
                    zone_origin_time TEXT    NOT NULL,
                    entry_price      REAL    NOT NULL,
                    stop_loss        REAL    NOT NULL,
                    tp1              REAL    NOT NULL,
                    tp2              REAL    NOT NULL,
                    position_size    REAL    NOT NULL,
                    risk_amount      REAL    NOT NULL,
                    risk_pct         REAL    NOT NULL,
                    quality_score    INTEGER DEFAULT 0,
                    status           TEXT    DEFAULT 'PENDING',
                    created_at       TEXT    NOT NULL,
                    updated_at       TEXT,
                    UNIQUE(symbol, zone_origin_time, direction)
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_signals_status
                ON signals(symbol, status)
            """)
        logger.info("Signal database initialised at %s", self.db_path)

    def save(self, sig: EntrySignalRecord) -> int:
        """Insert or replace a signal. Returns the row id."""
        with sqlite3.connect(self.db_path) as conn:
            cur = conn.execute("""
                INSERT OR REPLACE INTO signals
                (symbol, direction, signal_type, zone_origin_time,
                 entry_price, stop_loss, tp1, tp2,
                 position_size, risk_amount, risk_pct,
                 quality_score, status, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (
                sig.symbol,
                sig.direction.value,
                sig.signal_type,
                sig.zone_origin_time.isoformat(),
                sig.entry_price,
                sig.stop_loss,
                sig.tp1,
                sig.tp2,
                sig.position_size,
                sig.risk_amount,
                sig.risk_pct,
                sig.quality_score,
                sig.status.value,
                sig.created_at.isoformat(),
                datetime.utcnow().isoformat(),
            ))
            return cur.lastrowid

    def get_pending(self, symbol: Optional[str] = None) -> List[EntrySignalRecord]:
        """Load all PENDING signals (optionally filtered by symbol)."""
        query = "SELECT * FROM signals WHERE status = 'PENDING'"
        params: list = []
        if symbol:
            query += " AND symbol = ?"
            params.append(symbol)
        query += " ORDER BY created_at DESC"

        records: List[EntrySignalRecord] = []
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            for row in conn.execute(query, params).fetchall():
                records.append(self._row_to_record(row))
        return records

    def update_status(self, signal_id: int, status: SignalStatus) -> None:
        """Update a signal's status."""
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "UPDATE signals SET status=?, updated_at=? WHERE id=?",
                (status.value, datetime.utcnow().isoformat(), signal_id),
            )

    def already_signalled(self, symbol: str, zone_origin_time: datetime, direction: ZoneType) -> bool:
        """Check if a signal was already generated for this zone."""
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute("""
                SELECT id FROM signals
                WHERE symbol=? AND zone_origin_time=? AND direction=?
                  AND status IN ('PENDING','TRIGGERED')
            """, (symbol, zone_origin_time.isoformat(), direction.value)).fetchone()
        return row is not None

    def get_stats(self) -> dict:
        """Summary stats for display."""
        with sqlite3.connect(self.db_path) as conn:
            total   = conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0]
            pending = conn.execute("SELECT COUNT(*) FROM signals WHERE status='PENDING'").fetchone()[0]
            by_sym  = conn.execute(
                "SELECT symbol, COUNT(*) FROM signals GROUP BY symbol"
            ).fetchall()
        return {"total": total, "pending": pending, "by_symbol": dict(by_sym)}

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> EntrySignalRecord:
        return EntrySignalRecord(
            id=row["id"],
            symbol=row["symbol"],
            direction=ZoneType(row["direction"]),
            signal_type=row["signal_type"],
            zone_origin_time=datetime.fromisoformat(row["zone_origin_time"]),
            entry_price=row["entry_price"],
            stop_loss=row["stop_loss"],
            tp1=row["tp1"],
            tp2=row["tp2"],
            position_size=row["position_size"],
            risk_amount=row["risk_amount"],
            risk_pct=row["risk_pct"],
            quality_score=row["quality_score"],
            status=SignalStatus(row["status"]),
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]) if row["updated_at"] else None,
        )
