from __future__ import annotations

import os as _os
_os.environ.setdefault("PYTHONIOENCODING", "utf-8")

"""
SnD Scalping Bot — Full Bot (Phases 1-5)

The master loop that integrates every phase:
  Phase 1+2:  Zone detection pipeline
  Phase 3:    Entry signal scanner (real-time)
  Phase 4:    Risk manager (circuit breaker, loss limits)
  Phase 5:    Order execution (paper or live via Binance)

Loop cycle (every 15M candle close):
  1. Check risk state — skip cycle if paused / CB active
  2. Scan all pairs for entry signals
  3. For each signal: ask RiskManager if we can trade
  4. If yes: place entry + SL + TP orders via OrderManager
  5. Check all open trades for TP1/TP2/SL fills
  6. On TP1 hit: move SL to breakeven
  7. On TP2 hit: record win + release slot
  8. Display live status dashboard

Usage:
    python run_bot.py --balance 1000 --mode paper
    python run_bot.py --balance 1000 --mode live --api-key KEY --api-secret SECRET
    python run_bot.py --pairs BTC/USDT ETH/USDT --balance 500 --mode paper --once
"""

import argparse
import logging
import os
import sys
import time as time_mod
from datetime import datetime, timezone

from rich.console import Console
from rich.logging import RichHandler
from rich.panel import Panel
from rich.table import Table
from rich import box

from config import load_settings
from data.binance_client import BinanceClient
from engine.notifier import TelegramNotifier
from engine.order_manager import BotMode, OrderManager
from engine.risk_manager import RiskManager
from engine.scanner import LiveScanner
from engine.signal_store import SignalStore
from engine.trade_tracker import TradeRecord, TradeStatus, TradeTracker
from core.position_sizer import TradeSpec
from core.types import ZoneType

console = Console()


def setup_logging(level: str = "WARNING") -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.WARNING),
        format="%(message)s",
        datefmt="[%X]",
        handlers=[RichHandler(console=console, rich_tracebacks=True)],
    )


# ── Status Dashboard ──────────────────────────────────────────────────────────


_DAILY_SUMMARY_SENT: set = set()   # tracks which UTC dates got a summary


def maybe_send_daily_summary(
    notifier: TelegramNotifier,
    risk_manager: RiskManager,
    tracker: TradeTracker,
) -> None:
    """Send daily summary once per UTC day around midnight."""
    today = datetime.now(timezone.utc).date().isoformat()
    now_h = datetime.now(timezone.utc).hour
    if now_h != 0 or today in _DAILY_SUMMARY_SENT:
        return
    _DAILY_SUMMARY_SENT.add(today)
    state = risk_manager.get_state()
    stats = tracker.get_stats()
    notifier.daily_summary(
        wins=stats["wins"],
        losses=stats["losses"],
        breakevens=0,
        pnl_usdt=state.daily_pnl_usdt,
        pnl_pct=state.daily_pnl_pct,
        balance=risk_manager.account_balance,
    )
    risk_manager.reset_daily()


