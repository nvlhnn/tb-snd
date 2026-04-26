"""
Backtest Report — rich terminal output for backtest results.
"""

from __future__ import annotations

from typing import Dict, List

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich import box

from backtest.metrics import BacktestMetrics
from backtest.trade_simulator import SimulatedTrade, TradeOutcome
from core.types import ZoneType

console = Console()


def display_backtest_header(symbol: str, timeframe: str = "15m") -> None:
    console.print(
        Panel.fit(
            f"[bold cyan]SnD Backtester[/bold cyan] — Phase 2\n"
            f"[dim]Symbol: {symbol} | Timeframe: {timeframe}[/dim]",
            border_style="cyan",
        )
    )


def display_trades_table(trades: List[SimulatedTrade], max_rows: int = 30) -> None:
    """Print a table of individual trades."""
    if not trades:
        console.print("[dim]No trades to display.[/dim]")
        return

    table = Table(
        title=f"Trades ({len(trades)} total, showing last {min(len(trades), max_rows)})",
        box=box.SIMPLE_HEAVY,
        show_lines=True,
    )
    table.add_column("#",           style="dim",        width=4)
    table.add_column("Symbol",      style="bold white", width=14)
    table.add_column("Dir",         width=6)
    table.add_column("Signal",      width=18)
    table.add_column("Entry",       width=12)
    table.add_column("Exit",        width=12)
    table.add_column("P&L (R)",     width=10)
    table.add_column("Outcome",     width=12)
    table.add_column("Duration",    width=10)
    table.add_column("Entry Time",  width=17)

    for idx, t in enumerate(trades[-max_rows:], 1):
        outcome_color = {
            TradeOutcome.WIN_TP2:   "green",
            TradeOutcome.WIN_TP1:   "bright_green",
            TradeOutcome.BREAKEVEN: "yellow",
            TradeOutcome.LOSS:      "red",
            TradeOutcome.OPEN:      "dim",
        }.get(t.outcome, "white")

        dir_color = "green" if t.direction == ZoneType.DEMAND else "red"
        dir_label = "LONG" if t.direction == ZoneType.DEMAND else "SHORT"

        pnl_color = "green" if t.pnl_r > 0 else ("yellow" if t.pnl_r == 0 else "red")

        table.add_row(
            str(idx),
            t.symbol,
            f"[{dir_color}]{dir_label}[/{dir_color}]",
            t.signal_type,
            f"{t.entry_price:.4f}",
            f"{t.exit_price:.4f}",
            f"[{pnl_color}]{t.pnl_r:+.2f}R[/{pnl_color}]",
            f"[{outcome_color}]{t.outcome.value}[/{outcome_color}]",
            f"{t.duration_candles}c",
            t.entry_time.strftime("%Y-%m-%d %H:%M") if t.entry_time else "—",
        )

    console.print(table)


def display_metrics(metrics: BacktestMetrics, symbol: str = "") -> None:
    """Print a rich summary panel of backtest metrics."""

    # ── Win/Loss breakdown ────────────────────────────────────────
    breakdown = Table.grid(padding=(0, 2))
    breakdown.add_column()
    breakdown.add_column()
    breakdown.add_row("[bold]Wins[/bold]",       f"[green]{metrics.wins}[/green]")
    breakdown.add_row("[bold]Losses[/bold]",     f"[red]{metrics.losses}[/red]")
    breakdown.add_row("[bold]Breakevens[/bold]", f"[yellow]{metrics.breakevens}[/yellow]")

    # ── Metrics grid ─────────────────────────────────────────────
    def _fmt_r(val: float) -> str:
        color = "green" if val > 0 else ("yellow" if val == 0 else "red")
        return f"[{color}]{val:+.2f}R[/{color}]"

    wr_color = "green" if metrics.win_rate >= 0.45 else "red"
    dd_color = "red" if metrics.max_drawdown_pct >= 0.15 else "yellow"
    sh_color = "green" if metrics.sharpe_ratio >= 1.5 else "yellow"

    panel_text = (
        f"[bold]Symbol:[/bold]       {symbol or '—'}\n"
        f"[bold]Total Trades:[/bold] {metrics.total_trades}\n\n"
        f"[bold]Win Rate:[/bold]     [{wr_color}]{metrics.win_rate:.1%}[/{wr_color}]\n"
        f"[bold]Expectancy:[/bold]   {_fmt_r(metrics.expectancy_r)}\n"
        f"[bold]Total R:[/bold]      {_fmt_r(metrics.total_r)}\n\n"
        f"[bold]Avg Win:[/bold]      {_fmt_r(metrics.avg_win_r)}\n"
        f"[bold]Avg Loss:[/bold]     {_fmt_r(metrics.avg_loss_r)}\n"
        f"[bold]Profit Factor:[/bold]{metrics.profit_factor:.2f}\n\n"
        f"[bold]Max Drawdown:[/bold] [{dd_color}]{metrics.max_drawdown_pct:.1%}[/{dd_color}]\n"
        f"[bold]Sharpe Ratio:[/bold] [{sh_color}]{metrics.sharpe_ratio:.2f}[/{sh_color}]\n"
        f"[bold]Avg Duration:[/bold] {metrics.avg_duration_candles:.0f} candles\n\n"
        f"[bold]Best Trade:[/bold]   {_fmt_r(metrics.best_trade_r)}\n"
        f"[bold]Worst Trade:[/bold]  {_fmt_r(metrics.worst_trade_r)}\n\n"
        f"[bold]Initial Balance:[/bold] ${metrics.initial_balance:,.0f}\n"
        f"[bold]Final Balance:[/bold]   ${metrics.final_balance:,.0f} "
        f"([{'green' if metrics.total_return_pct >= 0 else 'red'}]"
        f"{metrics.total_return_pct:+.1%}"
        f"[/{'green' if metrics.total_return_pct >= 0 else 'red'}])\n"
    )

    console.print(Panel(panel_text, title="[bold]Backtest Results[/bold]", border_style="bright_blue"))


def display_signal_breakdown(trades: List[SimulatedTrade]) -> None:
    """Show win rate broken down by entry signal type."""
    if not trades:
        return

    from collections import defaultdict
    stats: Dict[str, dict] = defaultdict(lambda: {"total": 0, "wins": 0, "total_r": 0.0})

    for t in trades:
        s = stats[t.signal_type]
        s["total"] += 1
        if t.pnl_r > 0.05:
            s["wins"] += 1
        s["total_r"] += t.pnl_r

    table = Table(title="Performance by Signal Type", box=box.SIMPLE_HEAVY)
    table.add_column("Signal",      style="bold white")
    table.add_column("Trades",      justify="right")
    table.add_column("Win Rate",    justify="right")
    table.add_column("Total R",     justify="right")
    table.add_column("Avg R",       justify="right")

    for sig, s in sorted(stats.items()):
        wr = s["wins"] / s["total"] if s["total"] else 0
        avg_r = s["total_r"] / s["total"] if s["total"] else 0
        wr_color = "green" if wr >= 0.5 else "red"
        r_color  = "green" if s["total_r"] > 0 else "red"
        table.add_row(
            sig,
            str(s["total"]),
            f"[{wr_color}]{wr:.1%}[/{wr_color}]",
            f"[{r_color}]{s['total_r']:+.2f}R[/{r_color}]",
            f"{avg_r:+.2f}R",
        )

    console.print(table)
