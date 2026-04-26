"""
Binance data client — fetches OHLCV data and discovers top futures pairs.

Uses the `ccxt` library for exchange interaction.
All methods are synchronous (Phase 1 doesn't need async yet).
"""

from __future__ import annotations

import logging
import time as time_mod
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

import ccxt
import pandas as pd

from config.settings import ExchangeConfig

logger = logging.getLogger(__name__)

# Stablecoins and leveraged tokens to exclude from pair discovery
_EXCLUDED_QUOTES = {"BUSD", "TUSD", "FDUSD", "DAI", "USDC"}
_EXCLUDED_PATTERNS = {"UP/", "DOWN/", "BEAR/", "BULL/", "3L/", "3S/"}


class BinanceClient:
    """
    Handles all Binance data fetching.
    
    Usage:
        client = BinanceClient(exchange_config)
        pairs = client.discover_top_pairs(limit=50)
        df = client.fetch_ohlcv("BTC/USDT", "15m", limit=500)
    """

    def __init__(self, config: ExchangeConfig):
        self.config = config

        # Initialize ccxt exchange
        exchange_class = getattr(ccxt, config.name, None)
        if exchange_class is None:
            raise ValueError(f"Exchange '{config.name}' not supported by ccxt")

        exchange_opts = {
            "enableRateLimit": True,
            "timeout": 30000,  # 30 second timeout
            "options": {
                "defaultType": config.market_type,
                "fetchMarkets": ["linear"] if config.market_type == "futures" else ["spot"]
            },
        }

        # Proxy support (for regions where Binance is blocked)
        if config.proxy_url:
            exchange_opts["proxies"] = {
                "http": config.proxy_url,
                "https": config.proxy_url,
            }

        self.exchange: ccxt.Exchange = exchange_class(exchange_opts)

        # Sandbox / testnet mode
        if config.sandbox:
            self.exchange.set_sandbox_mode(True)

        self._markets_loaded = False

        logger.info(
            "BinanceClient initialized: exchange=%s, market_type=%s%s",
            config.name,
            config.market_type,
            f", proxy={config.proxy_url}" if config.proxy_url else "",
        )

    # ── Market Discovery ─────────────────────────────────────

    def _ensure_markets_loaded(self) -> None:
        """Lazy-load market info on first use."""
        if not self._markets_loaded:
            self.exchange.load_markets()
            self._markets_loaded = True
            logger.info("Markets loaded: %d total", len(self.exchange.markets))

    def discover_top_pairs(self, limit: int = 50) -> List[str]:
        """
        Discover the top N USDT perpetual futures pairs by 24h volume.
        
        Filters out:
          - Non-USDT pairs
          - Stablecoins (BUSD, TUSD, etc.)
          - Leveraged tokens (UP, DOWN, BEAR, BULL)
          - Inactive / delisted pairs
        
        Returns:
            Sorted list of symbols (e.g., ["BTC/USDT", "ETH/USDT", ...]).
        """
        self._ensure_markets_loaded()

        logger.info("Discovering top %d futures pairs by 24h volume...", limit)

        # Fetch 24h tickers for volume data
        tickers = self.exchange.fetch_tickers()

        # Filter and sort
        pair_volumes: List[Tuple[str, float]] = []

        for symbol, ticker in tickers.items():
            # Must be USDT pair
            if not symbol.endswith("/USDT") and not symbol.endswith("/USDT:USDT"):
                continue

            # Clean symbol for filtering
            base = symbol.split("/")[0]

            # Exclude stablecoins
            if base in _EXCLUDED_QUOTES:
                continue

            # Exclude leveraged tokens
            if any(pat in symbol for pat in _EXCLUDED_PATTERNS):
                continue

            # Must have volume data
            quote_volume = ticker.get("quoteVolume", 0) or 0
            if quote_volume <= 0:
                continue

            # Must be active
            market = self.exchange.markets.get(symbol, {})
            if not market.get("active", True):
                continue

            # For futures, prefer linear perpetuals
            if self.config.market_type == "futures":
                if not market.get("linear", True):
                    continue

            pair_volumes.append((symbol, quote_volume))

        # Sort by quote volume (USDT) descending
        pair_volumes.sort(key=lambda x: x[1], reverse=True)

        # Take top N
        top_pairs = [sym for sym, vol in pair_volumes[:limit]]

        logger.info(
            "Discovered %d pairs. Top 5: %s",
            len(top_pairs),
            [f"{s} (${v/1e6:.0f}M)" for s, v in pair_volumes[:5]],
        )

        return top_pairs

    def get_tradeable_pairs(self) -> List[str]:
        """
        Get the list of pairs to trade based on config.
        
        If auto_discover_pairs is True, dynamically fetches top pairs.
        Otherwise, uses the manual list from config.
        """
        if self.config.auto_discover_pairs:
            return self.discover_top_pairs(limit=self.config.max_pairs)
        return self.config.pairs

    # ── OHLCV Data ───────────────────────────────────────────

    def fetch_ohlcv(
        self,
        symbol: str,
        timeframe: str = "15m",
        limit: int = 500,
        since: Optional[datetime] = None,
    ) -> pd.DataFrame:
        """
        Fetch OHLCV candles for a symbol.
        
        Args:
            symbol: Trading pair (e.g., "BTC/USDT").
            timeframe: Candle interval ("1m", "15m", "1h", "4h", "1d").
            limit: Maximum number of candles to fetch (max 1500 on Binance).
            since: Start time (UTC). If None, fetches most recent candles.
        
        Returns:
            DataFrame with columns: open, high, low, close, volume
            Index: DatetimeIndex (UTC)
        """
        self._ensure_markets_loaded()

        since_ms = None
        if since is not None:
            since_ms = int(since.timestamp() * 1000)

        logger.debug("Fetching OHLCV: %s %s limit=%d", symbol, timeframe, limit)

        ohlcv = self.exchange.fetch_ohlcv(
            symbol,
            timeframe=timeframe,
            since=since_ms,
            limit=limit,
        )

        if not ohlcv:
            logger.warning("No OHLCV data returned for %s %s", symbol, timeframe)
            return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])

        df = pd.DataFrame(
            ohlcv,
            columns=["timestamp", "open", "high", "low", "close", "volume"],
        )

        # Convert timestamp to datetime index
        df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms", utc=True)
        df.set_index("timestamp", inplace=True)
        df.index.name = "timestamp"

        # Ensure numeric types
        for col in ["open", "high", "low", "close", "volume"]:
            df[col] = pd.to_numeric(df[col], errors="coerce")

        logger.debug(
            "Fetched %d candles for %s %s (%s → %s)",
            len(df),
            symbol,
            timeframe,
            df.index[0],
            df.index[-1],
        )

        return df

    def fetch_multi_timeframe(
        self,
        symbol: str,
        tf_primary: str = "15m",
        tf_trend_mid: str = "1h",
        tf_trend_high: str = "4h",
        limit_primary: int = 500,
        limit_trend: int = 100,
    ) -> Dict[str, pd.DataFrame]:
        """
        Fetch OHLCV data for all required timeframes in one call.
        
        Returns:
            Dict with keys: "15m", "1h", "4h" → DataFrames.
        """
        data: Dict[str, pd.DataFrame] = {}

        for tf, lim in [
            (tf_primary, limit_primary),
            (tf_trend_mid, limit_trend),
            (tf_trend_high, limit_trend),
        ]:
            data[tf] = self.fetch_ohlcv(symbol, timeframe=tf, limit=lim)
            # Respect rate limits
            time_mod.sleep(0.2)

        return data

    # ── Funding Rate (Futures) ───────────────────────────────

    def fetch_funding_rate(self, symbol: str) -> Optional[float]:
        """
        Fetch the current funding rate for a futures pair.
        
        Returns:
            Funding rate as a decimal (e.g., 0.0001 = 0.01%),
            or None if not available.
        """
        if self.config.market_type != "futures":
            return None

        try:
            funding = self.exchange.fetch_funding_rate(symbol)
            rate = funding.get("fundingRate")
            logger.debug("Funding rate for %s: %s", symbol, rate)
            return rate
        except Exception as e:
            logger.warning("Failed to fetch funding rate for %s: %s", symbol, e)
            return None
