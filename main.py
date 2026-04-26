from __future__ import annotations

import os as _os
_os.environ.setdefault("PYTHONIOENCODING", "utf-8")

"""
SnD Scalping Bot — Phase 1 Entry Point

Runs the zone detection pipeline:
  1. Fetch top 50 futures pairs from Binance
  2. For each pair: fetch multi-timeframe OHLCV data
  3. Layer 1: Evaluate trend direction (4H + 1H EMA50)
  4. Layer 2: Detect SnD zones on 15M chart
  5. Layer 3: Validate detected zones
  6. Store valid zones in SQLite
  7. Display results with rich terminal output
"""

import argparse
import logging
import sys
import time as time_mod
from datetime import datetime
from typing import Dict, List

from rich.console import Console
from rich.logging import RichHandler
from rich.panel import Panel
from rich.table import Table

from config import load_settings
from core.indicators import compute_indicators
from core.trend_filter import TrendFilter
from core.types import TrendDirection, TrendState, Zone, ZoneType
from core.zone_detector import ZoneDetector
from core.zone_validator import ZoneValidator
from data.binance_client import BinanceClient
from data.zone_store import ZoneStore

console = Console()


# ── Logging Setup ────────────────────────────────────────────


def setup_logging(level: str = "INFO") -> None:
    """Configure rich logging."""
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(message)s",
        datefmt="[%X]",
        handlers=[RichHandler(console=console, rich_tracebacks=True)],
    )


# ── Display Helpers ──────────────────────────────────────────


def display_header() -> None:
    """Show bot startup banner."""
    console.print(
        Panel.fit(
            "[bold cyan]SnD Scalping Bot[/bold cyan] — Phase 1: Zone Detector\n"
            "[dim]Supply & Demand base candle pattern scanner[/dim]",
            border_style="cyan",
        )
    )


def display_pairs(pairs: List[str]) -> None:
    """Show discovered pairs."""
    table = Table(title="Tradeable Pairs", show_lines=False)
    table.add_column("#", style="dim", width=4)
    table.add_column("Symbol", style="bold white")

    for i, pair in enumerate(pairs, 1):
        table.add_row(str(i), pair)

    console.print(table)


def display_trend(symbol: str, trend: TrendState) -> None:
    """Show trend evaluation result."""
    color_map = {
        TrendDirection.BULLISH: "green",
        TrendDirection.BEARISH: "red",
        TrendDirection.SIDEWAYS: "yellow",
    }
    color = color_map[trend.direction]

    console.print(
        f"  [{color}]>>>[/{color}] {symbol}: "
        f"[{color}]{trend.direction.value}[/{color}] "
        f"(4H EMA: {trend.ema_4h:.2f}, 1H EMA: {trend.ema_1h:.2f})"
    )


def display_zones(zones: List[Zone], title: str = "Detected Zones") -> None:
    """Show detected zones in a table."""
    if not zones:
        console.print(f"  [dim]No zones found[/dim]")
        return

    table = Table(title=title, show_lines=True)
    table.add_column("Symbol", style="bold white", width=14)
    table.add_column("Type", width=8)
    table.add_column("Pattern", width=8)
    table.add_column("Zone Range", width=24)
    table.add_column("Width", width=10)
    table.add_column("Score", width=6)
    table.add_column("Status", width=10)
    table.add_column("Reliability", width=16)
    table.add_column("Origin", width=18)

    for z in zones:
        type_color = "green" if z.zone_type == ZoneType.DEMAND else "red"
        table.add_row(
            z.symbol,
            f"[{type_color}]{z.zone_type.value}[/{type_color}]",
            z.pattern.value,
            f"{z.bottom:.4f} — {z.top:.4f}",
            f"{z.width:.4f}",
            str(z.quality_score),
            z.status.value,
            z.reliability,
            z.origin_time.strftime("%m-%d %H:%M"),
        )

    console.print(table)


def display_summary(
    total_pairs: int,
    trends: Dict[str, TrendState],
    all_zones: List[Zone],
    valid_zones: List[Zone],
) -> None:
    """Show final summary."""
    bullish = sum(1 for t in trends.values() if t.direction == TrendDirection.BULLISH)
    bearish = sum(1 for t in trends.values() if t.direction == TrendDirection.BEARISH)
    sideways = sum(1 for t in trends.values() if t.direction == TrendDirection.SIDEWAYS)

    demand = sum(1 for z in valid_zones if z.zone_type == ZoneType.DEMAND)
    supply = sum(1 for z in valid_zones if z.zone_type == ZoneType.SUPPLY)

    console.print()
    console.print(
        Panel(
            f"[bold]Scan Complete[/bold]\n\n"
            f"  Pairs scanned:     {total_pairs}\n"
            f"  Trend:  [green]Bullish: {bullish}[/green]  "
            f"[red]Bearish: {bearish}[/red]  "
            f"[yellow]Sideways: {sideways}[/yellow]\n\n"
            f"  Zones detected:    {len(all_zones)}\n"
            f"  Zones validated:   {len(valid_zones)}\n"
            f"    [green]Demand: {demand}[/green]  "
            f"[red]Supply: {supply}[/red]\n",
            title="Summary",
            border_style="bright_blue",
        )
    )


# ── Main Pipeline ────────────────────────────────────────────


