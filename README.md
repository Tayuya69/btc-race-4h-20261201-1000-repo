# EMA-Slice cbBTC Scalper with Breakout Sleeve

[![make.fun · btc-race-4h-20261201-1000](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/Tayuya69/btc-race-4h-20261201-1000-repo/rank.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/Tayuya69/btc-race-4h-20261201-1000-repo/reward.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)

Entry for the [make.fun bounty: BTC scalp race on 1-minute bars](https://make.fun/bounty/btc-race-4h-20261201-1000) — a Python 3.13 bot (`main.py`, standard library only) that trades Coinbase Wrapped BTC (cbBTC) against USDC minute by minute on 1-minute on-chain bars, starting with $1,000 of paper money.

## Strategy

The dev window's 1-minute moves average ~7.5 bps against a ~15–26 bps round-trip cost, so frequent full-size trading bleeds fees. This bot instead:

- **Core:** an EMA(5)/EMA(20) trend follower that stays heavily long at all times (90% of equity when the fast EMA is above the slow one, 65% otherwise) to capture the slow upward drift. It moves toward its target in $100 slices, one per bar, keeping each fill's price impact tiny while producing the trade count the race bar needs.
- **Sleeve:** one $100 breakout trade at a time — buys a new 10-bar high, exits on +70 bps take-profit, −45 bps stop-loss, or after 100 bars.

All decisions are a pure function of the closed bars seen so far: no clock, no environment, no randomness. Fills are reconciled from the replay's fill reports, so the core/sleeve split always matches what actually filled.

## Files

- `main.py` — the bot (speaks `agent-fun/bars-replay/v1` via the vendored shim)
- `vendor/makefun_bars.py` — the kit's protocol shim, copied byte-for-byte unchanged
- `LICENSE` — MIT

## Dev-window backtest

Offline replay on the kit's frozen 24h dev window: net PnL ≈ **+$5.80**, **143 trades**, max drawdown ≈ **2.99%** (local `grade-local` result is authoritative).
