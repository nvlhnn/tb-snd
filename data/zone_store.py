"""
Zone storage — SQLite persistence for detected zones.

Zones are persisted so the bot can:
  - Resume after restart without losing active zones
  - Track zone history for backtesting analysis
  - Enforce zone test limits across sessions
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import List, Optional

from core.types import PatternType, Zone, ZoneStatus, ZoneType

logger = logging.getLogger(__name__)

DB_PATH = Path(__file__).parent.parent / "data" / "zones.db"


class ZoneStore:
    """
    SQLite-backed zone storage.
    
    Usage:
        store = ZoneStore()
        store.save_zones(new_zones)
        active = store.get_active_zones("BTC/USDT")
    """

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or str(DB_PATH)
        self._init_db()

    def _init_db(self) -> None:
        """Create tables if they don't exist."""
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)

        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS zones (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    zone_type TEXT NOT NULL,
                    pattern TEXT NOT NULL,
                    top REAL NOT NULL,
                    bottom REAL NOT NULL,
                    origin_time TEXT NOT NULL,
                    quality_score INTEGER DEFAULT 0,
                    status TEXT DEFAULT 'FRESH',
                    test_count INTEGER DEFAULT 0,
                    atr_at_creation REAL DEFAULT 0,
                    impulse_body REAL DEFAULT 0,
                    consecutive_impulse INTEGER DEFAULT 1,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(symbol, origin_time, zone_type)
                )
            """)

            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_zones_symbol_status
                ON zones(symbol, status)
            """)

            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_zones_origin_time
                ON zones(origin_time)
            """)

        logger.info("Zone database initialized at %s", self.db_path)

    def save_zones(self, zones: List[Zone]) -> int:
        """
        Save or update zones in the database.
        
        Uses INSERT OR REPLACE to handle duplicates gracefully.
        
        Returns:
            Number of zones saved.
        """
        if not zones:
            return 0

        saved = 0
        with sqlite3.connect(self.db_path) as conn:
            for zone in zones:
                try:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO zones
                        (symbol, zone_type, pattern, top, bottom, origin_time,
                         quality_score, status, test_count, atr_at_creation,
                         impulse_body, consecutive_impulse, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            zone.symbol,
                            zone.zone_type.value,
                            zone.pattern.value,
                            zone.top,
                            zone.bottom,
                            zone.origin_time.isoformat(),
                            zone.quality_score,
                            zone.status.value,
                            zone.test_count,
                            zone.atr_at_creation,
                            zone.impulse_body,
                            zone.consecutive_impulse,
                            datetime.utcnow().isoformat(),
                        ),
                    )
                    saved += 1
                except sqlite3.Error as e:
                    logger.error("Failed to save zone %s: %s", zone, e)

        logger.info("Saved %d zones to database", saved)
        return saved

    def get_active_zones(
        self, symbol: Optional[str] = None
    ) -> List[Zone]:
        """
        Load all active (non-invalidated) zones from the database.
        
        Args:
            symbol: Filter by symbol. If None, returns all active zones.
        
        Returns:
            List of Zone objects.
        """
        query = """
            SELECT symbol, zone_type, pattern, top, bottom, origin_time,
                   quality_score, status, test_count, atr_at_creation,
                   impulse_body, consecutive_impulse
            FROM zones
            WHERE status != 'INVALID'
        """
        params = []

        if symbol is not None:
            query += " AND symbol = ?"
            params.append(symbol)

        query += " ORDER BY origin_time DESC"

        zones: List[Zone] = []
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(query, params).fetchall()

            for row in rows:
                try:
                    zone = Zone(
                        symbol=row[0],
                        zone_type=ZoneType(row[1]),
                        pattern=PatternType(row[2]),
                        top=row[3],
                        bottom=row[4],
                        origin_time=datetime.fromisoformat(row[5]),
                        quality_score=row[6],
                        status=ZoneStatus(row[7]),
                        test_count=row[8],
                        atr_at_creation=row[9],
                        impulse_body=row[10],
                        consecutive_impulse=row[11],
                    )
                    zones.append(zone)
                except (ValueError, TypeError) as e:
                    logger.error("Failed to load zone from row %s: %s", row, e)

        logger.debug("Loaded %d active zones%s", len(zones), f" for {symbol}" if symbol else "")
        return zones

    def get_zone_stats(self) -> dict:
        """Get summary statistics of all zones in the database."""
        with sqlite3.connect(self.db_path) as conn:
            total = conn.execute("SELECT COUNT(*) FROM zones").fetchone()[0]
            active = conn.execute(
                "SELECT COUNT(*) FROM zones WHERE status != 'INVALID'"
            ).fetchone()[0]
            by_type = conn.execute(
                "SELECT zone_type, COUNT(*) FROM zones GROUP BY zone_type"
            ).fetchall()
            by_pattern = conn.execute(
                "SELECT pattern, COUNT(*) FROM zones GROUP BY pattern"
            ).fetchall()
            avg_score = conn.execute(
                "SELECT AVG(quality_score) FROM zones"
            ).fetchone()[0]

        return {
            "total": total,
            "active": active,
            "by_type": dict(by_type),
            "by_pattern": dict(by_pattern),
            "avg_quality_score": round(avg_score or 0, 1),
        }

    def purge_old_zones(self, max_age_hours: int = 48) -> int:
        """
        Delete zones older than max_age_hours from the database.
        Returns the number of zones deleted.
        """
        cutoff = datetime.utcnow() - timedelta(hours=max_age_hours)

        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.execute(
                "DELETE FROM zones WHERE origin_time < ? AND status = 'INVALID'",
                (cutoff.isoformat(),),
            )
            deleted = cursor.rowcount

        if deleted > 0:
            logger.info("Purged %d old invalidated zones", deleted)

        return deleted
