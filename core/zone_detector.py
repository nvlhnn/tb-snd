"""
Layer 2 — Zone Detection

Scans 15M OHLCV data for Supply & Demand base candle patterns:
  - DBR (Drop-Base-Rally) → Demand zone
  - RBD (Rally-Base-Drop) → Supply zone
  - RBR (Rally-Base-Rally) → Demand continuation
  - DBD (Drop-Base-Drop)  → Supply continuation

Each detected zone is scored for quality. Only zones with
score >= min_quality_score proceed to Layer 3 validation.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import List, Optional

import numpy as np
import pandas as pd

from config.settings import ZoneDetectionConfig
from core.indicators import compute_indicators, is_near_round_number
from core.types import (
    Candle,
    PatternType,
    Zone,
    ZoneStatus,
    ZoneType,
)

logger = logging.getLogger(__name__)


class ZoneDetector:
    """
    Detects SnD zones from 15M OHLCV data.
    
    Usage:
        detector = ZoneDetector(config)
        zones = detector.scan(df_15m, symbol="BTC/USDT")
    """

    def __init__(self, config: ZoneDetectionConfig):
        self.cfg = config

    # ── Public API ───────────────────────────────────────────

    def scan(
        self,
        df: pd.DataFrame,
        symbol: str,
        existing_zones: Optional[List[Zone]] = None,
        htf_zones: Optional[List[Zone]] = None,
    ) -> List[Zone]:
        """
        Scan DataFrame for new SnD zones.
        
        Args:
            df: 15M OHLCV DataFrame with indicators already computed
                (must have 'atr', 'volume_ma' columns).
            symbol: Trading pair symbol (e.g. "BTC/USDT").
            existing_zones: Currently active zones (to check overlap/freshness).
            htf_zones: Higher-timeframe zones for alignment scoring.
        
        Returns:
            List of newly detected Zone objects (scored, but NOT yet validated).
        """
        if "atr" not in df.columns:
            df = compute_indicators(df)

        existing_zones = existing_zones or []
        htf_zones = htf_zones or []

        new_zones: List[Zone] = []

        # Need at least 3 candles for pattern detection,
        # plus enough history for consecutive impulse check
        if len(df) < 5:
            return new_zones

        # Existing zone timestamps to avoid duplicates
        existing_origins = {z.origin_time for z in existing_zones}

        for i in range(1, len(df) - 1):
            # Skip if ATR is not available yet
            atr_val = df["atr"].iloc[i]
            if np.isnan(atr_val) or atr_val <= 0:
                continue

            prev_candle = self._row_to_candle(df, i - 1)
            base_candle = self._row_to_candle(df, i)
            next_candle = self._row_to_candle(df, i + 1)

            # Skip if base candle timestamp already exists in active zones
            if base_candle.timestamp in existing_origins:
                continue

            # Detect pattern
            pattern = self._classify_pattern(prev_candle, base_candle, next_candle, atr_val)

            if pattern is None:
                continue

            # Determine zone type
            if pattern in (PatternType.DBR, PatternType.RBR):
                zone_type = ZoneType.DEMAND
            else:
                zone_type = ZoneType.SUPPLY

            # Skip continuation patterns if disabled
            if not self.cfg.include_continuation and pattern in (
                PatternType.RBR,
                PatternType.DBD,
            ):
                continue

            # Count consecutive impulse candles after the base
            consecutive = self._count_consecutive_impulse(
                df, i + 1, zone_type, atr_val
            )

            # Create zone
            zone = Zone(
                zone_type=zone_type,
                pattern=pattern,
                top=base_candle.high,
                bottom=base_candle.low,
                origin_time=base_candle.timestamp,
                symbol=symbol,
                atr_at_creation=atr_val,
                impulse_body=next_candle.body,
                consecutive_impulse=consecutive,
            )

            # Score the zone
            zone.quality_score = self._score_zone(
                zone, df, i, existing_zones, htf_zones
            )

            # Only keep zones that meet minimum score
            if zone.quality_score >= self.cfg.min_quality_score:
                new_zones.append(zone)
                logger.info(
                    "Zone detected: %s | score=%d | %s",
                    zone,
                    zone.quality_score,
                    zone.reliability,
                )
            else:
                logger.debug(
                    "Zone rejected (score=%d < %d): %s",
                    zone.quality_score,
                    self.cfg.min_quality_score,
                    zone,
                )

        return new_zones

    def update_zone_states(
        self,
        zones: List[Zone],
        current_price: float,
        current_time: datetime,
    ) -> List[Zone]:
        """
        Update zone statuses based on current price and time.
        
        Invalidation rules:
          1. Price closed beyond the zone (demand: close < zone.bottom)
          2. Zone is older than max_zone_age_hours
          3. Zone tested >= max_zone_tests times
        
        Returns the same list with zones mutated in place.
        """
        age_limit = timedelta(hours=self.cfg.max_zone_age_hours)

        for zone in zones:
            if not zone.is_active:
                continue

            # Check age
            if current_time - zone.origin_time > age_limit:
                zone.invalidate(reason="stale")
                logger.info("Zone invalidated (stale): %s", zone)
                continue

            # Check if price has broken through the zone
            if zone.zone_type == ZoneType.DEMAND and current_price < zone.bottom:
                zone.invalidate(reason="price_broke_below")
                logger.info("Zone invalidated (price broke below): %s", zone)
            elif zone.zone_type == ZoneType.SUPPLY and current_price > zone.top:
                zone.invalidate(reason="price_broke_above")
                logger.info("Zone invalidated (price broke above): %s", zone)

            # Check if price is testing the zone
            if zone.is_active and zone.bottom <= current_price <= zone.top:
                zone.record_test(max_tests=self.cfg.max_zone_tests)
                if not zone.is_active:
                    logger.info("Zone invalidated (max tests): %s", zone)

        return zones

    # ── Pattern Classification ───────────────────────────────

    def _classify_pattern(
        self,
        prev: Candle,
        base: Candle,
        departure: Candle,
        atr_val: float,
    ) -> Optional[PatternType]:
        """
        Classify the 3-candle pattern.
        
        Conditions:
          - Departure candle body > impulse_atr_multiplier × ATR (strong impulse)
          - Base candle body < base_atr_multiplier × ATR (small/indecision candle)
          - Previous and departure candles have the correct colors
        """
        impulse_threshold = self.cfg.impulse_atr_multiplier * atr_val
        base_threshold = self.cfg.base_atr_multiplier * atr_val

        # Base candle must be relatively small
        if base.body > base_threshold:
            return None

        # Departure candle must be a strong impulse
        if departure.body < impulse_threshold:
            return None

        # Classify based on candle colors
        if prev.is_bearish and departure.is_bullish:
            return PatternType.DBR  # Drop-Base-Rally → Demand

        if prev.is_bullish and departure.is_bearish:
            return PatternType.RBD  # Rally-Base-Drop → Supply

        if prev.is_bullish and departure.is_bullish:
            return PatternType.RBR  # Rally-Base-Rally → Demand (continuation)

        if prev.is_bearish and departure.is_bearish:
            return PatternType.DBD  # Drop-Base-Drop → Supply (continuation)

        return None

    # ── Zone Scoring ─────────────────────────────────────────

    def _score_zone(
        self,
        zone: Zone,
        df: pd.DataFrame,
        base_idx: int,
        existing_zones: List[Zone],
        htf_zones: List[Zone],
    ) -> int:
        """
        Score a zone based on the quality criteria.

        Scoring table:
          +2  Impulse candle body > 2× ATR (strong departure)
          +1  Zone aligns with 1H or 4H zone (HTF confluence)
          +1  Zone near round number / key level
          +1  2-3 consecutive impulse candles after base
          -2  Zone tested once already
          INVALIDATE  Zone tested 2+ times

        Note: FRESH bonus removed — all new zones are FRESH by definition
        so it was a constant +2 that lowered the effective quality bar.
        """
        score = 0
        atr_val = zone.atr_at_creation

        # +2: Impulse candle body > 2× ATR (genuinely strong departure)
        if zone.impulse_body > 2.0 * atr_val:
            score += 2

        # +1: Aligns with higher-timeframe zone
        if self._aligns_with_htf(zone, htf_zones):
            score += 1

        # +1: Near round number
        if is_near_round_number(zone.midpoint):
            score += 1

        # +1: 2-3 consecutive impulse candles after base
        if zone.consecutive_impulse >= 2:
            score += 1

        # -2: Zone tested once (shouldn't apply to new zones, but defensive)
        if zone.test_count == 1:
            score -= 2

        return score

    def _aligns_with_htf(self, zone: Zone, htf_zones: List[Zone]) -> bool:
        """Check if zone overlaps with any higher-timeframe zone of same type."""
        for htf in htf_zones:
            if htf.zone_type != zone.zone_type:
                continue
            if not htf.is_active:
                continue
            # Check overlap
            if zone.bottom <= htf.top and zone.top >= htf.bottom:
                return True
        return False

    def _count_consecutive_impulse(
        self,
        df: pd.DataFrame,
        start_idx: int,
        zone_type: ZoneType,
        atr_val: float,
    ) -> int:
        """
        Count consecutive impulse candles departing from the zone.
        An impulse candle is one with body > impulse_atr_multiplier × ATR
        in the direction matching the zone type.
        """
        count = 0
        threshold = self.cfg.impulse_atr_multiplier * atr_val

        for j in range(start_idx, min(start_idx + 4, len(df))):
            candle = self._row_to_candle(df, j)

            if candle.body < threshold:
                break

            if zone_type == ZoneType.DEMAND and candle.is_bullish:
                count += 1
            elif zone_type == ZoneType.SUPPLY and candle.is_bearish:
                count += 1
            else:
                break

        return max(count, 1)

    # ── Helpers ──────────────────────────────────────────────

    @staticmethod
    def _row_to_candle(df: pd.DataFrame, idx: int) -> Candle:
        """Convert a DataFrame row to a Candle object.

        Uses pd.Timestamp conversion to avoid falling back to
        datetime.utcnow() which would corrupt zone origin times.
        """
        row = df.iloc[idx]
        ts = pd.Timestamp(df.index[idx]).to_pydatetime()
        return Candle(
            timestamp=ts,
            open=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            close=float(row["close"]),
            volume=float(row["volume"]),
        )
