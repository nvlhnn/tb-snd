"""
Risk Manager — Phase 4

Enforces all hard risk rules before any trade is opened:
  1. Max concurrent trades (default: 3)
  2. Daily loss circuit breaker (default: 5% of account)
  3. Consecutive loss pause (default: pause 2h after 3 losses)
  4. No duplicate trades on same symbol

Also tracks daily P&L and consecutive loss streak.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, date, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from config.settings import RiskConfig
from engine.trade_tracker import TradeRecord, TradeStatus, TradeTracker

logger = logging.getLogger(__name__)


@dataclass
class RiskState:
    """Snapshot of current risk state."""
    open_trades: int
    daily_pnl_pct: float
    daily_pnl_usdt: float
    consecutive_losses: int
    paused_until: Optional[datetime]
    circuit_breaker_active: bool
    account_balance: float

    @property
    def is_paused(self) -> bool:
        if self.circuit_breaker_active:
            return True
        if self.paused_until and datetime.now(timezone.utc) < self.paused_until:
            return True
        return False


class RiskManager:
    """
    Gate-keeper for all new trade entries.

    Usage:
        rm = RiskManager(risk_config, tracker, account_balance=1000)
        allowed, reason = rm.can_open_trade(symbol)
        if allowed:
            rm.record_open(symbol)
    """

    def __init__(
        self,
        risk_config: RiskConfig,
        tracker: TradeTracker,
        account_balance: float = 1_000.0,
    ):
        self.cfg             = risk_config
        self.tracker         = tracker
        self.account_balance = account_balance

        # In-memory state (rebuilt from DB on init)
        self._consecutive_losses: int = 0
        self._paused_until: Optional[datetime] = None
        self._circuit_breaker: bool = False

        self._rebuild_state()

    # ── Public API ────────────────────────────────────────────────

    def can_open_trade(self, symbol: str) -> Tuple[bool, str]:
        """
        Check all risk rules before opening a trade.

        Returns:
            (True, "") if allowed.
            (False, reason) if blocked.
        """
        state = self.get_state()

        # Circuit breaker
        if state.circuit_breaker_active:
            return False, "circuit_breaker: daily loss limit hit"

        # Consecutive loss pause
        if state.paused_until and datetime.now(timezone.utc) < state.paused_until:
            remaining = state.paused_until - datetime.now(timezone.utc)
            mins = int(remaining.total_seconds() / 60)
            return False, f"consecutive_loss_pause: {mins}m remaining"

        # Max concurrent trades
        if state.open_trades >= self.cfg.max_concurrent_trades:
            return False, f"max_concurrent_trades ({self.cfg.max_concurrent_trades}) reached"

        # No duplicate symbol
        open_symbols = {t.symbol for t in self.tracker.get_open_trades()}
        if symbol in open_symbols:
            return False, f"already have open trade on {symbol}"

        return True, ""

    def record_open(self, symbol: str) -> None:
        """Call after a trade is successfully opened."""
        logger.info("RiskManager: trade opened on %s", symbol)

    def record_close(self, trade: TradeRecord) -> None:
        """
        Call after a trade is closed. Updates P&L tracking and
        consecutive loss / circuit breaker state.
        """
        # Update circuit breaker
        today_trades = self.tracker.get_today_closed()
        daily_pnl_pct = sum(t.pnl_pct for t in today_trades)

        if daily_pnl_pct <= -self.cfg.daily_loss_limit_pct:
            self._circuit_breaker = True
            logger.warning(
                "CIRCUIT BREAKER ACTIVATED — daily loss %.1f%% >= limit %.1f%%",
                daily_pnl_pct * 100, self.cfg.daily_loss_limit_pct * 100,
            )

        # Consecutive loss tracking
        if trade.pnl_usdt < 0:
            self._consecutive_losses += 1
            logger.info(
                "Consecutive losses: %d / %d",
                self._consecutive_losses, self.cfg.max_consecutive_losses,
            )
            if self._consecutive_losses >= self.cfg.max_consecutive_losses:
                pause_h = self.cfg.consecutive_loss_pause_hours
                self._paused_until = datetime.now(timezone.utc) + timedelta(hours=pause_h)
                logger.warning(
                    "CONSECUTIVE LOSS PAUSE — paused for %dh until %s",
                    pause_h, self._paused_until.strftime("%H:%M UTC"),
                )
        else:
            self._consecutive_losses = 0  # reset on any win

    def reset_daily(self) -> None:
        """Call at 00:00 UTC to reset daily state."""
        self._circuit_breaker = False
        # Do not reset consecutive losses, they span across days.
        self._paused_until = None
        logger.info("RiskManager: daily state reset")

    def get_state(self) -> RiskState:
        """Return current risk snapshot."""
        open_trades = self.tracker.get_open_trades()
        today_closed = self.tracker.get_today_closed()
        daily_pnl_pct  = sum(t.pnl_pct  for t in today_closed)
        daily_pnl_usdt = sum(t.pnl_usdt for t in today_closed)

        return RiskState(
            open_trades=len(open_trades),
            daily_pnl_pct=daily_pnl_pct,
            daily_pnl_usdt=daily_pnl_usdt,
            consecutive_losses=self._consecutive_losses,
            paused_until=self._paused_until,
            circuit_breaker_active=self._circuit_breaker,
            account_balance=self.account_balance,
        )

    # ── Internal ──────────────────────────────────────────────────

    def _rebuild_state(self) -> None:
        """Rebuild in-memory state from DB on startup."""
        today_closed = self.tracker.get_today_closed()
        daily_pnl_pct = sum(t.pnl_pct for t in today_closed)

        if daily_pnl_pct <= -self.cfg.daily_loss_limit_pct:
            self._circuit_breaker = True
            logger.warning("Circuit breaker re-activated from DB state")

        # Count trailing consecutive losses from most recent trades
        recent_closed = self.tracker.get_recent_closed(limit=10)
        streak = 0
        for t in recent_closed:
            if t.pnl_usdt < 0:
                streak += 1
            else:
                break
        self._consecutive_losses = streak

        if streak >= self.cfg.max_consecutive_losses:
            # Find when the last loss occurred and re-apply pause
            last_loss = next((t for t in recent_closed if t.pnl_usdt < 0), None)
            if last_loss and last_loss.exit_time:
                pause_end = last_loss.exit_time + timedelta(
                    hours=self.cfg.consecutive_loss_pause_hours
                )
                if pause_end > datetime.utcnow():
                    self._paused_until = pause_end.replace(tzinfo=timezone.utc)

        logger.info(
            "RiskManager initialised: daily_pnl=%.1f%% streak=%d cb=%s",
            daily_pnl_pct * 100, streak, self._circuit_breaker,
        )
