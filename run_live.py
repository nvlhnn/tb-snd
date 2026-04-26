from __future__ import annotations

import os as _os
_os.environ.setdefault("PYTHONIOENCODING", "utf-8")

"""
SnD Scalping Bot — Phase 3: Live Entry Engine

Runs the real-time scanner that detects entry signals on live 15M candles.
Signals are saved to data/signals.db and displayed in the terminal.

Usage:
    python run_live.py                            # auto-discover top 50 pairs
    python run_live.py --pairs BTC/USDT ETH/USDT  # specific pairs
    python run_live.py --balance 500 --once        # single scan pass
"""

import argparse
import logging
import sys

from rich.console import Console
from rich.logging import RichHandler

from config import load_settings
from data.binance_client import BinanceClient
from engine.scanner import LiveScanner
from engine.signal_store import SignalStore

console = Console()


def setup_logging(level: str = "INFO") -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(message)s",
        datefmt="[%X]",
        handlers=[RichHandler(console=console, rich_tracebacks=True)],
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="SnD Scalping Bot — Live Entry Engine (Phase 3)",
    )
    parser.add_argument(
        "--config", type=str, default=None,
        help="Path to config.yaml",
    )
    parser.add_argument(
        "--pairs", type=str, nargs="+", default=None,
        help="Override pair list (e.g. --pairs BTC/USDT ETH/USDT)",
    )
    parser.add_argument(
        "--max-pairs", type=int, default=50,
        help="Max pairs to scan when auto-discovering (default: 50)",
    )
    parser.add_argument(
        "--balance", type=float, default=1_000.0,
        help="Account balance in USDT for position sizing (default: 1000)",
    )
    parser.add_argument(
        "--once", action="store_true",
        help="Run a single scan pass and exit (don't loop)",
    )
    parser.add_argument(
        "--show-signals", action="store_true",
        help="Show all pending signals from DB and exit",
    )
    parser.add_argument(
        "--log-level", type=str, default="WARNING",
        help="Logging verbosity (default: WARNING)",
    )

    args = parser.parse_args()

    # ── Show pending signals mode ─────────────────────────────────
    if args.show_signals:
        store = SignalStore()
        pending = store.get_pending()
        if not pending:
            console.print("[dim]No pending signals.[/dim]")
        else:
            from rich.table import Table
            table = Table(title=f"Pending Signals ({len(pending)})")
            table.add_column("ID");  table.add_column("Symbol")
            table.add_column("Dir"); table.add_column("Signal")
            table.add_column("Entry"); table.add_column("SL")
            table.add_column("TP1"); table.add_column("TP2")
            table.add_column("Size"); table.add_column("Risk $")
            table.add_column("Score"); table.add_column("Created")
            for s in pending:
                d = "LONG" if s.direction.value == "DEMAND" else "SHORT"
                c = "green" if d == "LONG" else "red"
                table.add_row(
                    str(s.id), s.symbol,
                    f"[{c}]{d}[/{c}]", s.signal_type,
                    f"{s.entry_price:.4f}", f"{s.stop_loss:.4f}",
                    f"{s.tp1:.4f}", f"{s.tp2:.4f}",
                    f"{s.position_size:.4f}", f"${s.risk_amount:.2f}",
                    str(s.quality_score),
                    s.created_at.strftime("%m-%d %H:%M"),
                )
            console.print(table)
        sys.exit(0)

    # ── Load settings ─────────────────────────────────────────────
    settings = load_settings(args.config)
    setup_logging(args.log_level)

    # ── Discover pairs ────────────────────────────────────────────
    if args.pairs:
        pairs = args.pairs
    else:
        console.print("[bold]Discovering top futures pairs...[/bold]")
        client = BinanceClient(settings.exchange)
        pairs = client.get_tradeable_pairs()
        pairs = pairs[: args.max_pairs]
        console.print(f"  [dim]Found {len(pairs)} pairs[/dim]")

    # ── Launch scanner ────────────────────────────────────────────
    scanner = LiveScanner(settings, account_balance=args.balance)

    try:
        if args.once:
            console.print("\n[bold]Running single scan pass...[/bold]\n")
            signals = scanner.scan_once(pairs)
            if signals:
                scanner._display_signals(signals)
            else:
                console.print("[dim]No entry signals found.[/dim]")

            stats = scanner.signal_store.get_stats()
            console.print(
                f"\n[dim]Signal DB: {stats['total']} total, "
                f"{stats['pending']} pending[/dim]"
            )
        else:
            scanner.run_forever(pairs)

    except KeyboardInterrupt:
        console.print("\n[yellow]Stopped by user.[/yellow]")
        sys.exit(0)
    except Exception as e:
        console.print(f"\n[bold red]Fatal: {e}[/bold red]")
        logging.getLogger(__name__).error("Fatal", exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
