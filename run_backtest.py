from __future__ import annotations

import os as _os
_os.environ.setdefault("PYTHONIOENCODING", "utf-8")

"""
SnD Scalping Bot — Phase 2: Backtester CLI

Fetches historical data from Binance and runs a walk-forward backtest
of the full strategy pipeline (Layers 1-4).

Usage:
    python run_backtest.py --symbol BTC/USDT --days 90
    python run_backtest.py --symbol ETH/USDT --days 30 --risk 0.01
"""

import argparse
import logging
import sys

from rich.console import Console
from rich.logging import RichHandler

from config import load_settings
from data.binance_client import BinanceClient
from backtest.engine import BacktestEngine
from backtest.metrics import calculate_metrics
from backtest.report import (
    display_backtest_header,
    display_trades_table,
    display_metrics,
    display_signal_breakdown,
)

console = Console()


def setup_logging(level: str = "WARNING") -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.WARNING),
        format="%(message)s",
        datefmt="[%X]",
        handlers=[RichHandler(console=console, rich_tracebacks=True)],
    )


def run_backtest(
    symbol: str,
    days: int = 90,
    config_path: str | None = None,
    risk_pct: float | None = None,
    initial_balance: float = 10_000.0,
    log_level: str = "WARNING",
) -> None:
    setup_logging(log_level)
    settings = load_settings(config_path)

    if risk_pct is not None:
        # Override risk from CLI
        from dataclasses import replace
        settings = replace(
            settings,
            risk=replace(settings.risk, risk_per_trade_pct=risk_pct),
        )

    display_backtest_header(symbol)

    # ── Fetch historical data ─────────────────────────────────────
    console.print(f"\n[bold]Fetching {days}d of historical data for [cyan]{symbol}[/cyan]...[/bold]")

    client = BinanceClient(settings.exchange)

    # 15M: days × 96 candles/day, capped at Binance limit 1500
    limit_15m = min(days * 96, 1500)
    limit_htf  = min(days * 6, 500)   # 4H candles

    df_15m = client.fetch_ohlcv(symbol, timeframe=settings.timeframes.primary,  limit=limit_15m)
    df_1h  = client.fetch_ohlcv(symbol, timeframe=settings.timeframes.trend_mid, limit=limit_htf * 4)
    df_4h  = client.fetch_ohlcv(symbol, timeframe=settings.timeframes.trend_high, limit=limit_htf)

    if df_15m.empty:
        console.print(f"[red]No data returned for {symbol}. Exiting.[/red]")
        sys.exit(1)

    console.print(
        f"  [dim]15M candles: {len(df_15m)} | "
        f"1H: {len(df_1h)} | 4H: {len(df_4h)}[/dim]"
    )

    # ── Run backtest ──────────────────────────────────────────────
    console.print("\n[bold]Running walk-forward backtest...[/bold]")
    engine = BacktestEngine(settings)

    trades = engine.run(df_15m, df_1h, df_4h, symbol=symbol)

    if not trades:
        console.print("[yellow]No trades were triggered during the backtest period.[/yellow]")
        sys.exit(0)

    # ── Calculate metrics ─────────────────────────────────────────
    metrics = calculate_metrics(
        trades,
        risk_per_trade=settings.risk.risk_per_trade_pct,
        initial_balance=initial_balance,
    )

    # ── Display results ───────────────────────────────────────────
    console.print()
    display_trades_table(trades)
    console.print()
    display_signal_breakdown(trades)
    console.print()
    display_metrics(metrics, symbol=symbol)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="SnD Scalping Bot — Backtester (Phase 2)",
    )
    parser.add_argument(
        "--symbol", type=str, default="BTC/USDT",
        help="Trading pair to backtest (default: BTC/USDT)",
    )
    parser.add_argument(
        "--days", type=int, default=90,
        help="Number of days of history to backtest (default: 90)",
    )
    parser.add_argument(
        "--risk", type=float, default=None,
        help="Override risk per trade as decimal (e.g. 0.01 = 1%%)",
    )
    parser.add_argument(
        "--balance", type=float, default=10_000.0,
        help="Starting account balance for P&L simulation (default: 10000)",
    )
    parser.add_argument(
        "--config", type=str, default=None,
        help="Path to config.yaml",
    )
    parser.add_argument(
        "--log-level", type=str, default="WARNING",
        help="Logging level (default: WARNING)",
    )

    args = parser.parse_args()

    try:
        run_backtest(
            symbol=args.symbol,
            days=args.days,
            config_path=args.config,
            risk_pct=args.risk,
            initial_balance=args.balance,
            log_level=args.log_level,
        )
    except KeyboardInterrupt:
        console.print("\n[yellow]Interrupted by user.[/yellow]")
        sys.exit(130)
    except Exception as e:
        console.print(f"\n[bold red]Fatal error: {e}[/bold red]")
        logging.getLogger(__name__).error("Fatal error", exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
