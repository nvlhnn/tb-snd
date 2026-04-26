"""
Trade Simulator — simulates trade outcomes from entry signals bar-by-bar.

Given an entry signal, walks forward through subsequent candles and determines
whether SL, TP1, TP2 was hit first, then calculates final P&L in R-units.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Optional

import pandas as pd

from config.settings import RiskConfig, TradeManagementConfig
from core.types import Zone, ZoneType
from core.entry_signals import EntryCandidate


class TradeOutcome(str, Enum):
    WIN_TP1    = "WIN_TP1"      # TP1 hit, then SL moved to BE, then BE hit
    WIN_TP2    = "WIN_TP2"      # TP2 hit (main win)
    LOSS       = "LOSS"         # SL hit before any TP
    BREAKEVEN  = "BREAKEVEN"    # TP1 hit, then SL at BE hit
    OPEN       = "OPEN"         # End of data, trade still running


@dataclass
class SimulatedTrade:
    """Full record of a simulated trade."""
    symbol: str
    zone: Zone
    signal_type: str
    direction: ZoneType
    entry_price: float
    stop_loss: float
    tp1: float
    tp2: float
    risk_distance: float
    outcome: TradeOutcome
    exit_price: float
    pnl_r: float                  # P&L in R-units
    pnl_pct: float                # P&L as % of entry price
    entry_time: datetime
    exit_time: Optional[datetime]
    duration_candles: int


class TradeSimulator:
    """
    Simulates trade outcomes bar-by-bar from a given entry signal.

    Usage:
        sim = TradeSimulator(risk_config, trade_config)
        trade = sim.simulate(entry, df, entry_idx, atr, symbol)
    """

    def __init__(self, risk_config: RiskConfig, trade_config: TradeManagementConfig):
        self.risk = risk_config
        self.trade = trade_config

    def simulate(
        self,
        entry: EntryCandidate,
        df: pd.DataFrame,
        entry_idx: int,
        atr: float,
        symbol: str,
    ) -> SimulatedTrade:
        """
        Simulate a trade from entry_idx onwards through the DataFrame.

        Args:
            entry:     The detected entry signal.
            df:        15M OHLCV DataFrame with indicators.
            entry_idx: Candle index where entry fires.
            atr:       ATR at entry (for SL buffer calculation).
            symbol:    Trading pair.

        Returns:
            SimulatedTrade with outcome and P&L.
        """
        zone = entry.zone
        ep = entry.entry_price
        entry_time = df.index[entry_idx]

        # ── Level Calculation ────────────────────────────────────
        if zone.zone_type == ZoneType.DEMAND:
            sl = zone.bottom - self.risk.sl_atr_buffer * atr
            risk_dist = ep - sl
            tp1 = ep + self.trade.tp1_rr * risk_dist
            tp2 = ep + self.trade.tp2_rr * risk_dist
        else:
            sl = zone.top + self.risk.sl_atr_buffer * atr
            risk_dist = sl - ep
            tp1 = ep - self.trade.tp1_rr * risk_dist
            tp2 = ep - self.trade.tp2_rr * risk_dist

        if risk_dist <= 0:
            return self._build(
                symbol, zone, entry, ep, sl, tp1, tp2, risk_dist,
                TradeOutcome.LOSS, ep, -1.0, 0.0, entry_time, None, 0,
            )

        current_sl = sl
        tp1_hit = False

        # ── Walk Forward ─────────────────────────────────────────
        for i in range(entry_idx + 1, len(df)):
            hi = df["high"].iloc[i]
            lo = df["low"].iloc[i]
            ts = df.index[i]
            dur = i - entry_idx

            if zone.zone_type == ZoneType.DEMAND:
                # SL hit?
                if lo <= current_sl:
                    if tp1_hit:
                        # breakeven exit
                        return self._build(
                            symbol, zone, entry, ep, sl, tp1, tp2, risk_dist,
                            TradeOutcome.BREAKEVEN, current_sl, 0.0, 0.0,
                            entry_time, ts, dur,
                        )
                    pnl_r = (current_sl - ep) / risk_dist  # negative
                    return self._build(
                        symbol, zone, entry, ep, sl, tp1, tp2, risk_dist,
                        TradeOutcome.LOSS, current_sl, pnl_r,
                        (current_sl - ep) / ep, entry_time, ts, dur,
                    )
                # TP1 hit?
                if not tp1_hit and hi >= tp1:
                    tp1_hit = True
                    current_sl = ep  # move to breakeven
                # TP2 hit?
                if tp1_hit and hi >= tp2:
                    pnl_r = (
                        self.trade.tp1_rr * self.trade.tp1_close_pct
                        + self.trade.tp2_rr * self.trade.tp2_close_pct
                    )
                    return self._build(
                        symbol, zone, entry, ep, sl, tp1, tp2, risk_dist,
                        TradeOutcome.WIN_TP2, tp2, pnl_r,
                        (tp2 - ep) / ep, entry_time, ts, dur,
                    )

            else:  # SUPPLY
                if hi >= current_sl:
                    if tp1_hit:
                        return self._build(
                            symbol, zone, entry, ep, sl, tp1, tp2, risk_dist,
                            TradeOutcome.BREAKEVEN, current_sl, 0.0, 0.0,
                            entry_time, ts, dur,
                        )
                    pnl_r = (ep - current_sl) / risk_dist  # negative
                    return self._build(
                        symbol, zone, entry, ep, sl, tp1, tp2, risk_dist,
                        TradeOutcome.LOSS, current_sl, pnl_r,
                        (ep - current_sl) / ep, entry_time, ts, dur,
                    )
                if not tp1_hit and lo <= tp1:
                    tp1_hit = True
                    current_sl = ep
                if tp1_hit and lo <= tp2:
                    pnl_r = (
                        self.trade.tp1_rr * self.trade.tp1_close_pct
                        + self.trade.tp2_rr * self.trade.tp2_close_pct
                    )
                    return self._build(
                        symbol, zone, entry, ep, sl, tp1, tp2, risk_dist,
                        TradeOutcome.WIN_TP2, tp2, pnl_r,
                        (ep - tp2) / ep, entry_time, ts, dur,
                    )

        # ── End of Data ──────────────────────────────────────────
        last = df["close"].iloc[-1]
        last_ts = df.index[-1]
        dur = len(df) - entry_idx
        if zone.zone_type == ZoneType.DEMAND:
            pnl_r = (last - ep) / risk_dist
            pnl_pct = (last - ep) / ep
        else:
            pnl_r = (ep - last) / risk_dist
            pnl_pct = (ep - last) / ep

        return self._build(
            symbol, zone, entry, ep, sl, tp1, tp2, risk_dist,
            TradeOutcome.OPEN, last, pnl_r, pnl_pct,
            entry_time, last_ts, dur,
        )

    @staticmethod
    def _build(
        symbol, zone, entry, ep, sl, tp1, tp2, risk_dist,
        outcome, exit_price, pnl_r, pnl_pct,
        entry_time, exit_time, duration,
    ) -> SimulatedTrade:
        return SimulatedTrade(
            symbol=symbol,
            zone=zone,
            signal_type=entry.signal_type.value,
            direction=zone.zone_type,
            entry_price=ep,
            stop_loss=sl,
            tp1=tp1,
            tp2=tp2,
            risk_distance=risk_dist,
            outcome=outcome,
            exit_price=exit_price,
            pnl_r=pnl_r,
            pnl_pct=pnl_pct,
            entry_time=entry_time,
            exit_time=exit_time,
            duration_candles=duration,
        )
