"""
Order Manager — Phase 5

Handles all order placement and management on Binance.
Supports two modes:
  - PAPER: logs orders, simulates fills instantly (no real money)
  - LIVE:  places real orders via ccxt (limit entry, stop-market SL, limit TP)

Order flow for each trade:
  1. Place LIMIT entry order
  2. On fill: place STOP-MARKET SL + LIMIT TP1 + LIMIT TP2
  3. On TP1 hit: cancel TP2, replace with new TP2 at same level but smaller size;
                 move SL to breakeven (cancel old SL, place new one at entry)
  4. On TP2 hit: close any remainder
"""

from __future__ import annotations

import logging
import time as time_mod
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Dict, Optional, Tuple

import ccxt

from config.settings import ExchangeConfig, RiskConfig, TradeManagementConfig
from core.position_sizer import TradeSpec
from core.types import ZoneType
from engine.trade_tracker import TradeRecord, TradeStatus, TradeTracker

logger = logging.getLogger(__name__)


class BotMode(str, Enum):
    PAPER = "paper"
    LIVE  = "live"


@dataclass
class OrderResult:
    order_id: str
    symbol: str
    side: str           # "buy" | "sell"
    order_type: str     # "limit" | "stop_market"
    price: float
    amount: float
    status: str         # "open" | "filled" | "cancelled"
    simulated: bool


