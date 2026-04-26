# SnD Scalping Bot — Technical Documentation
> **Market:** Crypto (Binance) | **Timeframe:** 15M | **Strategy:** Supply & Demand Base Candle

---

## Table of Contents

1. [Overview](#1-overview)
2. [Strategy Concept](#2-strategy-concept)
3. [Architecture](#3-architecture)
4. [Layer 1 — Trend Filter](#4-layer-1--trend-filter)
5. [Layer 2 — Zone Detection](#5-layer-2--zone-detection)
6. [Layer 3 — Zone Validation](#6-layer-3--zone-validation)
7. [Layer 4 — Entry Trigger](#7-layer-4--entry-trigger)
8. [Layer 5 — Trade Management](#8-layer-5--trade-management)
9. [Risk Management](#9-risk-management)
10. [Crypto-Specific Rules](#10-crypto-specific-rules)
11. [Bot Configuration Reference](#11-bot-configuration-reference)
12. [Performance Targets](#12-performance-targets)
13. [Build Roadmap](#13-build-roadmap)
14. [Glossary](#14-glossary)

---

## 1. Overview

This bot automates a **Supply and Demand (SnD) scalping strategy** on 15-minute cryptocurrency candles via the Binance API. The core idea is to detect a single "base candle" flanked by strong opposite-direction candles — the origin point of institutional order flow — and trade the re-test of that zone.

### Goals
- Identify high-probability SnD zones on the 15M chart automatically
- Execute disciplined, rule-based entries and exits
- Manage risk strictly at 1–2% per trade
- Target 1–3% daily account growth

### Non-Goals
- This is NOT a high-frequency trading (HFT) bot
- This is NOT a trend-following or indicator-based system
- This does NOT trade news events or random breakouts

---

## 2. Strategy Concept

### The Base Candle Pattern

The fundamental setup is a **single candle sandwiched between two candles of the opposite color**. This candle represents a point of decision — where the market paused briefly before an institutional order was absorbed and price moved sharply away.

```
DEMAND (DBR) pattern:
  [🔴 Bearish] → [⬜ Base] → [🟢 Strong Bullish]
                     ↑
               Zone is drawn here

SUPPLY (RBD) pattern:
  [🟢 Bullish] → [⬜ Base] → [🔴 Strong Bearish]
                     ↑
               Zone is drawn here
```

### Pattern Variants

| Pattern Name | Candle Sequence | Zone Type | Reliability |
|---|---|---|---|
| DBR (Drop-Base-Rally) | 🔴 → ⬜ → 🟢 | Demand | ⭐⭐⭐⭐⭐ |
| RBD (Rally-Base-Drop) | 🟢 → ⬜ → 🔴 | Supply | ⭐⭐⭐⭐⭐ |
| RBR (Rally-Base-Rally) | 🔴 → ⬜ → 🔴 | Demand (continuation) | ⭐⭐⭐ |
| DBD (Drop-Base-Drop) | 🟢 → ⬜ → 🟢 | Supply (continuation) | ⭐⭐⭐ |

### Core Premise

When price returns to this base candle's price range, there is a high probability that remaining unfilled orders will be executed — pushing price away from the zone again. The bot trades this re-test.

---

## 3. Architecture

The bot is structured in 5 sequential layers. Each layer must pass before proceeding to the next.

```
┌────────────────────────────────────────────┐
│         BINANCE OHLCV DATA FEED            │
│              (15M candles)                 │
└────────────────────┬───────────────────────┘
                     │
                     ▼
┌────────────────────────────────────────────┐
│   LAYER 1 — TREND FILTER (4H / 1H)        │
│   Question: What direction should we trade?│
└────────────────────┬───────────────────────┘
                     │  BULLISH / BEARISH / SKIP
                     ▼
┌────────────────────────────────────────────┐
│   LAYER 2 — ZONE DETECTION (15M)          │
│   Question: Is there a valid SnD zone?     │
└────────────────────┬───────────────────────┘
                     │  ZONE COORDINATES + SCORE
                     ▼
┌────────────────────────────────────────────┐
│   LAYER 3 — ZONE VALIDATION               │
│   Question: Is this zone worth trading?    │
└────────────────────┬───────────────────────┘
                     │  PASS / FAIL
                     ▼
┌────────────────────────────────────────────┐
│   LAYER 4 — ENTRY TRIGGER                 │
│   Question: Has price returned + confirmed?│
└────────────────────┬───────────────────────┘
                     │  ENTRY SIGNAL
                     ▼
┌────────────────────────────────────────────┐
│   LAYER 5 — TRADE MANAGEMENT              │
│   SL / TP1 / TP2 / TP3 / Trailing / BE   │
└────────────────────────────────────────────┘
```

---

## 4. Layer 1 — Trend Filter

### Purpose

The 15M timeframe generates many SnD zones. Without a trend filter, the bot would trade both directions indiscriminately — including counter-trend setups with low probability. The trend filter aligns trades with higher timeframe momentum.

### Timeframes Used

| Timeframe | Role |
|---|---|
| 4H | Primary trend direction |
| 1H | Secondary confirmation |

### Trend Definition — Method A (EMA-based, recommended)

```
BULLISH:  Close > EMA50 on 4H  AND  Close > EMA50 on 1H
BEARISH:  Close < EMA50 on 4H  AND  Close < EMA50 on 1H
SIDEWAYS: 4H and 1H disagree   →   SKIP, no trades
```

### Trend Definition — Method B (Structure-based)

```
BULLISH:  Higher Highs + Higher Lows on 4H chart
BEARISH:  Lower Highs + Lower Lows on 4H chart
SIDEWAYS: No clear structure → SKIP
```

### Trading Rules Based on Trend

```
Trend = BULLISH  →  Trade DEMAND zones only (BUY orders)
Trend = BEARISH  →  Trade SUPPLY zones only (SELL orders)
Trend = SIDEWAYS →  No trades, standby mode
```

> **Note:** Using both Method A and Method B as confirmation (both must agree) increases selectivity and reduces false signals at the cost of fewer setups.

---

## 5. Layer 2 — Zone Detection

### Algorithm — Demand Zone (DBR/RBR)

```
Inputs:
  candle[i-1]  =  previous candle
  candle[i]    =  current candidate (base candle)
  candle[i+1]  =  next candle (departure candle)

Conditions:
  1. candle[i-1].close < candle[i-1].open       // bearish
  2. candle[i+1].close > candle[i+1].open       // bullish
  3. candle[i+1].body  > 1.5 × ATR(14)          // strong impulse
  4. candle[i].body    < 0.8 × ATR(14)          // base is relatively small

Output:
  zone.top    = candle[i].high
  zone.bottom = candle[i].low
  zone.type   = "DEMAND"
  zone.origin = candle[i].timestamp
```

### Algorithm — Supply Zone (RBD/DBD)

```
Conditions:
  1. candle[i-1].close > candle[i-1].open       // bullish
  2. candle[i+1].close < candle[i+1].open       // bearish
  3. candle[i+1].body  > 1.5 × ATR(14)          // strong impulse
  4. candle[i].body    < 0.8 × ATR(14)          // base is relatively small

Output:
  zone.top    = candle[i].high
  zone.bottom = candle[i].low
  zone.type   = "SUPPLY"
  zone.origin = candle[i].timestamp
```

### Zone Quality Score

Each detected zone receives a score. Only zones scoring **≥ 3 points** proceed to Layer 3.

| Condition | Points |
|---|---|
| Impulse candle body > 2× ATR | +2 |
| Zone is FRESH (never retested) | +2 |
| Zone aligns with 1H or 4H zone | +1 |
| Zone near round number / key level | +1 |
| 2–3 consecutive impulse candles after base | +1 |
| Zone tested once already | -2 |
| Zone tested twice or more | **INVALIDATE** |

### Zone Lifespan

```
A zone remains ACTIVE until one of:
  - Price closes beyond the zone (demand: close < zone.bottom)
  - Zone has been tested 2 times
  - Zone is older than 48 hours (stale zone)
```

---

## 6. Layer 3 — Zone Validation

### Valid Zone Checklist

All conditions must be TRUE:

```
✅  Departure: price left the zone within 3 candles after base
✅  Zone width: (zone.top - zone.bottom) ≤ 1.5 × ATR(14)
✅  Price has NOT closed inside the zone before this re-test
✅  Zone does NOT overlap with another active zone
✅  Zone was NOT formed during a detected volume anomaly (news spike)
✅  Current time is within active trading hours (08:00–22:00 UTC)
```

### Invalid Zone — Skip Conditions

```
❌  Zone wider than 2× ATR (too wide / sloppy)
❌  Multiple overlapping zones at same level (congestion)
❌  Zone formed on a volume spike > 3× 20-period average
❌  Zone already tested 2+ times
❌  Price action inside zone is choppy (3+ doji candles within zone)
```

---

## 7. Layer 4 — Entry Trigger

### Why We Wait for Confirmation

Price entering a zone does NOT guarantee a bounce. In crypto, stop hunts (fake breakouts below zone lows) are common. A confirmation signal inside the zone proves rejection is happening before we commit capital.

### Trigger Signal A — Bullish/Bearish Engulfing

```
Demand zone scenario:
  1. Price enters zone.top → zone.bottom range
  2. A bearish candle forms inside zone (testing supply)
  3. Next candle is bullish AND its body engulfs previous candle
  → ENTRY: market/limit buy at engulfing candle close

Supply zone scenario:
  Reverse of above (bearish engulfing after bullish probe)
```

### Trigger Signal B — Pin Bar / Rejection Wick

```
Demand zone scenario:
  1. Price wicks BELOW zone.bottom
  2. Candle CLOSES back above zone.bottom
  3. Lower wick is at least 2× the candle body size
  → ENTRY: buy at close of pin bar candle

Supply zone scenario:
  Upper wick above zone.top, closes back below zone.top
```

### Trigger Signal C — Inside Bar Breakout

```
  1. Price enters zone, consolidates
  2. An inside bar forms (high/low within previous candle range)
  3. Price breaks above inside bar high (demand) or below low (supply)
  → ENTRY: limit order at breakout level
```

### Trigger Signal D — Volume Absorption

```
  1. Price enters zone
  2. Volume on next candle > 2× 20-period average
  3. Price does NOT move significantly despite high volume
     (indicates absorption — large players filling orders)
  → ENTRY: market buy/sell at candle close
```

### Signal Priority for 15M Crypto

```
Priority 1:  Signal A (Engulfing)    — most frequent, reliable
Priority 2:  Signal B (Pin Bar)      — high accuracy, great RR
Priority 3:  Signal D (Volume)       — use as confluence, not alone
Priority 4:  Signal C (Inside Bar)   — valid but slower confirmation
```

> **Rule:** If multiple signals appear simultaneously, this is the highest conviction entry. Consider sizing up (within risk rules).

---

## 8. Layer 5 — Trade Management

### Entry Execution

```
Entry Type:   Limit order (preferred) or market order at signal close
Slippage Buffer:  +0.05% on limit price for faster fills
```

### Stop Loss Placement

```
Demand zone:
  SL = zone.bottom - (0.5 × ATR)
  Reason: buffer below zone protects against stop hunts

Supply zone:
  SL = zone.top + (0.5 × ATR)
```

### Take Profit — 3-Target System

```
TP1 = Entry + (1.0 × risk distance)   →  close 40% of position
TP2 = Entry + (2.0 × risk distance)   →  close 40% of position
TP3 = Next major structure / zone      →  trail remaining 20%
```

### Breakeven Rule

```
When TP1 is hit:
  → Move SL to entry price (breakeven)
  → Trade is now risk-free
```

### Trailing Stop (TP3 portion)

```
Trail method:  Move SL to previous 15M candle low (demand)
               or previous 15M candle high (supply)
               after each candle closes in profit
```

### Trade Lifecycle Example — Demand Zone

```
Zone detected:      zone.top = 100.00  |  zone.bottom = 99.50
Entry signal:       Engulfing candle at 99.80
Entry price:        99.85 (limit)
Stop loss:          99.30 (zone.bottom - 0.5 ATR, assuming ATR = 0.40)
Risk distance:      0.55

TP1 = 99.85 + 0.55 = 100.40  → close 40% position
TP2 = 99.85 + 1.10 = 100.95  → close 40% position
TP3 = next supply zone        → trail 20% position

On TP1 hit:
  → SL moved to 99.85 (breakeven)
```

---

## 9. Risk Management

### Position Sizing Formula

```
Risk per trade    =  Account balance × Risk %
                  =  $10,000 × 0.01  =  $100

Position size     =  Risk per trade / (Entry price - SL price)
                  =  $100 / $0.55
                  =  181.8 units
```

### Hard Rules

```
1.  MAX risk per trade:       1–2% of account
2.  MAX concurrent trades:    3 (to avoid overexposure)
3.  MAX daily loss limit:     5% of account → bot shuts down for the day
4.  No revenge trades:        After 3 consecutive losses → pause 2 hours
5.  No averaging down:        Never add to a losing position
6.  No moving SL against trade: SL only moves to breakeven or profit
```

### Daily Loss Circuit Breaker

```
If daily_pnl <= -5%:
  → Cancel all open orders
  → Close all positions
  → Set bot status = SUSPENDED
  → Resume next calendar day (00:00 UTC)
```

---

## 10. Crypto-Specific Rules

### 1. Stop Hunt Protection

Crypto markets frequently dip below obvious support levels to trigger retail stop losses before reversing. This is why the SL has a 0.5× ATR buffer below the zone, and why we wait for confirmation signals rather than entering blindly at zone touch.

### 2. Trading Hours Filter

```
ACTIVE hours:    08:00 – 22:00 UTC
INACTIVE hours:  22:00 – 08:00 UTC  →  no new entries
Reason:          Low Asian session liquidity on altcoins increases 
                 fake outs and erratic price action
```

### 3. News/Event Pause

```
Halt new entries:  30 minutes BEFORE and AFTER:
  - US CPI, FOMC meetings
  - Major crypto events (exchange listings, protocol upgrades)
  - Fed Chair speeches

Source for schedule: economic calendar API or manual config file
```

### 4. Funding Rate Check (Futures only)

```
If trading perpetual futures:
  - Check funding rate every 8 hours
  - If funding rate < -0.05%  →  avoid LONG entries (bearish pressure)
  - If funding rate > +0.05%  →  avoid SHORT entries (bullish pressure)
  - Extreme funding (< -0.1% or > +0.1%)  →  pause all trades
```

### 5. Order Type Rules

```
ALWAYS use LIMIT orders for entry    →  avoid slippage
ALWAYS use LIMIT orders for TP       →  ensure price execution
ALWAYS use STOP-MARKET for SL        →  guarantee exit in fast moves
```

---

## 11. Bot Configuration Reference

```yaml
# config.yaml

bot:
  mode: "paper"                      # paper | live
  log_level: "INFO"

exchange:
  name: "binance"
  market_type: "spot"                # spot | futures
  pairs:
    - "BTCUSDT"
    - "ETHUSDT"
    - "SOLUSDT"

timeframes:
  primary: "15m"
  trend_high: "4h"
  trend_mid: "1h"

indicators:
  atr_period: 14
  ema_period: 50
  volume_ma_period: 20

zone_detection:
  impulse_atr_multiplier: 1.5        # departure candle strength
  base_atr_multiplier: 0.8           # max base candle size
  min_quality_score: 3               # minimum zone score to activate
  max_zone_age_hours: 48             # invalidate stale zones
  max_zone_width_atr: 1.5            # max zone width relative to ATR

entry:
  confirmation_signals:
    - "engulfing"
    - "pin_bar"
    - "volume_absorption"
  limit_buffer_pct: 0.0005           # 0.05% buffer on limit orders

risk:
  risk_per_trade_pct: 0.01           # 1% per trade
  max_concurrent_trades: 3
  daily_loss_limit_pct: 0.05         # 5% daily circuit breaker
  sl_atr_buffer: 0.5                 # ATR units below zone for SL

trade_management:
  tp1_rr: 1.0                        # 1:1 — close 40%
  tp2_rr: 2.0                        # 1:2 — close 40%
  tp3_type: "trailing"               # trail remaining 20%
  breakeven_on_tp1: true

filters:
  trading_hours_utc:
    start: "08:00"
    end: "22:00"
  pause_on_news: true
  check_funding_rate: false          # set true for futures
  funding_rate_threshold: 0.0005
```

---

## 12. Performance Targets

| Metric | Target | Notes |
|---|---|---|
| Win Rate | 45–55% | Lower is fine with good RR |
| Average RR | 1:2 minimum | Makes strategy profitable below 50% WR |
| Trades per day | 3–8 | 15M on major pairs generates enough setups |
| Daily target | 1–3% account | Conservative, compounding over time |
| Max drawdown | < 15% | Circuit breaker prevents worse |
| Sharpe Ratio | > 1.5 | Target after 3 months live data |

### Break-Even Win Rate Calculation

```
Min win rate = 1 / (1 + RR)

At 1:2 RR:  1 / (1 + 2) = 33.3%  →  profitable above 33% win rate
At 1:1 RR:  1 / (1 + 1) = 50.0%  →  must win more than half
```

---

## 13. Build Roadmap

```
Phase 1 — Zone Detector
  ├── Fetch OHLCV data from Binance API
  ├── Calculate ATR(14), EMA(50), Volume MA(20)
  ├── Scan for base candle patterns (DBR, RBD, RBR, DBD)
  ├── Score each detected zone
  └── Output: list of active zones with metadata

Phase 2 — Backtester
  ├── Feed historical 15M OHLCV data
  ├── Run zone detector on historical candles
  ├── Simulate entries, SL, TP hits
  ├── Calculate win rate, RR, drawdown, Sharpe
  └── Output: performance report + equity curve

Phase 3 — Entry Engine
  ├── Monitor price vs. active zones in real-time
  ├── Detect confirmation signals (engulfing, pin bar, etc.)
  ├── Apply trend filter before any entry
  └── Output: entry signal with direction, size, SL, TP levels

Phase 4 — Risk Module
  ├── Calculate position size from account balance + risk %
  ├── Track daily P&L and enforce circuit breaker
  ├── Manage concurrent trade limit
  └── Handle breakeven and trailing logic

Phase 5 — Binance Integration
  ├── Connect via python-binance or ccxt library
  ├── Place limit entry orders
  ├── Place SL (stop-market) and TP (limit) orders via OCO
  ├── Monitor fills and update trade state
  └── Paper trade for minimum 2 weeks before live

Phase 6 — Monitoring Dashboard
  ├── Real-time zone visualization
  ├── Open trade tracker
  ├── Daily P&L chart
  └── Alert system (Telegram / Discord webhook)
```

### Recommended Tech Stack

| Component | Tool |
|---|---|
| Language | Python 3.11+ |
| Exchange library | `ccxt` or `python-binance` |
| Data handling | `pandas`, `numpy` |
| Backtesting | `backtesting.py` or custom engine |
| Scheduling | `APScheduler` |
| Database | `SQLite` (local) or `PostgreSQL` (production) |
| Notifications | Telegram Bot API |
| Dashboard | `Streamlit` (quick) or `FastAPI` + frontend |

---

## 14. Glossary

| Term | Definition |
|---|---|
| **SnD** | Supply and Demand — a trading methodology based on institutional order flow |
| **Base Candle** | The single candle flanked by opposite-direction candles that defines the zone |
| **DBR** | Drop-Base-Rally — bearish candle, base, then strong bullish departure |
| **RBD** | Rally-Base-Drop — bullish candle, base, then strong bearish departure |
| **ATR** | Average True Range — measures average candle volatility over N periods |
| **EMA** | Exponential Moving Average — trend-smoothing indicator |
| **Fresh Zone** | A zone that has never been retested since formation |
| **Impulse Candle** | A strong directional candle departing from the zone |
| **Engulfing** | A candle whose body fully contains the previous candle's body |
| **Pin Bar** | A candle with a long wick and small body, signaling rejection |
| **OCO Order** | One-Cancels-the-Other — linked SL + TP orders on Binance |
| **RR** | Risk-to-Reward ratio (e.g., 1:2 means risking 1 to gain 2) |
| **Breakeven** | Moving SL to entry price so the trade cannot lose |
| **Funding Rate** | Periodic fee in perpetual futures that reflects market sentiment |
| **Stop Hunt** | Deliberate price move by large players to trigger retail stop losses |
| **Circuit Breaker** | Automatic bot shutdown when daily loss limit is reached |

---

*Document version: 1.0.0 | Strategy: SnD Scalping | Market: Crypto 15M*
