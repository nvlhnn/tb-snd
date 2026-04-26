"""
Position Sizer — calculates position size and exact trade levels.

Given an entry price, stop loss, and account risk parameters,
produces the full trade specification ready for order placement.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from config.settings import RiskConfig, TradeManagementConfig
from core.types import Zone, ZoneType


@dataclass(frozen=True)
class TradeSpec:
    """
    Complete specification for a single trade, ready for order placement.
    All price levels and sizes are pre-calculated.
    """
    symbol: str
    direction: ZoneType           # DEMAND = long, SUPPLY = short
    entry_price: float
    stop_loss: float
    tp1: float
    tp2: float
    risk_distance: float
    position_size: float          # in base currency units
    risk_amount: float            # in quote currency (USD)
    risk_pct: float               # fraction of account (e.g. 0.01)
    tp1_size: float               # units to close at TP1
    tp2_size: float               # units to close at TP2

    @property
    def reward_risk_tp2(self) -> float:
        if self.risk_distance == 0:
            return 0.0
        return abs(self.tp2 - self.entry_price) / self.risk_distance

    def __str__(self) -> str:
        dir_str = "LONG" if self.direction == ZoneType.DEMAND else "SHORT"
        return (
            f"{self.symbol} {dir_str} | "
            f"Entry={self.entry_price:.4f} SL={self.stop_loss:.4f} "
            f"TP1={self.tp1:.4f} TP2={self.tp2:.4f} | "
            f"Size={self.position_size:.4f} Risk=${self.risk_amount:.2f}"
        )


class PositionSizer:
    """
    Calculates position size and trade levels from a zone + entry signal.

    Usage:
        sizer = PositionSizer(risk_config, trade_config)
        spec = sizer.calculate(zone, entry_price, atr, account_balance)
    """

    def __init__(
        self,
        risk_config: RiskConfig,
        trade_config: TradeManagementConfig,
    ):
        self.risk = risk_config
        self.trade = trade_config

    def calculate(
        self,
        zone: Zone,
        entry_price: float,
        atr: float,
        account_balance: float,
        symbol: str,
    ) -> Optional[TradeSpec]:
        """
        Calculate full trade specification.

        Args:
            zone:            The SnD zone being traded.
            entry_price:     Confirmed entry price.
            atr:             Current ATR(14) for SL buffer.
            account_balance: Current account balance in quote currency.
            symbol:          Trading pair symbol.

        Returns:
            TradeSpec or None if the trade is invalid (zero risk distance).
        """
        if zone.zone_type == ZoneType.DEMAND:
            stop_loss   = zone.bottom - self.risk.sl_atr_buffer * atr
            risk_dist   = entry_price - stop_loss
            tp1         = entry_price + self.trade.tp1_rr * risk_dist
            tp2         = entry_price + self.trade.tp2_rr * risk_dist
        else:
            stop_loss   = zone.top + self.risk.sl_atr_buffer * atr
            risk_dist   = stop_loss - entry_price
            tp1         = entry_price - self.trade.tp1_rr * risk_dist
            tp2         = entry_price - self.trade.tp2_rr * risk_dist

        if risk_dist <= 0 or entry_price <= 0:
            return None

        risk_amount   = account_balance * self.risk.risk_per_trade_pct
        position_size = risk_amount / risk_dist
        tp1_size      = position_size * self.trade.tp1_close_pct
        tp2_size      = position_size * self.trade.tp2_close_pct

        return TradeSpec(
            symbol=symbol,
            direction=zone.zone_type,
            entry_price=entry_price,
            stop_loss=stop_loss,
            tp1=tp1,
            tp2=tp2,
            risk_distance=risk_dist,
            position_size=position_size,
            risk_amount=risk_amount,
            risk_pct=self.risk.risk_per_trade_pct,
            tp1_size=tp1_size,
            tp2_size=tp2_size,
        )