def display_status(
    risk_manager: RiskManager,
    tracker: TradeTracker,
    scan_count: int,
) -> None:
    state = risk_manager.get_state()
    stats = tracker.get_stats()

    # Status indicator
    if state.circuit_breaker_active:
        status_str = "[bold red]⛔  CIRCUIT BREAKER — Trading halted[/bold red]"
    elif state.is_paused:
        remaining = state.paused_until - datetime.now(timezone.utc)
        mins = int(remaining.total_seconds() / 60)
        status_str = f"[bold yellow]⏸  PAUSED — {mins}m remaining (consecutive losses)[/bold yellow]"
    else:
        status_str = "[bold green]✅  ACTIVE — Scanning for signals[/bold green]"

    pnl_color = "green" if state.daily_pnl_usdt >= 0 else "red"

    panel_text = (
        f"{status_str}\n\n"
        f"[bold]Scan #:[/bold]         {scan_count}\n"
        f"[bold]Open trades:[/bold]    {state.open_trades} / {risk_manager.cfg.max_concurrent_trades}\n"
        f"[bold]Daily P&L:[/bold]      [{pnl_color}]{state.daily_pnl_usdt:+.2f} USDT "
        f"({state.daily_pnl_pct:+.1%})[/{pnl_color}]\n"
        f"[bold]Consec. losses:[/bold] {state.consecutive_losses} / {risk_manager.cfg.max_consecutive_losses}\n"
        f"[bold]All-time trades:[/bold]{stats['total']} "
        f"([green]{stats['wins']}W[/green]/[red]{stats['losses']}L[/red]) "
        f"Total P&L: [{pnl_color}]{stats['total_pnl_usdt']:+.2f} USDT[/{pnl_color}]"
    )
    console.print(Panel(panel_text, title="[bold]SnD Bot Status[/bold]", border_style="bright_blue"))

    # Open trades table
    open_trades = tracker.get_open_trades()
    if open_trades:
        t = Table(title="Open Trades", box=box.SIMPLE_HEAVY)
        t.add_column("ID"); t.add_column("Symbol"); t.add_column("Dir")
        t.add_column("Entry"); t.add_column("SL"); t.add_column("TP1"); t.add_column("TP2")
        t.add_column("Size"); t.add_column("Since")
        for tr in open_trades:
            d = "LONG" if tr.direction == ZoneType.DEMAND else "SHORT"
            c = "green" if d == "LONG" else "red"
            t.add_row(
                str(tr.id), tr.symbol, f"[{c}]{d}[/{c}]",
                f"{tr.entry_price:.4f}", f"{tr.stop_loss:.4f}",
                f"{tr.tp1:.4f}", f"{tr.tp2:.4f}",
                f"{tr.position_size:.4f}",
                tr.entry_time.strftime("%H:%M"),
            )
        console.print(t)


# ── Trade Execution ───────────────────────────────────────────────────────────


def execute_signal(
    spec: TradeSpec,
    order_manager: OrderManager,
    risk_manager: RiskManager,
    tracker: TradeTracker,
    notifier: TelegramNotifier,
) -> bool:
    """
    Execute a trade signal: check risk → place orders → record trade.

    Returns True if trade was opened.
    """
    allowed, reason = risk_manager.can_open_trade(spec.symbol)
    if not allowed:
        console.print(f"  [yellow]⚠ Blocked ({spec.symbol}): {reason}[/yellow]")
        return False

    try:
        # Place entry limit order
        entry_result = order_manager.place_entry(spec)

        # Place SL
        sl_result = order_manager.place_sl(spec)

        # Place TP1 + TP2
        tp1_result = order_manager.place_tp1(spec)
        tp2_result = order_manager.place_tp2(spec)

        # Record in tracker
        record = TradeRecord(
            id=None,
            symbol=spec.symbol,
            direction=spec.direction,
            entry_price=spec.entry_price,
            stop_loss=spec.stop_loss,
            tp1=spec.tp1,
            tp2=spec.tp2,
            position_size=spec.position_size,
            risk_amount=spec.risk_amount,
            status=TradeStatus.OPEN,
            entry_time=datetime.utcnow(),
            exit_time=None,
            exit_price=None,
            pnl_pct=0.0,
            pnl_usdt=0.0,
            entry_order_id=entry_result.order_id,
            sl_order_id=sl_result.order_id,
            tp1_order_id=tp1_result.order_id,
            tp2_order_id=tp2_result.order_id,
        )
        trade_id = tracker.open_trade(record)
        risk_manager.record_open(spec.symbol)
        notifier.trade_opened(record)

        dir_str = "LONG" if spec.direction == ZoneType.DEMAND else "SHORT"
        c = "green" if dir_str == "LONG" else "red"
        console.print(
            f"  [bold][{c}]✔ Trade opened:[/{c}][/bold] "
            f"{spec.symbol} {dir_str} | "
            f"Entry={spec.entry_price:.4f} SL={spec.stop_loss:.4f} "
            f"TP2={spec.tp2:.4f} | Size={spec.position_size:.4f} | "
            f"Risk=${spec.risk_amount:.2f} | ID={trade_id}"
        )
        return True

    except Exception as e:
        console.print(f"  [red]✗ Order failed ({spec.symbol}): {e}[/red]")
        logging.getLogger(__name__).error("execute_signal error", exc_info=True)
        return False


# ── Open Trade Monitor ────────────────────────────────────────────────────────


