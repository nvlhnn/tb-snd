"""
Layer 1 — Trend Filter

Determines the higher-timeframe trend direction using EMA(50) on
4H and 1H charts. Only zones aligned with the trend are traded.

Method A (EMA-based):
  BULLISH  = Close > EMA50 on BOTH 4H and 1H
  BEARISH  = Close < EMA50 on BOTH 4H and 1H
  SIDEWAYS = 4H and 1H disagree → no trades
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Optional

import pandas as pd

from core.indicators import compute_indicators
from core.types import TrendDirection, TrendState

logger = logging.getLogger(__name__)


class TrendFilter:
    """
    Evaluates trend direction from higher-timeframe OHLCV data.
    
    Usage:
        tf = TrendFilter(ema_period=50)
        trend = tf.evaluate(df_4h, df_1h)
        if trend.direction == TrendDirection.BULLISH:
            # trade demand zones only
    """

    def __init__(self, ema_period: int = 50):
        self.ema_period = ema_period

    def evaluate(
        self,
        df_4h: pd.DataFrame,
        df_1h: pd.DataFrame,
        current_price: Optional[float] = None,
    ) -> TrendState:
        """
        Evaluate trend from 4H and 1H data.
        
        Args:
            df_4h: 4H OHLCV DataFrame with at least `ema_period` rows.
            df_1h: 1H OHLCV DataFrame with at least `ema_period` rows.
            current_price: Override latest close price (for real-time).
        
        Returns:
            TrendState with direction, EMA values, and distances.
        """
        # Calculate EMA on each timeframe
        df_4h = compute_indicators(df_4h, ema_period=self.ema_period)
        df_1h = compute_indicators(df_1h, ema_period=self.ema_period)

        # Get latest values
        ema_4h = df_4h["ema"].iloc[-1]
        ema_1h = df_1h["ema"].iloc[-1]

        price = current_price if current_price is not None else df_1h["close"].iloc[-1]
        timestamp = df_1h.index[-1] if isinstance(df_1h.index[-1], datetime) else datetime.utcnow()

        # Determine direction
        above_4h = price > ema_4h
        above_1h = price > ema_1h

        if above_4h and above_1h:
            direction = TrendDirection.BULLISH
        elif not above_4h and not above_1h:
            direction = TrendDirection.BEARISH
        else:
            direction = TrendDirection.SIDEWAYS

        trend = TrendState(
            direction=direction,
            ema_4h=ema_4h,
            ema_1h=ema_1h,
            price_vs_4h=price - ema_4h,
            price_vs_1h=price - ema_1h,
            evaluated_at=timestamp,
        )

        logger.info(
            "Trend evaluated: %s | Price=%.2f | EMA50_4H=%.2f | EMA50_1H=%.2f",
            direction.value,
            price,
            ema_4h,
            ema_1h,
        )

        return trend

    def is_aligned(self, trend: TrendState, zone_type: str) -> bool:
        """
        Check if a zone type is aligned with the current trend.
        
        Rules:
          BULLISH trend  → only DEMAND zones
          BEARISH trend  → only SUPPLY zones
          SIDEWAYS       → nothing trades
        
        Args:
            trend: Current TrendState.
            zone_type: "DEMAND" or "SUPPLY".
        
        Returns:
            True if the zone is aligned with the trend.
        """
        if trend.direction == TrendDirection.SIDEWAYS:
            return False

        if trend.direction == TrendDirection.BULLISH and zone_type == "DEMAND":
            return True

        if trend.direction == TrendDirection.BEARISH and zone_type == "SUPPLY":
            return True

        return False
