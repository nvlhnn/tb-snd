"""
Live Entry Engine Scanner — Phase 3

Runs a real-time loop that:
  1. Fetches fresh multi-timeframe candles for each pair
  2. Evaluates trend direction (4H / 1H)
  3. Detects and validates SnD zones on 15M
  4. Checks if current candle is touching any active zone
  5. Scans for entry confirmation signals (Layer 4)
  6. Calculates position size and trade spec
  7. Saves signals to DB and displays them in terminal

Scheduling: sleeps until the next 15M candle close, then fires.
"""

from __future__ import annotations

import logging
import time as time_mod
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional

import pandas as pd
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich import box

from config.settings import Settings
from core.entry_signals import EntrySignalDetector
from core.indicators import compute_indicators
from core.position_sizer import PositionSizer, TradeSpec
from core.trend_filter import TrendFilter
from core.types import TrendDirection, ZoneType
from core.zone_detector import ZoneDetector
from core.zone_validator import ZoneValidator
from data.binance_client import BinanceClient
from data.zone_store import ZoneStore
from engine.signal_store import EntrySignalRecord, SignalStatus, SignalStore

logger = logging.getLogger(__name__)
console = Console()


class LiveScanner:
    """
    Real-time entry signal scanner.

    Usage:
        scanner = LiveScanner(settings, account_balance=1000.0)
        scanner.run_forever(pairs)         # blocking loop
        scanner.scan_once(pairs)           # single scan pass
    """

    def __init__(self, settings: Settings, account_balance: float = 1_000.0):
        self.cfg             = settings
        self.account_balance = account_balance

        self.client          = BinanceClient(settings.exchange)
        self.trend_filter    = TrendFilter(ema_period=settings.indicators.ema_period)
        self.zone_detector   = ZoneDetector(settings.zone_detection)
        self.zone_validator  = ZoneValidator(settings.zone_detection, settings.filters)
        self.entry_detector  = EntrySignalDetector()
        self.position_sizer  = PositionSizer(settings.risk, settings.trade_management)
        self.zone_store      = ZoneStore()
        self.signal_store    = SignalStore()

    # ── Public API ────────────────────────────────────────────────

    def run_forever(self, pairs: List[str]) -> None:
        """
        Main loop: scan → sleep until next 15M close → repeat.
        Blocking. Catch KeyboardInterrupt to stop.
        """
        console.print(Panel.fit(
            "[bold cyan]SnD Entry Engine[/bold cyan] — Phase 3 LIVE\n"
            f"[dim]Pairs: {len(pairs)} | Balance: ${self.account_balance:,.0f}[/dim]",
            border_style="cyan",
        ))

        scan_count = 0
        while True:
            scan_count += 1
            now = datetime.now(timezone.utc)
            console.print(
                f"\n[dim]━━━ Scan #{scan_count} @ {now.strftime('%Y-%m-%d %H:%M:%S')} UTC ━━━[/dim]"
            )

            try:
                signals = self.scan_once(pairs)
                if signals:
                    self._display_signals(signals)
                else:
                    console.print("[dim]  No new entry signals this scan.[/dim]")
            except Exception as e:
                logger.error("Scan error: %s", e, exc_info=True)
                console.print(f"[red]Scan error: {e}[/red]")

            sleep_secs = self._seconds_until_next_15m()
            console.print(
                f"[dim]Next scan in {sleep_secs // 60}m {sleep_secs % 60}s "
                f"(next 15M close)...[/dim]"
            )
            time_mod.sleep(sleep_secs)

    def scan_once(self, pairs: List[str]) -> List[TradeSpec]:
        """
        Run a single scan pass across all pairs.

        Returns list of TradeSpec objects (new signals only).
        """
        new_specs: List[TradeSpec] = []

        for symbol in pairs:
            try:
                spec = self._scan_symbol(symbol)
                if spec:
                    new_specs.append(spec)
                time_mod.sleep(0.3)   # rate limit
            except Exception as e:
                logger.warning("Error scanning %s: %s", symbol, e)

        return new_specs

    # ── Core per-symbol scan ──────────────────────────────────────

    def _scan_symbol(self, symbol: str) -> Optional[TradeSpec]:
        """
        Full pipeline for one symbol. Returns a TradeSpec if signal found.
        """
        # Fetch data
        data = self.client.fetch_multi_timeframe(
            symbol,
            tf_primary=self.cfg.timeframes.primary,
            tf_trend_mid=self.cfg.timeframes.trend_mid,
            tf_trend_high=self.cfg.timeframes.trend_high,
            limit_primary=200,
            limit_trend=100,
        )
        df_15m = data[self.cfg.timeframes.primary]
        df_1h  = data[self.cfg.timeframes.trend_mid]
        df_4h  = data[self.cfg.timeframes.trend_high]

        if df_15m.empty or df_1h.empty or df_4h.empty:
            return None

        # Compute indicators
        df_15m = compute_indicators(
            df_15m,
            atr_period=self.cfg.indicators.atr_period,
            ema_period=self.cfg.indicators.ema_period,
            volume_ma_period=self.cfg.indicators.volume_ma_period,
        )

        # Layer 1: Trend
        trend = self.trend_filter.evaluate(df_4h, df_1h)
        if trend.direction == TrendDirection.SIDEWAYS:
            logger.debug("%s: sideways, skip", symbol)
            return None

        # Layer 2: Zone Detection (on last 200 candles)
        existing = self.zone_store.get_active_zones(symbol)
        
        now = datetime.utcnow()
        current_idx = len(df_15m) - 2   # second-to-last (last is live/incomplete)
        current_price = df_15m["close"].iloc[current_idx]
        
        # Update states of existing zones (test count, invalidation)
        if existing:
            self.zone_detector.update_zone_states(existing, current_price, now)
            self.zone_store.save_zones(existing)
            # Filter out invalidated ones for the rest of the pipeline
            existing = [z for z in existing if z.is_active]

        raw_zones = self.zone_detector.scan(df_15m, symbol=symbol, existing_zones=existing)

        # Merge newly detected with existing active zones
        all_zones = existing + raw_zones

        # Filter by trend alignment
        aligned = [
            z for z in all_zones
            if self.trend_filter.is_aligned(trend, z.zone_type.value)
        ]
        if not aligned:
            return None

        # Layer 3: Validate
        results = self.zone_validator.validate_all(
            aligned, df_15m, active_zones=existing, current_time=now, current_idx=current_idx
        )
        valid_zones = [r.zone for r in results if r.is_valid]

        # Save new valid zones
        new_valid = [z for z in valid_zones if z not in existing]
        if new_valid:
            self.zone_store.save_zones(new_valid)

        # Layer 4: Entry signals on most recent candle
        current_idx = len(df_15m) - 2   # second-to-last (last is live/incomplete)
        atr_val = df_15m["atr"].iloc[current_idx]
        if pd.isna(atr_val) or atr_val <= 0:
            return None

        for zone in valid_zones:
            # Skip if already signalled for this zone
            if self.signal_store.already_signalled(symbol, zone.origin_time, zone.zone_type):
                continue

            signals = self.entry_detector.scan_zone(zone, df_15m, current_idx)
            if not signals:
                continue

            # Take highest-confidence signal
            best = max(signals, key=lambda s: s.confidence)

            # Calculate position spec
            spec = self.position_sizer.calculate(
                zone, best.entry_price, atr_val, self.account_balance, symbol
            )
            if spec is None:
                continue

            # Persist the signal
            record = EntrySignalRecord(
                id=None,
                symbol=symbol,
                direction=zone.zone_type,
                signal_type=best.signal_type.value,
                zone_origin_time=zone.origin_time,
                entry_price=spec.entry_price,
                stop_loss=spec.stop_loss,
                tp1=spec.tp1,
                tp2=spec.tp2,
                position_size=spec.position_size,
                risk_amount=spec.risk_amount,
                risk_pct=spec.risk_pct,
                quality_score=zone.quality_score,
                status=SignalStatus.PENDING,
                created_at=now,
            )
            self.signal_store.save(record)

            logger.info(
                "SIGNAL %s %s %s | Entry=%.4f SL=%.4f TP2=%.4f | Score=%d",
                symbol,
                "LONG" if zone.zone_type == ZoneType.DEMAND else "SHORT",
                best.signal_type.value,
                spec.entry_price, spec.stop_loss, spec.tp2,
                zone.quality_score,
            )
            return spec   # one signal per symbol per scan

        return None

    # ── Display ───────────────────────────────────────────────────

    def _display_signals(self, specs: List[TradeSpec]) -> None:
        table = Table(
            title=f"🔔 {len(specs)} New Entry Signal(s)",
            box=box.HEAVY_EDGE,
            show_lines=True,
        )
        table.add_column("Symbol",     style="bold white", width=14)
        table.add_column("Dir",        width=6)
        table.add_column("Signal",     width=20)
        table.add_column("Entry",      width=12)
        table.add_column("Stop Loss",  width=12)
        table.add_column("TP1",        width=12)
        table.add_column("TP2",        width=12)
        table.add_column("Size",       width=12)
        table.add_column("Risk $",     width=10)
        table.add_column("RR",         width=6)

        for spec in specs:
            dir_color = "green" if spec.direction == ZoneType.DEMAND else "red"
            dir_label = "LONG" if spec.direction == ZoneType.DEMAND else "SHORT"
            table.add_row(
                spec.symbol,
                f"[{dir_color}]{dir_label}[/{dir_color}]",
                "—",
                f"{spec.entry_price:.4f}",
                f"[red]{spec.stop_loss:.4f}[/red]",
                f"[yellow]{spec.tp1:.4f}[/yellow]",
                f"[green]{spec.tp2:.4f}[/green]",
                f"{spec.position_size:.4f}",
                f"${spec.risk_amount:.2f}",
                f"{spec.reward_risk_tp2:.1f}x",
            )

        console.print(table)

    # ── Scheduling ────────────────────────────────────────────────

    @staticmethod
    def _seconds_until_next_15m() -> int:
        """Calculate seconds until the next 15-minute candle close."""
        now = datetime.now(timezone.utc)
        minutes_past = now.minute % 15
        seconds_past = minutes_past * 60 + now.second
        remaining = (15 * 60) - seconds_past
        # Add 5s buffer for exchange to publish the closed candle
        return max(remaining + 5, 10)
