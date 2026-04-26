"""
Technical indicators — ATR, EMA, Volume MA.

All functions accept pandas DataFrames and return Series/values.
Vectorised with numpy for backtesting speed.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


# ── ATR (Wilder's Smoothing) ────────────────────────────────


def true_range(df: pd.DataFrame) -> pd.Series:
    """
    Calculate True Range for each row.
    
    TR = max(
        high - low,
        abs(high - prev_close),
        abs(low  - prev_close)
    )
    
    Expects columns: 'high', 'low', 'close'.
    """
    high = df["high"]
    low = df["low"]
    prev_close = df["close"].shift(1)

    tr1 = high - low
    tr2 = (high - prev_close).abs()
    tr3 = (low - prev_close).abs()

    return pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """
    Average True Range using Wilder's smoothing (RMA).
    
    First value = SMA of first `period` TR values.
    Subsequent  = (prev_ATR × (period - 1) + current_TR) / period
    
    Returns a Series aligned with the input DataFrame index.
    """
    tr = true_range(df)

    # Wilder's smoothing (equivalent to EMA with alpha = 1/period)
    atr_values = np.full(len(tr), np.nan)

    # Seed with SMA of first `period` values
    first_valid = tr.first_valid_index()
    if first_valid is None:
        return pd.Series(atr_values, index=df.index, name="atr")

    start_idx = df.index.get_loc(first_valid)
    if start_idx + period > len(tr):
        return pd.Series(atr_values, index=df.index, name="atr")

    tr_arr = tr.values
    atr_values[start_idx + period - 1] = np.nanmean(tr_arr[start_idx : start_idx + period])

    for i in range(start_idx + period, len(tr_arr)):
        atr_values[i] = (atr_values[i - 1] * (period - 1) + tr_arr[i]) / period

    return pd.Series(atr_values, index=df.index, name="atr")


# ── EMA ──────────────────────────────────────────────────────


def ema(series: pd.Series, period: int = 50) -> pd.Series:
    """
    Exponential Moving Average.
    
    Uses pandas built-in EMA with `adjust=False` for a recursive EMA
    consistent with most charting platforms (TradingView, Binance).
    """
    return series.ewm(span=period, adjust=False).mean().rename("ema")


# ── Volume Moving Average ───────────────────────────────────


def volume_ma(df: pd.DataFrame, period: int = 20) -> pd.Series:
    """Simple Moving Average of volume."""
    return df["volume"].rolling(window=period).mean().rename("volume_ma")


# ── Helper: Attach all indicators to a DataFrame ────────────


def compute_indicators(
    df: pd.DataFrame,
    atr_period: int = 14,
    ema_period: int = 50,
    volume_ma_period: int = 20,
) -> pd.DataFrame:
    """
    Compute all required indicators and attach them as new columns.
    
    Input DataFrame must have columns: open, high, low, close, volume.
    
    Adds columns:
      - atr       : Average True Range (Wilder's)
      - ema       : EMA of close prices
      - volume_ma : SMA of volume
    
    Returns the same DataFrame with new columns (modifies in place for efficiency).
    """
    df = df.copy()  # Don't mutate caller's data
    df["atr"] = atr(df, period=atr_period)
    df["ema"] = ema(df["close"], period=ema_period)
    df["volume_ma"] = volume_ma(df, period=volume_ma_period)
    return df


# ── Round Number Detection ──────────────────────────────────


def is_near_round_number(price: float, threshold_pct: float = 0.005) -> bool:
    """
    Check if price is within `threshold_pct` (default 0.5%) of a round number.
    
    Round numbers are defined relative to the price magnitude:
      - Price > 10000  → round to 1000  (e.g., 60000, 61000)
      - Price > 1000   → round to 100   (e.g., 3000, 3100)
      - Price > 100    → round to 10    (e.g., 150, 160)
      - Price > 10     → round to 1     (e.g., 50, 51)
      - Price > 1      → round to 0.1   (e.g., 1.0, 1.1)
      - Price <= 1     → round to 0.01  (e.g., 0.50, 0.60)
    """
    if price <= 0:
        return False

    if price > 10000:
        step = 1000
    elif price > 1000:
        step = 100
    elif price > 100:
        step = 10
    elif price > 10:
        step = 1
    elif price > 1:
        step = 0.1
    else:
        step = 0.01

    nearest = round(price / step) * step
    distance_pct = abs(price - nearest) / price

    return distance_pct <= threshold_pct
