"""
Core type definitions for the SnD Scalping Bot.

All domain objects are frozen dataclasses to enforce immutability.
State changes produce new instances rather than mutating existing ones.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Optional


# ── Enums ────────────────────────────────────────────────────


class ZoneType(str, Enum):
    """Whether the zone represents demand (buy) or supply (sell)."""
    DEMAND = "DEMAND"
    SUPPLY = "SUPPLY"


class PatternType(str, Enum):
    """
    The 3-candle pattern that formed the zone.
      DBR/RBD  =  reversal patterns  (highest reliability)
      RBR/DBD  =  continuation patterns
    """
    DBR = "DBR"  # Drop-Base-Rally → Demand
    RBD = "RBD"  # Rally-Base-Drop → Supply
    RBR = "RBR"  # Rally-Base-Rally → Demand (continuation)
    DBD = "DBD"  # Drop-Base-Drop → Supply (continuation)


class ZoneStatus(str, Enum):
    """Lifecycle state of a zone."""
    FRESH = "FRESH"          # Never retested
    TESTED = "TESTED"        # Retested once
    INVALIDATED = "INVALID"  # Broken / expired / tested 2+ times


class TrendDirection(str, Enum):
    """Higher-timeframe trend direction."""
    BULLISH = "BULLISH"
    BEARISH = "BEARISH"
    SIDEWAYS = "SIDEWAYS"


class SignalType(str, Enum):
    """Entry confirmation signal type."""
    ENGULFING = "ENGULFING"
    PIN_BAR = "PIN_BAR"
    INSIDE_BAR = "INSIDE_BAR"
    VOLUME_ABSORPTION = "VOLUME_ABSORPTION"


# ── Data Objects ─────────────────────────────────────────────


@dataclass(frozen=True)
class Candle:
    """Single OHLCV candlestick."""
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float

    @property
    def body(self) -> float:
        """Absolute body size (always positive)."""
        return abs(self.close - self.open)

    @property
    def body_top(self) -> float:
        """Top of the candle body."""
        return max(self.open, self.close)

    @property
    def body_bottom(self) -> float:
        """Bottom of the candle body."""
        return min(self.open, self.close)

    @property
    def upper_wick(self) -> float:
        """Upper shadow length."""
        return self.high - self.body_top

    @property
    def lower_wick(self) -> float:
        """Lower shadow length."""
        return self.body_bottom - self.low

    @property
    def full_range(self) -> float:
        """High - Low (true range of this single candle)."""
        return self.high - self.low

    @property
    def is_bullish(self) -> bool:
        return self.close > self.open

    @property
    def is_bearish(self) -> bool:
        return self.close < self.open

    @property
    def is_doji(self) -> bool:
        """Doji = body is less than 10% of full range."""
        if self.full_range == 0:
            return True
        return self.body / self.full_range < 0.10


@dataclass(frozen=True)
class TrendState:
    """Current trend assessment from Layer 1."""
    direction: TrendDirection
    ema_4h: float               # Current 4H EMA50 value
    ema_1h: float               # Current 1H EMA50 value
    price_vs_4h: float          # Signed distance: price - ema_4h
    price_vs_1h: float          # Signed distance: price - ema_1h
    evaluated_at: datetime


@dataclass
class Zone:
    """
    A Supply or Demand zone detected on the 15M timeframe.

    NOTE: This is the only mutable dataclass — zone state evolves
    as price interacts with it (FRESH → TESTED → INVALIDATED).
    """
    zone_type: ZoneType
    pattern: PatternType
    top: float                          # Zone upper boundary (base candle high)
    bottom: float                       # Zone lower boundary (base candle low)
    origin_time: datetime               # Timestamp of the base candle
    symbol: str                         # Trading pair, e.g. "BTC/USDT"
    quality_score: int = 0              # Quality score from zone scoring system
    status: ZoneStatus = ZoneStatus.FRESH
    test_count: int = 0                 # How many times price has retested
    atr_at_creation: float = 0.0        # ATR(14) value when zone was detected
    impulse_body: float = 0.0           # Departure candle body size
    consecutive_impulse: int = 1        # Count of consecutive impulse candles after base

    @property
    def width(self) -> float:
        """Zone width in price units."""
        return self.top - self.bottom

    @property
    def midpoint(self) -> float:
        """Zone midpoint price."""
        return (self.top + self.bottom) / 2

    @property
    def is_active(self) -> bool:
        """Whether this zone can still be traded."""
        return self.status != ZoneStatus.INVALIDATED

    @property
    def reliability(self) -> str:
        """Human-readable reliability based on pattern type."""
        if self.pattern in (PatternType.DBR, PatternType.RBD):
            return "HIGH (reversal)"
        return "MEDIUM (continuation)"

    def record_test(self, max_tests: int = 2) -> None:
        """
        Record a retest of this zone. Mutates in place.
        After max_tests, the zone is invalidated.
        """
        self.test_count += 1
        if self.test_count >= max_tests:
            self.status = ZoneStatus.INVALIDATED
        elif self.status == ZoneStatus.FRESH:
            self.status = ZoneStatus.TESTED

    def invalidate(self, reason: str = "") -> None:
        """Mark zone as invalidated."""
        self.status = ZoneStatus.INVALIDATED

    def __repr__(self) -> str:
        return (
            f"Zone({self.zone_type.value} {self.pattern.value} "
            f"{self.symbol} {self.bottom:.4f}-{self.top:.4f} "
            f"score={self.quality_score} {self.status.value})"
        )


@dataclass(frozen=True)
class EntrySignal:
    """
    A confirmed entry signal from Layer 4.
    Contains everything needed to place a trade.
    """
    symbol: str
    zone: Zone
    signal_type: SignalType
    direction: ZoneType                 # DEMAND = buy, SUPPLY = sell
    entry_price: float
    stop_loss: float
    tp1: float
    tp2: float
    tp3: Optional[float]                # May be None if trailing
    risk_distance: float
    position_size: float
    signal_time: datetime
    trend: TrendState
    confluence_count: int = 1           # How many signals fired simultaneously

    @property
    def reward_risk_ratio(self) -> float:
        """Expected RR based on TP2."""
        if self.risk_distance == 0:
            return 0.0
        return abs(self.tp2 - self.entry_price) / self.risk_distance