def monitor_open_trades(
    tracker: TradeTracker,
    order_manager: OrderManager,
    risk_manager: RiskManager,
    notifier: TelegramNotifier,
) -> None:
    """
    Check all open trades for TP1/TP2/SL fills and update state.
    Called every scan cycle.
    """
    open_trades = tracker.get_open_trades()
    if not open_trades:
        return

    for trade in open_trades:
        # In PAPER mode, simulate check (skip — fills are instant on paper)
        if order_manager.mode == BotMode.PAPER:
            continue

        # Check TP1
        if trade.tp1_order_id:
            filled, fill_price = order_manager.check_order_filled(trade.symbol, trade.tp1_order_id)
            if filled:
                console.print(f"  [yellow]★ TP1 hit: {trade.symbol} @ {fill_price:.4f}[/yellow]")
                notifier.tp1_hit(trade.symbol, fill_price)
                # Move SL to breakeven
                if trade.sl_order_id:
                    new_sl = order_manager.move_sl_to_breakeven(
                        trade.symbol, trade.sl_order_id,
                        trade.entry_price, trade.position_size * 0.6,  # remaining size
                        trade.direction,
                    )
                    tracker.update_orders(trade.id, sl_order_id=new_sl.order_id)
                tracker.update_orders(trade.id, tp1_order_id=None)

        # Check TP2
        if trade.tp2_order_id:
            filled, fill_price = order_manager.check_order_filled(trade.symbol, trade.tp2_order_id)
            if filled and trade.id:
                pnl_usdt = (fill_price - trade.entry_price) * trade.position_size
                if trade.direction == ZoneType.SUPPLY:
                    pnl_usdt = -pnl_usdt
                pnl_pct = pnl_usdt / (trade.entry_price * trade.position_size)
                tracker.close_trade(trade.id, fill_price, pnl_pct, pnl_usdt, TradeStatus.CLOSED_TP)
                risk_manager.record_close(trade)
                notifier.tp2_hit(trade.symbol, fill_price, pnl_usdt)
                console.print(f"  [green]✔ TP2 hit: {trade.symbol} @ {fill_price:.4f} | P&L ${pnl_usdt:+.2f}[/green]")

        # Check SL
        if trade.sl_order_id:
            filled, fill_price = order_manager.check_order_filled(trade.symbol, trade.sl_order_id)
            if filled and trade.id:
                pnl_usdt = (fill_price - trade.entry_price) * trade.position_size
                if trade.direction == ZoneType.SUPPLY:
                    pnl_usdt = -pnl_usdt
                pnl_pct = pnl_usdt / (trade.entry_price * trade.position_size)
                status = TradeStatus.CLOSED_BE if abs(fill_price - trade.entry_price) < 1e-8 else TradeStatus.CLOSED_SL
                tracker.close_trade(trade.id, fill_price, pnl_pct, pnl_usdt, status)
                risk_manager.record_close(trade)
                notifier.sl_hit(trade.symbol, fill_price, pnl_usdt, breakeven=(status == TradeStatus.CLOSED_BE))
                icon = "~" if status == TradeStatus.CLOSED_BE else "✗"
                c = "yellow" if status == TradeStatus.CLOSED_BE else "red"
                console.print(f"  [{c}]{icon} SL hit: {trade.symbol} @ {fill_price:.4f} | P&L ${pnl_usdt:+.2f}[/{c}]")


# ── Main Bot Loop ─────────────────────────────────────────────────────────────


