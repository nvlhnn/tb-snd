"""
Layer 3 — Zone Validation

Filters detected zones through a strict checklist before they
can be considered for entry. A zone must pass ALL conditions.

Valid Zone Checklist:
  ✅ Departure: price left zone within 3 candles after base
  ✅ Zone width ≤ 1.5 × ATR(14)
  ✅ Price has NOT closed inside the zone before this re-test
  ✅ Zone does NOT overlap with another active zone
  ✅ Zone was NOT formed during a volume anomaly (news spike)
  ✅ Current time is within active trading hours

Skip Conditions:
  ❌ Zone wider than 2× ATR
  ❌ Multiple overlapping zones at same level (congestion)
  ❌ Volume spike > 3× 20-period average at zone formation
  ❌ Zone already tested 2+ times
  ❌ Choppy price action inside zone (3+ doji candles)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, time
from typing import List, Optional, Tuple

import numpy as np
import pandas as pd

from config.settings import FiltersConfig, ZoneDetectionConfig
from core.types import Zone, ZoneStatus, ZoneType

logger = logging.getLogger(__name__)


@dataclass
class ValidationResult:
    """Result of zone validation with reason tracking."""
    is_valid: bool
    zone: Zone
    reasons: List[str]

    def __repr__(self) -> str:
        status = "PASS" if self.is_valid else "FAIL"
        return f"ValidationResult({status}: {self.zone} | {', '.join(self.reasons)})"


class ZoneValidator:
    """
    Validates detected zones through a series of quality checks.
    
    Usage:
        validator = ZoneValidator(zone_config, filter_config)
        results = validator.validate_all(zones, df_15m, active_zones)
        valid_zones = [r.zone for r in results if r.is_valid]
    """

    def __init__(
        self,
        zone_config: ZoneDetectionConfig,
        filter_config: FiltersConfig,
    ):
        self.zone_cfg = zone_config
        self.filter_cfg = filter_config

    # ── Public API ───────────────────────────────────────────

    def validate_all(
        self,
        zones: List[Zone],
        df: pd.DataFrame,
        active_zones: Optional[List[Zone]] = None,
        current_time: Optional[datetime] = None,
        current_idx: Optional[int] = None,
    ) -> List[ValidationResult]:
        """
        Validate a list of zones. Returns ValidationResult for each.

        Args:
            zones: Zones to validate (from ZoneDetector.scan()).
            df: 15M OHLCV DataFrame (with 'atr', 'volume_ma' columns).
            active_zones: Other currently active zones (for overlap check).
            current_time: Current UTC time (for trading hours check).
            current_idx: Current bar index. Bounds the prior-close-inside
                         check so valid retest zones aren't auto-rejected.

        Returns:
            List of ValidationResult objects.
        """
        active_zones = active_zones or []
        current_time = current_time or datetime.utcnow()
        # Default: scan up to (but not including) the last candle
        if current_idx is None:
            current_idx = len(df) - 1
        results: List[ValidationResult] = []

        for zone in zones:
            result = self.validate(zone, df, active_zones, current_time, current_idx)
            results.append(result)

            if result.is_valid:
                logger.info("Zone PASSED validation: %s", zone)
            else:
                logger.debug(
                    "Zone FAILED validation: %s | Reasons: %s",
                    zone,
                    ", ".join(result.reasons),
                )

        return results

    def validate(
        self,
        zone: Zone,
        df: pd.DataFrame,
        active_zones: List[Zone],
        current_time: datetime,
        current_idx: Optional[int] = None,
    ) -> ValidationResult:
        """
        Run all validation checks on a single zone.

        Returns ValidationResult with all failure reasons collected
        (doesn't short-circuit — useful for debugging).
        """
        if current_idx is None:
            current_idx = len(df) - 1
        reasons: List[str] = []

        # ── Check 1: Zone width ──────────────────────────────
        if not self._check_zone_width(zone):
            reasons.append(f"zone_too_wide (width={zone.width:.4f}, max={self.zone_cfg.max_zone_width_atr * zone.atr_at_creation:.4f})")

        # ── Check 2: Skip if wider than 2× ATR (hard reject)
        if zone.width > 2.0 * zone.atr_at_creation:
            reasons.append(f"zone_extremely_wide (>2×ATR)")

        # ── Check 3: Departure speed ────────────────────────
        if not self._check_departure_speed(zone, df):
            reasons.append("slow_departure (price didn't leave zone within 3 candles)")

        # ── Check 4: No prior close inside zone ─────────────
        if self._has_prior_close_inside(zone, df, current_idx):
            reasons.append("price_closed_inside_zone_before_retest")

        # ── Check 5: No overlap with active zones ───────────
        overlap_count = self._count_overlapping_zones(zone, active_zones)
        if overlap_count > 0:
            reasons.append(f"overlaps_with_{overlap_count}_active_zone(s)")

        # Check congestion: 2+ overlapping zones = skip
        if overlap_count >= 2:
            reasons.append("congestion_zone (multiple overlapping zones)")

        # ── Check 6: Volume anomaly at formation ────────────
        if self._formed_during_volume_spike(zone, df):
            reasons.append("volume_spike_at_formation (>3× avg)")

        # ── Check 7: Not already over-tested ────────────────
        if zone.test_count >= self.zone_cfg.max_zone_tests:
            reasons.append(f"over_tested ({zone.test_count} tests)")

        # ── Check 8: Trading hours ──────────────────────────
        if not self._is_within_trading_hours(current_time):
            reasons.append("outside_trading_hours")

        # ── Check 9: Choppy price action inside zone ────────
        if self._is_choppy_zone(zone, df):
            reasons.append("choppy_zone (3+ doji candles)")

        is_valid = len(reasons) == 0
        return ValidationResult(is_valid=is_valid, zone=zone, reasons=reasons)

    # ── Individual Checks ────────────────────────────────────

    def _check_zone_width(self, zone: Zone) -> bool:
        """Zone width must be ≤ max_zone_width_atr × ATR."""
        max_width = self.zone_cfg.max_zone_width_atr * zone.atr_at_creation
        return zone.width <= max_width

    def _check_departure_speed(self, zone: Zone, df: pd.DataFrame) -> bool:
        """
        Price must leave the zone within 3 candles after the base candle.
        "Leave" = candle closes entirely outside the zone range.
        """
        # Find the base candle index by timestamp
        base_idx = self._find_index_by_time(df, zone.origin_time)
        if base_idx is None:
            return True  # Can't verify, assume valid

        # Check candles i+1, i+2, i+3 after the base
        for offset in range(1, 4):
            check_idx = base_idx + offset
            if check_idx >= len(df):
                break

            close = df["close"].iloc[check_idx]

            if zone.zone_type == ZoneType.DEMAND and close > zone.top:
                return True
            elif zone.zone_type == ZoneType.SUPPLY and close < zone.bottom:
                return True

        return False

    def _has_prior_close_inside(
        self, zone: Zone, df: pd.DataFrame, current_idx: Optional[int] = None
    ) -> bool:
        """
        Check if any candle closed inside the zone between formation
        and the current bar index (exclusive). This prevents flagging
        legitimate retest candles as prior intrusions.
        """
        base_idx = self._find_index_by_time(df, zone.origin_time)
        if base_idx is None:
            return False

        # Start checking from 4 candles after base (after departure window)
        start = base_idx + 4
        # Only check up to (but not including) the current bar
        end = current_idx if current_idx is not None else len(df)
        if start >= end:
            return False

        for j in range(start, end):
            close = df["close"].iloc[j]
            if zone.bottom <= close <= zone.top:
                return True

        return False

    def _count_overlapping_zones(
        self, zone: Zone, active_zones: List[Zone]
    ) -> int:
        """Count how many active zones overlap with this zone."""
        count = 0
        for other in active_zones:
            if other.origin_time == zone.origin_time:
                continue  # Same zone
            if not other.is_active:
                continue
            if other.symbol != zone.symbol:
                continue

            # Check price overlap
            if zone.bottom <= other.top and zone.top >= other.bottom:
                count += 1

        return count

    def _formed_during_volume_spike(self, zone: Zone, df: pd.DataFrame) -> bool:
        """
        Check if the base candle was formed during a volume spike.
        Volume spike = volume > 3× 20-period volume MA.
        """
        base_idx = self._find_index_by_time(df, zone.origin_time)
        if base_idx is None:
            return False

        vol = df["volume"].iloc[base_idx]
        vol_ma = df.get("volume_ma")

        if vol_ma is None or np.isnan(vol_ma.iloc[base_idx]):
            return False

        return vol > 3.0 * vol_ma.iloc[base_idx]

    def _is_within_trading_hours(self, current_time: datetime) -> bool:
        """Check if current UTC time is within configured trading hours."""
        hours_cfg = self.filter_cfg.trading_hours_utc

        start = time.fromisoformat(hours_cfg.start)
        end = time.fromisoformat(hours_cfg.end)
        now = current_time.time()

        if start <= end:
            return start <= now <= end
        else:
            # Wraps midnight (e.g., 22:00 → 08:00)
            return now >= start or now <= end

    def _is_choppy_zone(self, zone: Zone, df: pd.DataFrame) -> bool:
        """
        Check if there are 3+ doji candles within the zone range
        around the formation time (indicates choppy/indecisive action).
        """
        base_idx = self._find_index_by_time(df, zone.origin_time)
        if base_idx is None:
            return False

        doji_count = 0
        # Check 5 candles around the base
        for offset in range(-2, 3):
            check_idx = base_idx + offset
            if check_idx < 0 or check_idx >= len(df):
                continue

            row = df.iloc[check_idx]
            full_range = row["high"] - row["low"]
            body = abs(row["close"] - row["open"])

            if full_range > 0 and body / full_range < 0.10:
                doji_count += 1

        return doji_count >= 3

    # ── Helpers ──────────────────────────────────────────────

    @staticmethod
    def _find_index_by_time(
        df: pd.DataFrame, target_time: datetime
    ) -> Optional[int]:
        """Find the positional index of a timestamp in the DataFrame.

        Safely handles get_loc() returning int, slice, or bool array.
        """
        if target_time in df.index:
            loc = df.index.get_loc(target_time)
            if isinstance(loc, (int, np.integer)):
                return int(loc)
            if isinstance(loc, slice):
                # Multiple matches — use first
                return loc.start
            if isinstance(loc, np.ndarray):
                # Boolean mask — return first True position
                idxs = np.where(loc)[0]
                return int(idxs[0]) if len(idxs) > 0 else None
            return None

        # Fuzzy match: find closest timestamp
        try:
            idx = df.index.get_indexer([target_time], method="nearest")[0]
            if idx >= 0:
                return int(idx)
        except (TypeError, KeyError):
            pass

        return None
