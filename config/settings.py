"""
Configuration loader — reads config.yaml into typed dataclasses,
then applies environment variable overrides.

Resolution order (highest wins):
  1. Environment variables (see .env.example for full list)
  2. config.yaml values
  3. Hardcoded defaults

A .env file in the project root is automatically loaded if present.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import List, Optional

import yaml


# ── .env loader (no extra dependency) ───────────────────────────

def _load_dotenv(dotenv_path: Optional[str] = None) -> None:
    """
    Load key=value pairs from a .env file into os.environ.
    Skips lines that are already set (env vars take precedence over .env).
    """
    path = Path(dotenv_path or Path(__file__).parent.parent / ".env")
    if not path.exists():
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key not in os.environ:   # don't overwrite real env vars
                os.environ[key] = value


# ── Env-var helper ────────────────────────────────────────────────

def _env(key: str, default, cast=None):
    """Read an env var, cast it, and fall back to default on missing/error."""
    val = os.environ.get(key)
    if val is None:
        return default
    if cast is None:
        return val
    try:
        if cast is bool:
            return val.lower() in ("1", "true", "yes", "on")
        return cast(val)
    except (ValueError, TypeError):
        return default


# ── Sub-configs ───────────────────────────────────────────────────


@dataclass(frozen=True)
class BotConfig:
    mode: str = "paper"      # paper | live
    log_level: str = "INFO"


@dataclass(frozen=True)
class ExchangeConfig:
    name: str = "binance"
    market_type: str = "futures"
    auto_discover_pairs: bool = True
    max_pairs: int = 50
    pairs: List[str] = field(default_factory=lambda: ["BTC/USDT", "ETH/USDT", "SOL/USDT"])
    proxy_url: str = ""
    sandbox: bool = False


@dataclass(frozen=True)
class TimeframeConfig:
    primary: str = "15m"
    trend_high: str = "4h"
    trend_mid: str = "1h"


@dataclass(frozen=True)
class IndicatorConfig:
    atr_period: int = 14
    ema_period: int = 50
    volume_ma_period: int = 20


@dataclass(frozen=True)
class ZoneDetectionConfig:
    impulse_atr_multiplier: float = 1.5
    base_atr_multiplier: float = 0.8
    min_quality_score: int = 3
    max_zone_age_hours: int = 48
    max_zone_width_atr: float = 1.5
    max_zone_tests: int = 2
    include_continuation: bool = True


@dataclass(frozen=True)
class EntryConfig:
    confirmation_signals: List[str] = field(
        default_factory=lambda: ["engulfing", "pin_bar", "volume_absorption", "inside_bar"]
    )
    limit_buffer_pct: float = 0.0005


@dataclass(frozen=True)
class RiskConfig:
    risk_per_trade_pct: float = 0.01
    max_concurrent_trades: int = 3
    daily_loss_limit_pct: float = 0.05
    sl_atr_buffer: float = 0.5
    consecutive_loss_pause_hours: int = 2
    max_consecutive_losses: int = 3


@dataclass(frozen=True)
class TradeManagementConfig:
    tp1_rr: float = 1.0
    tp1_close_pct: float = 0.4
    tp2_rr: float = 2.0
    tp2_close_pct: float = 0.4
    tp3_type: str = "trailing"
    tp3_close_pct: float = 0.2
    breakeven_on_tp1: bool = True
    trailing_method: str = "prev_candle"


@dataclass(frozen=True)
class TradingHours:
    start: str = "08:00"
    end: str = "22:00"


@dataclass(frozen=True)
class FiltersConfig:
    trading_hours_utc: TradingHours = field(default_factory=TradingHours)
    pause_on_news: bool = True
    check_funding_rate: bool = True
    funding_rate_threshold: float = 0.0005
    funding_rate_extreme: float = 0.001


@dataclass(frozen=True)
class TelegramConfig:
    """Telegram alert integration. Set via env vars (see .env.example)."""
    enabled: bool = False
    bot_token: str = ""
    chat_id: str = ""
    # Which events to notify on
    on_signal: bool = True       # new entry signal detected
    on_trade_open: bool = True   # trade order placed
    on_tp1: bool = True          # TP1 hit, SL → breakeven
    on_tp2: bool = True          # TP2 hit (win)
    on_sl: bool = True           # SL hit (loss)
    on_circuit_breaker: bool = True
    on_daily_summary: bool = True


# ── Root Settings ─────────────────────────────────────────────────


@dataclass(frozen=True)
class Settings:
    bot: BotConfig = field(default_factory=BotConfig)
    exchange: ExchangeConfig = field(default_factory=ExchangeConfig)
    timeframes: TimeframeConfig = field(default_factory=TimeframeConfig)
    indicators: IndicatorConfig = field(default_factory=IndicatorConfig)
    zone_detection: ZoneDetectionConfig = field(default_factory=ZoneDetectionConfig)
    entry: EntryConfig = field(default_factory=EntryConfig)
    risk: RiskConfig = field(default_factory=RiskConfig)
    trade_management: TradeManagementConfig = field(default_factory=TradeManagementConfig)
    filters: FiltersConfig = field(default_factory=FiltersConfig)
    telegram: TelegramConfig = field(default_factory=TelegramConfig)


# ── YAML builder ──────────────────────────────────────────────────


def _build_dataclass(cls, data: Optional[dict]):
    """Recursively build a dataclass from a dict, handling nested dataclasses."""
    if data is None:
        return cls()

    field_types = {f.name: f.type for f in cls.__dataclass_fields__.values()}
    kwargs = {}

    for key, value in data.items():
        if key not in field_types:
            continue

        field_type = field_types[key]

        if isinstance(field_type, str):
            field_type = eval(field_type)

        if isinstance(field_type, type) and hasattr(field_type, "__dataclass_fields__"):
            kwargs[key] = _build_dataclass(field_type, value)
        elif isinstance(value, dict):
            dc_field = cls.__dataclass_fields__[key]
            if dc_field.default_factory is not None:
                default = dc_field.default_factory()
                if hasattr(type(default), "__dataclass_fields__"):
                    kwargs[key] = _build_dataclass(type(default), value)
                    continue
            kwargs[key] = value
        else:
            kwargs[key] = value

    return cls(**kwargs)


# ── Env-var override layer ────────────────────────────────────────


def _apply_env_overrides(s: Settings) -> Settings:
    """
    Override any setting with its corresponding environment variable.
    Env vars always win over config.yaml. See .env.example for the full list.
    """
    new_bot = replace(
        s.bot,
        mode=_env("SND_MODE", s.bot.mode),
        log_level=_env("SND_LOG_LEVEL", s.bot.log_level),
    )

    new_exchange = replace(
        s.exchange,
        sandbox=_env("BINANCE_SANDBOX", s.exchange.sandbox, bool),
        proxy_url=_env("SND_PROXY_URL", s.exchange.proxy_url),
        max_pairs=_env("SND_MAX_PAIRS", s.exchange.max_pairs, int),
        auto_discover_pairs=_env("SND_AUTO_DISCOVER", s.exchange.auto_discover_pairs, bool),
    )

    new_risk = replace(
        s.risk,
        risk_per_trade_pct=_env("SND_RISK_PCT", s.risk.risk_per_trade_pct, float),
        max_concurrent_trades=_env("SND_MAX_TRADES", s.risk.max_concurrent_trades, int),
        daily_loss_limit_pct=_env("SND_DAILY_LOSS_LIMIT", s.risk.daily_loss_limit_pct, float),
        sl_atr_buffer=_env("SND_SL_ATR_BUFFER", s.risk.sl_atr_buffer, float),
        max_consecutive_losses=_env("SND_MAX_LOSSES", s.risk.max_consecutive_losses, int),
        consecutive_loss_pause_hours=_env("SND_PAUSE_HOURS", s.risk.consecutive_loss_pause_hours, int),
    )

    new_trade = replace(
        s.trade_management,
        tp1_rr=_env("SND_TP1_RR", s.trade_management.tp1_rr, float),
        tp2_rr=_env("SND_TP2_RR", s.trade_management.tp2_rr, float),
        tp1_close_pct=_env("SND_TP1_PCT", s.trade_management.tp1_close_pct, float),
        tp2_close_pct=_env("SND_TP2_PCT", s.trade_management.tp2_close_pct, float),
    )

    new_zone = replace(
        s.zone_detection,
        min_quality_score=_env("SND_MIN_SCORE", s.zone_detection.min_quality_score, int),
        max_zone_age_hours=_env("SND_MAX_ZONE_AGE", s.zone_detection.max_zone_age_hours, int),
        max_zone_width_atr=_env("SND_MAX_ZONE_WIDTH", s.zone_detection.max_zone_width_atr, float),
        max_zone_tests=_env("SND_MAX_ZONE_TESTS", s.zone_detection.max_zone_tests, int),
        impulse_atr_multiplier=_env("SND_IMPULSE_MULT", s.zone_detection.impulse_atr_multiplier, float),
        base_atr_multiplier=_env("SND_BASE_MULT", s.zone_detection.base_atr_multiplier, float),
        include_continuation=_env("SND_INCLUDE_CONT", s.zone_detection.include_continuation, bool),
    )

    # Telegram — always read from env (never in YAML for security)
    tg_token = _env("TELEGRAM_BOT_TOKEN", s.telegram.bot_token)
    tg_chat  = _env("TELEGRAM_CHAT_ID",   s.telegram.chat_id)
    new_tg = replace(
        s.telegram,
        enabled=bool(tg_token and tg_chat),
        bot_token=tg_token,
        chat_id=tg_chat,
        on_signal=_env("TG_ON_SIGNAL",   s.telegram.on_signal,   bool),
        on_trade_open=_env("TG_ON_OPEN", s.telegram.on_trade_open, bool),
        on_tp1=_env("TG_ON_TP1",         s.telegram.on_tp1,       bool),
        on_tp2=_env("TG_ON_TP2",         s.telegram.on_tp2,       bool),
        on_sl=_env("TG_ON_SL",           s.telegram.on_sl,        bool),
        on_circuit_breaker=_env("TG_ON_CB", s.telegram.on_circuit_breaker, bool),
        on_daily_summary=_env("TG_DAILY", s.telegram.on_daily_summary, bool),
    )

    return replace(
        s,
        bot=new_bot,
        exchange=new_exchange,
        risk=new_risk,
        trade_management=new_trade,
        zone_detection=new_zone,
        telegram=new_tg,
    )


# ── Public loader ─────────────────────────────────────────────────


def load_settings(config_path: Optional[str] = None) -> Settings:
    """
    Load settings from config.yaml, then apply env var overrides.

    Resolution order:
      1. Env vars (highest priority)
      2. config.yaml
      3. Hardcoded defaults
    """
    # Load .env file first so its values are available as env vars
    _load_dotenv()

    if config_path is None:
        config_path = os.environ.get("SND_CONFIG_PATH")
    if config_path is None:
        config_path = str(Path(__file__).parent / "config.yaml")

    path = Path(config_path)
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")

    with open(path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)

    base = _build_dataclass(Settings, raw) if raw else Settings()
    return _apply_env_overrides(base)