class OrderManager:
    """
    Places and tracks orders on Binance.

    Usage:
        om = OrderManager(exchange_config, mode=BotMode.PAPER)
        result = om.place_entry(spec)
        om.place_sl_tp(trade_id, spec, tracker)
    """

    def __init__(
        self,
        exchange_config: ExchangeConfig,
        trade_config: TradeManagementConfig,
        mode: BotMode = BotMode.PAPER,
        api_key: str = "",
        api_secret: str = "",
    ):
        self.cfg        = exchange_config
        self.trade_cfg  = trade_config
        self.mode       = mode
        self._paper_id  = 1000  # auto-increment for paper order IDs
        self.exchange: Optional[ccxt.Exchange] = None

        if mode == BotMode.LIVE:
            self._init_exchange(exchange_config, api_key, api_secret)

    # ── Exchange init ─────────────────────────────────────────────

    def _init_exchange(
        self, cfg: ExchangeConfig, api_key: str, api_secret: str
    ) -> None:
        exchange_class = getattr(ccxt, cfg.name)
        opts: dict = {
            "apiKey": api_key,
            "secret": api_secret,
            "enableRateLimit": True,
            "timeout": 30_000,
            "options": {"defaultType": cfg.market_type},
        }
        if cfg.proxy_url:
            opts["proxies"] = {"http": cfg.proxy_url, "https": cfg.proxy_url}

        self.exchange = exchange_class(opts)
        if cfg.sandbox:
            self.exchange.set_sandbox_mode(True)

        self.exchange.load_markets()
        logger.info("OrderManager: LIVE mode connected to %s", cfg.name)

    # ── Entry Order ───────────────────────────────────────────────

    def place_entry(self, spec: TradeSpec) -> OrderResult:
        """
        Place a LIMIT entry order with a small buffer for faster fill.
        """
        side = "buy" if spec.direction == ZoneType.DEMAND else "sell"
        # Apply slippage buffer
        buffer = 0.0005
        if spec.direction == ZoneType.DEMAND:
            price = spec.entry_price * (1 + buffer)  # slightly above for faster buy fill
        else:
            price = spec.entry_price * (1 - buffer)

        if self.mode == BotMode.PAPER:
            return self._paper_order(spec.symbol, side, "limit", price, spec.position_size)

        return self._live_limit(spec.symbol, side, spec.position_size, price)

    # ── SL + TP Orders ────────────────────────────────────────────

    def place_sl(self, spec: TradeSpec) -> OrderResult:
        """Place a STOP-MARKET stop loss order."""
        side = "sell" if spec.direction == ZoneType.DEMAND else "buy"

        if self.mode == BotMode.PAPER:
            return self._paper_order(spec.symbol, side, "stop_market", spec.stop_loss, spec.position_size)

        return self._live_stop_market(spec.symbol, side, spec.position_size, spec.stop_loss)

    def place_tp1(self, spec: TradeSpec) -> OrderResult:
        """Place LIMIT TP1 for tp1_close_pct of the position."""
        side = "sell" if spec.direction == ZoneType.DEMAND else "buy"

        if self.mode == BotMode.PAPER:
            return self._paper_order(spec.symbol, side, "limit", spec.tp1, spec.tp1_size)

        return self._live_limit(spec.symbol, side, spec.tp1_size, spec.tp1)

    def place_tp2(self, spec: TradeSpec) -> OrderResult:
        """Place LIMIT TP2 for tp2_close_pct of the position."""
        side = "sell" if spec.direction == ZoneType.DEMAND else "buy"

        if self.mode == BotMode.PAPER:
            return self._paper_order(spec.symbol, side, "limit", spec.tp2, spec.tp2_size)

        return self._live_limit(spec.symbol, side, spec.tp2_size, spec.tp2)

    def move_sl_to_breakeven(
        self, symbol: str, old_sl_order_id: str, entry_price: float,
        size: float, direction: ZoneType,
    ) -> OrderResult:
        """Cancel old SL and place a new one at entry price (breakeven)."""
        side = "sell" if direction == ZoneType.DEMAND else "buy"

        self.cancel_order(symbol, old_sl_order_id)

        if self.mode == BotMode.PAPER:
            return self._paper_order(symbol, side, "stop_market", entry_price, size)

        return self._live_stop_market(symbol, side, size, entry_price)

    def cancel_order(self, symbol: str, order_id: str) -> bool:
        """Cancel a single order. Returns True on success."""
        if self.mode == BotMode.PAPER:
            logger.info("PAPER: cancel order %s on %s", order_id, symbol)
            return True

        try:
            self.exchange.cancel_order(order_id, symbol)
            logger.info("Cancelled order %s on %s", order_id, symbol)
            return True
        except ccxt.OrderNotFound:
            logger.warning("Order %s already filled/cancelled", order_id)
            return False
        except Exception as e:
            logger.error("Failed to cancel order %s: %s", order_id, e)
            return False

    def cancel_all_for_symbol(self, symbol: str) -> int:
        """Cancel all open orders for a symbol. Returns count cancelled."""
        if self.mode == BotMode.PAPER:
            logger.info("PAPER: cancel all orders for %s", symbol)
            return 0

        try:
            orders = self.exchange.fetch_open_orders(symbol)
            for o in orders:
                self.exchange.cancel_order(o["id"], symbol)
            return len(orders)
        except Exception as e:
            logger.error("cancel_all_for_symbol(%s): %s", symbol, e)
            return 0

    def check_order_filled(self, symbol: str, order_id: str) -> Tuple[bool, float]:
        """
        Check if a specific order has been filled.

        Returns:
            (filled: bool, fill_price: float)
        """
        if self.mode == BotMode.PAPER:
            # Paper mode: always assume instantly filled
            return True, 0.0

        try:
            order = self.exchange.fetch_order(order_id, symbol)
            filled = order["status"] == "closed"
            fill_price = order.get("average") or order.get("price") or 0.0
            return filled, float(fill_price)
        except Exception as e:
            logger.error("check_order_filled(%s, %s): %s", symbol, order_id, e)
            return False, 0.0

    # ── Live Helpers ──────────────────────────────────────────────

    def _live_limit(
        self, symbol: str, side: str, amount: float, price: float
    ) -> OrderResult:
        try:
            order = self.exchange.create_limit_order(symbol, side, amount, price)
            return OrderResult(
                order_id=str(order["id"]),
                symbol=symbol, side=side, order_type="limit",
                price=price, amount=amount,
                status=order.get("status", "open"), simulated=False,
            )
        except Exception as e:
            logger.error("place_limit(%s %s %.4f @ %.4f): %s", symbol, side, amount, price, e)
            raise

    def _live_stop_market(
        self, symbol: str, side: str, amount: float, stop_price: float
    ) -> OrderResult:
        try:
            order = self.exchange.create_order(
                symbol, "stop_market", side, amount,
                params={"stopPrice": stop_price, "reduceOnly": True},
            )
            return OrderResult(
                order_id=str(order["id"]),
                symbol=symbol, side=side, order_type="stop_market",
                price=stop_price, amount=amount,
                status=order.get("status", "open"), simulated=False,
            )
        except Exception as e:
            logger.error("place_stop_market(%s %s %.4f @ %.4f): %s", symbol, side, amount, stop_price, e)
            raise

    # ── Paper Helpers ─────────────────────────────────────────────

    def _paper_order(
        self, symbol: str, side: str, order_type: str, price: float, amount: float
    ) -> OrderResult:
        oid = f"PAPER-{self._paper_id}"
        self._paper_id += 1
        logger.info(
            "PAPER ORDER %s: %s %s %.4f @ %.4f", oid, symbol, side, amount, price
        )
        return OrderResult(
            order_id=oid, symbol=symbol, side=side,
            order_type=order_type, price=price, amount=amount,
            status="open", simulated=True,
        )
