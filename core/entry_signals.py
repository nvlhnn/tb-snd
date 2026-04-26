"""
Layer 4 — Entry Signal Detection

Detects confirmation signals when price enters a Supply or Demand zone:
  A. Bullish/Bearish Engulfing
  B. Pin Bar (Rejection Wick)
  C. Inside Bar
  D. Volume Absorption
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import List, Optional

import pandas as pd

from core.types import SignalType, Zone, ZoneType

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class EntryCandidate:
    """A potential entry signal detected at a zone."""
    signal_type: SignalType
    zone: Zone
    entry_price: float
    candle_idx: int       # positional index in the DataFrame
    confidence: int       # 1-3 (higher = more signals fired simultaneously)


class EntrySignalDetector:
    """
    Detects entry confirmation signals when price is inside a zone.

    Usage:
        detector = EntrySignalDetector()
        signals = detector.scan_zone(zone, df, current_idx)
    """

    def __init__(
        self,
        volume_absorption_multiplier: float = 2.0,
        pin_bar_wick_ratio: float = 2.0,
    ):
        self.vol_mult = volume_absorption_multiplier
        self.pin_wick_ratio = pin_bar_wick_ratio

    def scan_zone(
        self,
        zone: Zone,
        df: pd.DataFrame,
        current_idx: int,
    ) -> List[EntryCandidate]:
        """
        Scan for entry signals at the current candle index for a given zone.

        Returns list of EntryCandidate (can be multiple if signals confluence).
        """
        if current_idx < 1 or current_idx >= len(df):
            return []

        row = df.iloc[current_idx]
        in_zone = row["low"] <= zone.top and row["high"] >= zone.bottom
        if not in_zone:
            return []

        candidates: List[EntryCandidate] = []

        eng = self._check_engulfing(zone, df, current_idx)
        if eng:
            candidates.append(eng)

        pin = self._check_pin_bar(zone, df, current_idx)
        if pin:
            candidates.append(pin)

        ib = self._check_inside_bar(zone, df, current_idx)
        if ib:
            candidates.append(ib)

        vol = self._check_volume_absorption(zone, df, current_idx)
        if vol:
            candidates.append(vol)

        return candidates

    # ── Individual Checks ────────────────────────────────────────

    def _check_engulfing(
        self, zone: Zone, df: pd.DataFrame, idx: int
    ) -> Optional[EntryCandidate]:
        """Bullish/Bearish engulfing pattern inside zone."""
        prev = df.iloc[idx - 1]
        curr = df.iloc[idx]

        prev_body = abs(prev["close"] - prev["open"])
        curr_body = abs(curr["close"] - curr["open"])
        if curr_body == 0 or prev_body == 0:
            return None

        if zone.zone_type == ZoneType.DEMAND:
            if (
                prev["close"] < prev["open"]           # prev bearish
                and curr["close"] > curr["open"]        # curr bullish
                and curr["open"] <= prev["close"]
                and curr["close"] >= prev["open"]
            ):
                ratio = curr_body / prev_body
                conf = min(3, max(1, int(ratio)))
                return EntryCandidate(
                    signal_type=SignalType.ENGULFING,
                    zone=zone,
                    entry_price=float(curr["close"]),
                    candle_idx=idx,
                    confidence=conf,
                )
        else:
            if (
                prev["close"] > prev["open"]           # prev bullish
                and curr["close"] < curr["open"]        # curr bearish
                and curr["open"] >= prev["close"]
                and curr["close"] <= prev["open"]
            ):
                ratio = curr_body / prev_body
                conf = min(3, max(1, int(ratio)))
                return EntryCandidate(
                    signal_type=SignalType.ENGULFING,
                    zone=zone,
                    entry_price=float(curr["close"]),
                    candle_idx=idx,
                    confidence=conf,
                )
        return None

    def _check_pin_bar(
        self, zone: Zone, df: pd.DataFrame, idx: int
    ) -> Optional[EntryCandidate]:
        """Pin bar / rejection wick at zone boundary."""
        row = df.iloc[idx]
        body = abs(row["close"] - row["open"])
        if body == 0:
            return None

        lower_wick = min(row["open"], row["close"]) - row["low"]
        upper_wick = row["high"] - max(row["open"], row["close"])

        if zone.zone_type == ZoneType.DEMAND:
            if lower_wick >= self.pin_wick_ratio * body:
                if row["low"] <= zone.bottom and row["close"] >= zone.bottom:
                    conf = min(3, max(1, int(lower_wick / body)))
                    return EntryCandidate(
                        signal_type=SignalType.PIN_BAR,
                        zone=zone,
                        entry_price=float(row["close"]),
                        candle_idx=idx,
                        confidence=conf,
                    )
        else:
            if upper_wick >= self.pin_wick_ratio * body:
                if row["high"] >= zone.top and row["close"] <= zone.top:
                    conf = min(3, max(1, int(upper_wick / body)))
                    return EntryCandidate(
                        signal_type=SignalType.PIN_BAR,
                        zone=zone,
                        entry_price=float(row["close"]),
                        candle_idx=idx,
                        confidence=conf,
                    )
        return None

    def _check_inside_bar(
        self, zone: Zone, df: pd.DataFrame, idx: int
    ) -> Optional[EntryCandidate]:
        """Inside bar — range contained within previous candle."""
        prev = df.iloc[idx - 1]
        curr = df.iloc[idx]

        is_inside = curr["high"] <= prev["high"] and curr["low"] >= prev["low"]
        if not is_inside:
            return None

        entry_price = (
            float(curr["high"]) if zone.zone_type == ZoneType.DEMAND
            else float(curr["low"])
        )
        return EntryCandidate(
            signal_type=SignalType.INSIDE_BAR,
            zone=zone,
            entry_price=entry_price,
            candle_idx=idx,
            confidence=1,
        )

    def _check_volume_absorption(
        self, zone: Zone, df: pd.DataFrame, idx: int
    ) -> Optional[EntryCandidate]:
        """High volume + small body = absorption of opposing orders."""
        row = df.iloc[idx]
        vol_ma_col = df.get("volume_ma")
        if vol_ma_col is None:
            return None

        vol_ma_val = vol_ma_col.iloc[idx]
        if pd.isna(vol_ma_val) or vol_ma_val == 0:
            return None

        body = abs(row["close"] - row["open"])
        atr_col = df.get("atr")
        atr_val = float(atr_col.iloc[idx]) if atr_col is not None else None

        high_volume = row["volume"] >= self.vol_mult * vol_ma_val
        small_move = atr_val is not None and not pd.isna(atr_val) and body < 0.5 * atr_val

        if high_volume and small_move:
            conf = min(3, max(1, int(row["volume"] / vol_ma_val)))
            return EntryCandidate(
                signal_type=SignalType.VOLUME_ABSORPTION,
                zone=zone,
                entry_price=float(row["close"]),
                candle_idx=idx,
                confidence=conf,
            )
        return None
