"""
Backtesting Engine — walk-forward simulation over historical OHLCV data.

Strategy replay:
  1. Walk candle-by-candle through 15M data (after warmup)
  2. At each bar, run zone detector on all candles seen so far
  3. Evaluate trend on 4H / 1H up to that bar
  4. For each active zone: check if price is touching it
  5. If yes: scan for entry signals (Layer 4)
  6. If signal found: simulate the trade and record outcome
  7. Enforce one trade at a time (no concurrent positions in backtest)
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Dict, List, Optional, Set

import pandas as pd

from config.settings import Settings
from core.entry_signals import EntryCandidate, EntrySignalDetector
from core.indicators import compute_indicators
from core.trend_filter import TrendFilter
from core.types import TrendDirection, Zone, ZoneType
from core.zone_detector import ZoneDetector
from core.zone_validator import ZoneValidator
from backtest.trade_simulator import SimulatedTrade, TradeSimulator

logger = logging.getLogger(__name__)


class BacktestEngine:
    """
    Walk-forward backtesting engine for the SnD strategy.

    Usage:
        engine = BacktestEngine(settings)
        trades = engine.run(df_15m, df_1h, df_4h, symbol="BTC/USDT")
    """

    def __init__(self, settings: Settings):
        self.cfg = settings
        self.trend_filter    = TrendFilter(ema_period=settings.indicators.ema_period)
        self.zone_detector   = ZoneDetector(settings.zone_detection)
        self.zone_validator  = ZoneValidator(settings.zone_detection, settings.filters)
        self.entry_detector  = EntrySignalDetector()
        self.trade_simulator = TradeSimulator(settings.risk, settings.trade_management)

    def run(
        self,
        df_15m: pd.DataFrame,
        df_1h: pd.DataFrame,
        df_4h: pd.DataFrame,
        symbol: str,
        warmup_candles: int = 100,
    ) -> List[SimulatedTrade]:
        """
        Run the full walk-forward backtest.

        Args:
            df_15m:         15M OHLCV DataFrame (primary timeframe).
            df_1h:          1H OHLCV DataFrame (trend confirmation).
            df_4h:          4H OHLCV DataFrame (primary trend).
            symbol:         Trading pair (e.g. "BTC/USDT").
            warmup_candles: Skip first N candles while indicators warm up.

        Returns:
            List of SimulatedTrade objects (one per triggered entry).
        """
        # Pre-compute all indicators on full history
        df_15m = compute_indicators(
            df_15m,
            atr_period=self.cfg.indicators.atr_period,
            ema_period=self.cfg.indicators.ema_period,
            volume_ma_period=self.cfg.indicators.volume_ma_period,
        )
        df_1h_ind = compute_indicators(df_1h, ema_period=self.cfg.indicators.ema_period)
        df_4h_ind = compute_indicators(df_4h, ema_period=self.cfg.indicators.ema_period)

        trades: List[SimulatedTrade] = []
        known_zone_origins: Set[datetime] = set()  # deduplicate zones
        open_until: int = -1  # index until which we're in a trade (no new entries)

        total = len(df_15m)
        logger.info("Backtesting %s — %d candles, warmup=%d", symbol, total, warmup_candles)

        open_until = -1
        active_zones: List[Zone] = []

        for i in range(warmup_candles, total - 1):

            # Skip if we're inside an active simulated trade
            if i <= open_until:
                continue

            # ── 1. Update existing zone states ───────────────────
            bar_time = df_15m.index[i]
            if not isinstance(bar_time, datetime):
                bar_time = pd.Timestamp(bar_time).to_pydatetime()
            
            current_price = df_15m["close"].iloc[i]
            if active_zones:
                self.zone_detector.update_zone_states(active_zones, current_price, bar_time)
                active_zones = [z for z in active_zones if z.is_active]

            # ── 2. Determine trend on higher timeframes ──────────
            # Slice HTF data to only what's visible at bar i
            df_1h_slice = df_1h_ind[df_1h_ind.index <= bar_time]
            df_4h_slice = df_4h_ind[df_4h_ind.index <= bar_time]

            if len(df_1h_slice) < self.cfg.indicators.ema_period:
                continue
            if len(df_4h_slice) < self.cfg.indicators.ema_period:
                continue

            trend = self.trend_filter.evaluate(df_4h_slice, df_1h_slice)
            if trend.direction == TrendDirection.SIDEWAYS:
                continue

            # ── 3. Detect zones (incremental lookback) ───────────
            lookback_start = max(0, i - 200)
            df_slice = df_15m.iloc[lookback_start : i + 1]
            
            raw_zones = self.zone_detector.scan(
                df_slice, symbol=symbol, existing_zones=active_zones
            )

            # Filter: keep only trend-aligned new zones
            aligned_new = [
                z for z in raw_zones
                if self.trend_filter.is_aligned(trend, z.zone_type.value)
                and z.origin_time not in known_zone_origins
            ]

            # ── 4. Validate new zones ────────────────────────────
            if aligned_new:
                validation_results = self.zone_validator.validate_all(
                    aligned_new, df_15m.iloc[: i + 1], active_zones=active_zones, current_time=bar_time, current_idx=i
                )
                valid_new = [r.zone for r in validation_results if r.is_valid]
                active_zones.extend(valid_new)
                for zone in valid_new:
                    known_zone_origins.add(zone.origin_time)

            if not active_zones:
                continue

            # ── 5. Scan for entry signals ────────────────────────
            atr_val = df_15m["atr"].iloc[i]
            if pd.isna(atr_val) or atr_val <= 0:
                continue

            best_entry: Optional[EntryCandidate] = None
            best_zone: Optional[Zone] = None

            for zone in active_zones:
                signals = self.entry_detector.scan_zone(zone, df_15m.iloc[: i + 1], i)
                if signals:
                    # Take highest-confidence signal
                    top = max(signals, key=lambda s: s.confidence)
                    if best_entry is None or top.confidence > best_entry.confidence:
                        best_entry = top
                        best_zone = zone

            if best_entry is None:
                continue

            # ── 5. Simulate the trade ────────────────────────────
            trade = self.trade_simulator.simulate(
                best_entry, df_15m, i, atr_val, symbol
            )
            trades.append(trade)

            # Block new entries until this trade finishes
            open_until = i + trade.duration_candles

            logger.debug(
                "Trade [%d/%d] %s %s → %s | %.2fR",
                len(trades), total, symbol,
                trade.signal_type, trade.outcome.value, trade.pnl_r,
            )

        logger.info(
            "Backtest complete: %s | %d trades | avg %.2fR",
            symbol, len(trades),
            sum(t.pnl_r for t in trades) / len(trades) if trades else 0.0,
        )
        return trades