def run_bot(
    pairs: list[str],
    settings,
    mode: BotMode,
    balance: float,
    api_key: str = "",
    api_secret: str = "",
    once: bool = False,
) -> None:

    console.print(Panel.fit(
        f"[bold cyan]SnD Scalping Bot[/bold cyan] — Full Bot\n"
        f"[dim]Mode: {mode.value.upper()} | Balance: ${balance:,.0f} | Pairs: {len(pairs)}[/dim]",
        border_style="cyan",
    ))

    tracker       = TradeTracker()
    risk_manager  = RiskManager(settings.risk, tracker, account_balance=balance)
    order_manager = OrderManager(settings.exchange, settings.trade_management, mode, api_key, api_secret)
    scanner       = LiveScanner(settings, account_balance=balance)
    notifier      = TelegramNotifier(settings.telegram)
    scan_count    = 0

    if notifier.enabled:
        notifier.info(f"SnD Bot started — {mode.value.upper()} | ${balance:,.0f} | {len(pairs)} pairs")
    else:
        console.print("[dim]Telegram: disabled (set TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID to enable)[/dim]")

    while True:
        scan_count += 1
        now = datetime.now(timezone.utc)
        console.print(f"\n[dim]━━━ Cycle #{scan_count} @ {now.strftime('%Y-%m-%d %H:%M:%S')} UTC ━━━[/dim]")

        # ── Risk check ───────────────────────────────────────────
        state = risk_manager.get_state()
        if state.circuit_breaker_active:
            console.print("[bold red]⛔ Circuit breaker active — no new trades today.[/bold red]")
        elif state.is_paused:
            console.print(f"[yellow]⏸ Trading paused — consecutive loss limit.[/yellow]")

        # ── Daily summary + reset ─────────────────────────────────
        maybe_send_daily_summary(notifier, risk_manager, tracker)

        # ── Monitor open positions ────────────────────────────────
        monitor_open_trades(tracker, order_manager, risk_manager, notifier)

        # ── Scan for new signals ──────────────────────────────────
        if not state.is_paused:
            new_signals = scanner.scan_once(pairs)
            for spec in new_signals:
                notifier.signal_found(spec)
                execute_signal(spec, order_manager, risk_manager, tracker, notifier)
        else:
            console.print("[dim]  Scanning skipped (paused).[/dim]")

        # ── Status dashboard ──────────────────────────────────────
        display_status(risk_manager, tracker, scan_count)

        if once:
            break

        sleep_secs = scanner._seconds_until_next_15m()
        console.print(
            f"[dim]Next cycle in {sleep_secs // 60}m {sleep_secs % 60}s...[/dim]"
        )
        time_mod.sleep(sleep_secs)


# ── CLI ───────────────────────────────────────────────────────────────────────


def main() -> None:
    parser = argparse.ArgumentParser(
        description="SnD Scalping Bot — Full Bot (Phases 1-5)",
    )
    parser.add_argument("--config",     type=str, default=None)
    parser.add_argument("--pairs",      type=str, nargs="+", default=None)
    parser.add_argument("--max-pairs",  type=int, default=50)
    parser.add_argument("--balance",    type=float, default=1_000.0,
                        help="Account balance in USDT (default: 1000)")
    parser.add_argument("--mode",       type=str, default="paper",
                        choices=["paper", "live"],
                        help="Trading mode: paper (default) or live")
    parser.add_argument("--api-key",    type=str, default="",
                        help="Binance API key (required for live mode)")
    parser.add_argument("--api-secret", type=str, default="",
                        help="Binance API secret (required for live mode)")
    parser.add_argument("--once",       action="store_true",
                        help="Run a single cycle and exit")
    parser.add_argument("--log-level",  type=str, default="WARNING")

    args = parser.parse_args()

    # API keys: prefer env vars over CLI args
    api_key    = args.api_key    or os.getenv("BINANCE_API_KEY", "")
    api_secret = args.api_secret or os.getenv("BINANCE_API_SECRET", "")

    if args.mode == "live" and (not api_key or not api_secret):
        console.print("[bold red]Live mode requires --api-key and --api-secret "
                      "(or BINANCE_API_KEY / BINANCE_API_SECRET env vars).[/bold red]")
        sys.exit(1)

    setup_logging(args.log_level)
    settings = load_settings(args.config)
    mode = BotMode(args.mode)

    # Pair discovery
    if args.pairs:
        pairs = args.pairs
    else:
        console.print("[bold]Discovering top futures pairs...[/bold]")
        client = BinanceClient(settings.exchange)
        pairs = client.get_tradeable_pairs()[: args.max_pairs]
        console.print(f"  [dim]{len(pairs)} pairs discovered[/dim]")

    try:
        run_bot(pairs, settings, mode, args.balance, api_key, api_secret, args.once)
    except KeyboardInterrupt:
        console.print("\n[yellow]Bot stopped by user.[/yellow]")
        sys.exit(0)
    except Exception as e:
        console.print(f"\n[bold red]Fatal: {e}[/bold red]")
        logging.getLogger(__name__).error("Fatal", exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