def run_scan(
    max_pairs: int = 50,
    config_path: str = None,
    symbols: List[str] = None,
) -> List[Zone]:
    """
    Run the full zone detection pipeline.
    
    Args:
        max_pairs: Maximum number of pairs to scan.
        config_path: Path to config.yaml (optional).
        symbols: Override pair list (skip discovery).
    
    Returns:
        List of validated zones.
    """
    # Load config
    settings = load_settings(config_path)
    setup_logging(settings.bot.log_level)
    display_header()

    logger = logging.getLogger(__name__)

    # Initialize components
    client = BinanceClient(settings.exchange)
    trend_filter = TrendFilter(ema_period=settings.indicators.ema_period)
    zone_detector = ZoneDetector(settings.zone_detection)
    zone_validator = ZoneValidator(settings.zone_detection, settings.filters)
    zone_store = ZoneStore()

    # Get pairs
    if symbols:
        pairs = symbols
    else:
        console.print("\n[bold]Discovering top futures pairs...[/bold]")
        pairs = client.get_tradeable_pairs()
        if max_pairs:
            pairs = pairs[:max_pairs]

    display_pairs(pairs)

    # Scan each pair
    trends: Dict[str, TrendState] = {}
    all_zones: List[Zone] = []
    valid_zones: List[Zone] = []

    console.print("\n[bold]Evaluating trends and scanning zones...[/bold]\n")

    for idx, symbol in enumerate(pairs, 1):
        console.print(
            f"[dim]({idx}/{len(pairs)})[/dim] Scanning [bold]{symbol}[/bold]..."
        )

        try:
            # Fetch multi-timeframe data
            data = client.fetch_multi_timeframe(
                symbol,
                tf_primary=settings.timeframes.primary,
                tf_trend_mid=settings.timeframes.trend_mid,
                tf_trend_high=settings.timeframes.trend_high,
            )

            df_15m = data[settings.timeframes.primary]
            df_1h = data[settings.timeframes.trend_mid]
            df_4h = data[settings.timeframes.trend_high]

            if df_15m.empty or df_1h.empty or df_4h.empty:
                console.print(f"  [yellow]! Insufficient data, skipping[/yellow]")
                continue

            # Layer 1: Trend Filter
            trend = trend_filter.evaluate(df_4h, df_1h)
            trends[symbol] = trend
            display_trend(symbol, trend)

            if trend.direction == TrendDirection.SIDEWAYS:
                console.print(f"  [yellow]~ Sideways trend, skipping[/yellow]")
                continue

            # Compute indicators on 15M data
            df_15m = compute_indicators(
                df_15m,
                atr_period=settings.indicators.atr_period,
                ema_period=settings.indicators.ema_period,
                volume_ma_period=settings.indicators.volume_ma_period,
            )

            # Load existing active zones for this symbol
            existing = zone_store.get_active_zones(symbol)
            
            now = datetime.utcnow()
            current_idx = len(df_15m) - 2
            current_price = df_15m["close"].iloc[current_idx]
            
            if existing:
                zone_detector.update_zone_states(existing, current_price, now)
                zone_store.save_zones(existing)
                existing = [z for z in existing if z.is_active]

            # Layer 2: Zone Detection
            detected = zone_detector.scan(
                df_15m,
                symbol=symbol,
                existing_zones=existing,
            )

            if detected:
                all_zones.extend(detected)

                # Layer 3: Zone Validation
                validation_results = zone_validator.validate_all(
                    detected,
                    df_15m,
                    active_zones=existing,
                    current_time=now,
                    current_idx=current_idx,
                )

                pair_valid = [r.zone for r in validation_results if r.is_valid]

                # Filter by trend alignment
                aligned = [
                    z for z in pair_valid
                    if trend_filter.is_aligned(trend, z.zone_type.value)
                ]

                if aligned:
                    valid_zones.extend(aligned)
                    zone_store.save_zones(aligned)
                    console.print(
                        f"  [green]+ {len(aligned)} valid zone(s) found[/green]"
                    )
                else:
                    console.print(f"  [dim]  No trend-aligned zones[/dim]")
            else:
                console.print(f"  [dim]  No patterns detected[/dim]")

            # Rate limit between pairs
            time_mod.sleep(0.5)

        except Exception as e:
            logger.error("Error scanning %s: %s", symbol, e, exc_info=True)
            console.print(f"  [red]X Error: {e}[/red]")
            continue

    # Display results
    console.print("\n")
    display_zones(valid_zones, title="Validated & Trend-Aligned Zones")
    display_summary(len(pairs), trends, all_zones, valid_zones)

    # Show database stats
    stats = zone_store.get_zone_stats()
    console.print(f"\n[dim]Database: {stats['total']} total zones, {stats['active']} active[/dim]")

    return valid_zones


# ── CLI ──────────────────────────────────────────────────────


def main() -> None:
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        description="SnD Scalping Bot — Zone Detector (Phase 1)",
    )
    parser.add_argument(
        "--config",
        type=str,
        default=None,
        help="Path to config.yaml",
    )
    parser.add_argument(
        "--pairs",
        type=str,
        nargs="+",
        default=None,
        help="Override pair list (e.g., --pairs BTC/USDT ETH/USDT)",
    )
    parser.add_argument(
        "--max-pairs",
        type=int,
        default=50,
        help="Maximum number of pairs to scan (default: 50)",
    )

    args = parser.parse_args()

    try:
        zones = run_scan(
            max_pairs=args.max_pairs,
            config_path=args.config,
            symbols=args.pairs,
        )
        sys.exit(0 if zones else 1)
    except KeyboardInterrupt:
        console.print("\n[yellow]Interrupted by user[/yellow]")
        sys.exit(130)
    except Exception as e:
        console.print(f"\n[bold red]Fatal error: {e}[/bold red]")
        logging.getLogger(__name__).error("Fatal error", exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
