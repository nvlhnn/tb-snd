"""
Performance Metrics — calculates key trading stats from a list of simulated trades.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List

import numpy as np

from backtest.trade_simulator import SimulatedTrade, TradeOutcome


@dataclass
class BacktestMetrics:
    """Aggregated performance statistics."""
    total_trades: int
    wins: int
    losses: int
    breakevens: int
    win_rate: float
    avg_win_r: float
    avg_loss_r: float
    profit_factor: float
    total_r: float
    max_drawdown_pct: float
    sharpe_ratio: float
    avg_duration_candles: float
    best_trade_r: float
    worst_trade_r: float
    expectancy_r: float
    final_balance: float
    initial_balance: float

    @property
    def total_return_pct(self) -> float:
        if self.initial_balance == 0:
            return 0.0
        return (self.final_balance - self.initial_balance) / self.initial_balance

    def __str__(self) -> str:
        return (
            f"Trades={self.total_trades} | WR={self.win_rate:.1%} | "
            f"Expectancy={self.expectancy_r:+.2f}R | "
            f"Total={self.total_r:+.1f}R | MaxDD={self.max_drawdown_pct:.1%} | "
            f"Sharpe={self.sharpe_ratio:.2f} | "
            f"Return={self.total_return_pct:+.1%}"
        )


def calculate_metrics(
    trades: List[SimulatedTrade],
    risk_per_trade: float = 0.01,
    initial_balance: float = 10_000.0,
) -> BacktestMetrics:
    """
    Calculate comprehensive performance metrics.

    Args:
        trades:           List of SimulatedTrade results.
        risk_per_trade:   Fraction of account risked per trade (default 1%).
        initial_balance:  Starting account balance for equity curve.

    Returns:
        BacktestMetrics dataclass.
    """
    closed = [t for t in trades if t.outcome != TradeOutcome.OPEN]

    if not closed:
        return BacktestMetrics(
            total_trades=0, wins=0, losses=0, breakevens=0,
            win_rate=0.0, avg_win_r=0.0, avg_loss_r=0.0,
            profit_factor=0.0, total_r=0.0, max_drawdown_pct=0.0,
            sharpe_ratio=0.0, avg_duration_candles=0.0,
            best_trade_r=0.0, worst_trade_r=0.0, expectancy_r=0.0,
            final_balance=initial_balance, initial_balance=initial_balance,
        )

    wins       = [t for t in closed if t.pnl_r > 0.05]
    losses     = [t for t in closed if t.pnl_r < -0.05]
    breakevens = [t for t in closed if abs(t.pnl_r) <= 0.05]

    win_rate   = len(wins) / len(closed)
    avg_win_r  = float(np.mean([t.pnl_r for t in wins]))   if wins   else 0.0
    avg_loss_r = float(np.mean([t.pnl_r for t in losses])) if losses else 0.0

    total_win_r  = sum(t.pnl_r for t in wins)
    total_loss_r = abs(sum(t.pnl_r for t in losses))
    profit_factor = total_win_r / total_loss_r if total_loss_r > 0 else float("inf")

    total_r = sum(t.pnl_r for t in closed)

    # ── Equity Curve ─────────────────────────────────────────────
    balance = initial_balance
    equity = [balance]
    period_returns: List[float] = []

    for t in closed:
        ret = t.pnl_r * risk_per_trade          # fraction of account
        balance *= (1.0 + ret)
        equity.append(balance)
        period_returns.append(ret)

    # Max drawdown
    peak = equity[0]
    max_dd = 0.0
    for val in equity:
        if val > peak:
            peak = val
        dd = (peak - val) / peak
        if dd > max_dd:
            max_dd = dd

    # Annualised Sharpe ratio based on actual trading period
    if len(period_returns) > 1:
        mean_r = float(np.mean(period_returns))
        std_r  = float(np.std(period_returns, ddof=1))
        
        # Calculate actual duration of the backtest
        trading_days = (closed[-1].exit_time - closed[0].entry_time).days
        if trading_days > 0:
            trades_per_year = len(closed) / (trading_days / 365)
        else:
            trades_per_year = len(closed) * 365  # Fallback if trades are all on day 1
        
        ann_factor = math.sqrt(trades_per_year)
        sharpe = (mean_r / std_r) * ann_factor if std_r > 0 else 0.0
    else:
        sharpe = 0.0

    avg_dur     = float(np.mean([t.duration_candles for t in closed]))
    best_r      = max(t.pnl_r for t in closed)
    worst_r     = min(t.pnl_r for t in closed)
    expectancy  = win_rate * avg_win_r + (1 - win_rate) * avg_loss_r

    return BacktestMetrics(
        total_trades=len(closed),
        wins=len(wins),
        losses=len(losses),
        breakevens=len(breakevens),
        win_rate=win_rate,
        avg_win_r=avg_win_r,
        avg_loss_r=avg_loss_r,
        profit_factor=profit_factor,
        total_r=total_r,
        max_drawdown_pct=max_dd,
        sharpe_ratio=sharpe,
        avg_duration_candles=avg_dur,
        best_trade_r=best_r,
        worst_trade_r=worst_r,
        expectancy_r=expectancy,
        final_balance=balance,
        initial_balance=initial_balance,
    )
