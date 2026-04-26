"""
Telegram Notifier — sends trade alerts via Telegram Bot API.

All events are non-blocking (failures are logged, not raised).
Configure via environment variables in .env:
    TELEGRAM_BOT_TOKEN=<your token>
    TELEGRAM_CHAT_ID=<your chat id>

Get a bot token: message @BotFather on Telegram → /newbot
Get your chat ID: message @userinfobot on Telegram
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime
from typing import Optional

import requests

from config.settings import TelegramConfig
from core.position_sizer import TradeSpec
from core.types import ZoneType
from engine.trade_tracker import TradeRecord, TradeStatus

logger = logging.getLogger(__name__)

_API_URL = "https://api.telegram.org/bot{token}/sendMessage"


class TelegramNotifier:
    """
    Sends formatted Telegram alerts for all major bot events.

    Usage:
        notifier = TelegramNotifier(settings.telegram)
        notifier.signal_found(spec, zone_score=4)
        notifier.trade_opened(record)
        notifier.tp2_hit("BTC/USDT", 69500.0, pnl_usdt=12.50)
    """

    def __init__(self, config: TelegramConfig):
        self.cfg = config
        self._session = requests.Session()

    @property
    def enabled(self) -> bool:
        return self.cfg.enabled and bool(self.cfg.bot_token) and bool(self.cfg.chat_id)

    # ── Event methods ─────────────────────────────────────────────

    def signal_found(self, spec: TradeSpec, zone_score: int = 0) -> None:
        if not self.enabled or not self.cfg.on_signal:
            return
        dir_emoji = "🟢 LONG" if spec.direction == ZoneType.DEMAND else "🔴 SHORT"
        msg = (
            f"🎯 *Entry Signal*\n"
            f"`{spec.symbol}` {dir_emoji}\n\n"
            f"• Entry:  `{spec.entry_price:.4f}`\n"
            f"• SL:     `{spec.stop_loss:.4f}`\n"
            f"• TP1:    `{spec.tp1:.4f}`\n"
            f"• TP2:    `{spec.tp2:.4f}`\n"
            f"• Size:   `{spec.position_size:.4f}`\n"
            f"• Risk:   `${spec.risk_amount:.2f}` ({spec.risk_pct:.1%})\n"
            f"• RR:     `{spec.reward_risk_tp2:.1f}x`\n"
            f"• Score:  `{zone_score}`\n"
            f"_{datetime.utcnow().strftime('%Y-%m-%d %H:%M')} UTC_"
        )
        self._send(msg)

    def trade_opened(self, record: TradeRecord) -> None:
        if not self.enabled or not self.cfg.on_trade_open:
            return
        dir_emoji = "🟢 LONG" if record.direction == ZoneType.DEMAND else "🔴 SHORT"
        msg = (
            f"✅ *Trade Opened* #{record.id}\n"
            f"`{record.symbol}` {dir_emoji}\n\n"
            f"• Entry:  `{record.entry_price:.4f}`\n"
            f"• SL:     `{record.stop_loss:.4f}`\n"
            f"• TP1:    `{record.tp1:.4f}`\n"
            f"• TP2:    `{record.tp2:.4f}`\n"
            f"• Size:   `{record.position_size:.4f}`\n"
            f"• Risk:   `${record.risk_amount:.2f}`\n"
            f"_{record.entry_time.strftime('%Y-%m-%d %H:%M')} UTC_"
        )
        self._send(msg)

    def tp1_hit(self, symbol: str, fill_price: float) -> None:
        if not self.enabled or not self.cfg.on_tp1:
            return
        msg = (
            f"⭐ *TP1 Hit*\n"
            f"`{symbol}` @ `{fill_price:.4f}`\n"
            f"SL moved to breakeven ✔\n"
            f"_{datetime.utcnow().strftime('%H:%M')} UTC_"
        )
        self._send(msg)

    def tp2_hit(self, symbol: str, fill_price: float, pnl_usdt: float) -> None:
        if not self.enabled or not self.cfg.on_tp2:
            return
        msg = (
            f"🏆 *TP2 Hit — WIN*\n"
            f"`{symbol}` @ `{fill_price:.4f}`\n"
            f"P&L: `+${pnl_usdt:.2f} USDT`\n"
            f"_{datetime.utcnow().strftime('%H:%M')} UTC_"
        )
        self._send(msg)

    def sl_hit(self, symbol: str, fill_price: float, pnl_usdt: float, breakeven: bool = False) -> None:
        if not self.enabled or not self.cfg.on_sl:
            return
        if breakeven:
            msg = (
                f"↔️ *Breakeven Exit*\n"
                f"`{symbol}` @ `{fill_price:.4f}`\n"
                f"No loss — SL was at entry price ✔\n"
                f"_{datetime.utcnow().strftime('%H:%M')} UTC_"
            )
        else:
            msg = (
                f"❌ *Stop Loss Hit*\n"
                f"`{symbol}` @ `{fill_price:.4f}`\n"
                f"P&L: `${pnl_usdt:.2f} USDT`\n"
                f"_{datetime.utcnow().strftime('%H:%M')} UTC_"
            )
        self._send(msg)

    def circuit_breaker(self, daily_pnl_pct: float, daily_pnl_usdt: float) -> None:
        if not self.enabled or not self.cfg.on_circuit_breaker:
            return
        msg = (
            f"⛔ *Circuit Breaker Activated*\n"
            f"Daily loss limit reached!\n\n"
            f"• Daily P&L: `${daily_pnl_usdt:.2f}` (`{daily_pnl_pct:.1%}`)\n"
            f"• Trading halted until next UTC day\n"
            f"_{datetime.utcnow().strftime('%Y-%m-%d %H:%M')} UTC_"
        )
        self._send(msg)

    def consecutive_loss_pause(self, losses: int, pause_hours: int) -> None:
        if not self.enabled:
            return
        msg = (
            f"⏸ *Trading Paused*\n"
            f"{losses} consecutive losses reached.\n"
            f"Resuming in `{pause_hours}h`\n"
            f"_{datetime.utcnow().strftime('%H:%M')} UTC_"
        )
        self._send(msg)

    def daily_summary(
        self,
        wins: int,
        losses: int,
        breakevens: int,
        pnl_usdt: float,
        pnl_pct: float,
        balance: float,
    ) -> None:
        if not self.enabled or not self.cfg.on_daily_summary:
            return
        total = wins + losses + breakevens
        wr = wins / total if total else 0
        emoji = "📈" if pnl_usdt >= 0 else "📉"
        msg = (
            f"{emoji} *Daily Summary*\n"
            f"_{datetime.utcnow().strftime('%Y-%m-%d')} UTC_\n\n"
            f"• Trades:   `{total}` (W{wins}/L{losses}/BE{breakevens})\n"
            f"• Win Rate: `{wr:.1%}`\n"
            f"• P&L:      `${pnl_usdt:+.2f}` (`{pnl_pct:+.1%}`)\n"
            f"• Balance:  `${balance:,.2f} USDT`"
        )
        self._send(msg)

    def info(self, message: str) -> None:
        """Send a plain info message."""
        if not self.enabled:
            return
        self._send(f"ℹ️ {message}")

    # ── Transport ─────────────────────────────────────────────────

    def _send(self, text: str) -> None:
        """Send message asynchronously so the bot loop never blocks."""
        threading.Thread(target=self._send_sync, args=(text,), daemon=True).start()

    def _send_sync(self, text: str) -> None:
        url = _API_URL.format(token=self.cfg.bot_token)
        try:
            resp = self._session.post(
                url,
                json={
                    "chat_id": self.cfg.chat_id,
                    "text": text,
                    "parse_mode": "Markdown",
                    "disable_web_page_preview": True,
                },
                timeout=10,
            )
            if not resp.ok:
                logger.warning(
                    "Telegram send failed: %d %s", resp.status_code, resp.text[:200]
                )
        except Exception as e:
            logger.warning("Telegram send error: %s", e)
