"""cbBTC 1-minute scalp bot for make.fun btc-race-4h-20261201-1000.

Strategy (designed from the kit's 24h dev window: BTC drifts up slowly,
1-minute moves average ~7.5 bps against a ~15-26 bps round-trip cost, so
frequent full-size trading bleeds fees; the edge is staying long through
the drift while churning small slices on trend flips):

- CORE: an EMA(5)/EMA(20) trend follower that holds a large fraction of
  equity in cbBTC at all times (90% when the fast EMA is above the slow
  one, 65% otherwise), so it captures the slow upward drift instead of
  sitting in cash. It moves toward its target in $100 slices, one per
  bar, which keeps each fill's price impact tiny and produces the trade
  count the race bar needs without paying full-size impact.
- SLEEVE: one $100 breakout trade at a time. It buys when the close makes
  a new 10-bar high and sells on +70 bps take-profit, -45 bps stop-loss,
  or after 100 bars. If the sleeve's exit sale would fall under the $100
  minimum notional, base quantity is topped up into the same sale.

All decisions are a pure function of the closed bars seen so far: no
clock, no environment, no randomness. Fills are reconciled from the
batch's fill reports, so the base/sleeve split always matches what the
replay actually filled.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"

# --- tuned parameters (from offline backtests on the kit's dev window) ---
# Revised after the first passing grade-local (+$8.14, 154 trades, 2.93%
# max DD): the core targets were raised a little (90% -> 92% uptrend,
# 65% -> 68% otherwise) because the grade showed the bot profiting most
# while heavily long through the window's rising legs, while the
# $100-slice execution kept drawdown low; the extra 2-3 points of
# exposure should add drift capture at a similar trade count.
FAST_N = 5            # fast EMA length (bars)
SLOW_N = 20           # slow EMA length (bars)
HI_BPS = 9200         # core target when fast EMA > slow EMA: 92% of equity
LO_BPS = 6800         # core target otherwise: 68% of equity
SLICE_USD = 100       # core moves toward target in slices of this size
SLEEVE_USD = 100      # breakout sleeve size
LOOKBACK = 10         # new-high lookback for the sleeve entry
TP_BPS = 70           # sleeve take-profit, bps above its fill price
SL_BPS = 45           # sleeve stop-loss, bps below its fill price
MAX_HOLD = 100        # sleeve max holding time, bars
MAX_SLIPPAGE_BPS = 300  # per-order slippage bound vs the latest close
SELL_GAP_USD = 105    # only trim the core when the excess is at least this


class Bot:
    def __init__(self, state):
        hello = state.hello
        sym = hello["symbols"][0]
        self.price_scale = sym["price_scale"]
        self.qty_scale = sym["qty_scale"]
        self.quote_scale = hello["capital"]["quote_scale"]
        self.unit = 10 ** self.quote_scale  # quote units per 1 USDC
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.slice_units = SLICE_USD * self.unit
        self.sleeve_units = SLEEVE_USD * self.unit
        self.sell_gap_units = SELL_GAP_USD * self.unit

        self.closes = []        # int closes, latest last
        self.ema_fast = None    # float EMA of closes
        self.ema_slow = None
        self.base_qty = 0       # int qty units held as the core position
        self.sleeve = None      # {"qty": int, "entry": int, "bar": int} or None
        self.pending = None     # order sent last bar, awaiting its fill
        self.counter = 0        # client-id counter

    # -- helpers ---------------------------------------------------------
    def _cid(self, kind):
        self.counter += 1
        return "%s%d" % (kind, self.counter)

    def _qty_for_value(self, value_units, price):
        """Qty units worth value_units at int price (truncated)."""
        num = value_units * 10 ** (self.qty_scale + self.price_scale)
        den = price * self.unit
        return num // den if den > 0 else 0

    def _reconcile(self, state, batch):
        """Fold the fills of the pending order into base/sleeve holdings."""
        if self.pending is None:
            return
        for fill in batch.get("fills", []):
            if fill.get("client_id") != self.pending["client_id"]:
                continue
            if fill.get("status") != "filled":
                # rejected: nothing changed; drop the pending order.
                self.pending = None
                return
            qty = int(fill["qty"])
            price = int(fill["price"])
            kind = self.pending["kind"]
            side = self.pending["side"]
            if side == "buy":
                if kind == "sleeve":
                    self.sleeve = {"qty": qty, "entry": price, "bar": state.seq}
                else:
                    self.base_qty += qty
            else:
                if kind == "sleeve":
                    if self.sleeve is not None:
                        take = min(qty, self.sleeve["qty"])
                        self.sleeve["qty"] -= take
                        if self.sleeve["qty"] <= 0:
                            self.sleeve = None
                        self.base_qty -= qty - take
                else:
                    self.base_qty -= qty
            self.pending = None
            return
        # No fill report for the pending order yet; keep waiting one more
        # batch. (The protocol reports every order's fill in the next batch,
        # so this is only a safety net for a missing report.)
        if state.seq > self.pending["seq"] + 1:
            self.pending = None

    def _buy(self, kind, notional_units):
        cid = self._cid("b" if kind == "base" else "s")
        self.pending = {
            "client_id": cid, "kind": kind, "side": "buy",
            "seq": self._seq, "notional": notional_units,
        }
        return {
            "side": "buy", "client_id": cid, "symbol": SYMBOL,
            "notional_quote_units": notional_units,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    def _sell(self, kind, qty_units):
        cid = self._cid("x" if kind == "base" else "y")
        self.pending = {
            "client_id": cid, "kind": kind, "side": "sell",
            "seq": self._seq, "qty": qty_units,
        }
        return {
            "side": "sell", "client_id": cid, "symbol": SYMBOL,
            "qty": qty_units,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    # -- main decision ---------------------------------------------------
    def on_batch(self, state, batch):
        self._seq = state.seq
        # Reconcile fills first: a batch with no CBBTC bar can still carry
        # the fill of the order decided on the previous bar.
        self._reconcile(state, batch)
        bar = state.latest.get(SYMBOL)
        if bar is None:
            return []
        close = int(bar["c"])
        self.closes.append(close)
        if self.ema_fast is None:
            self.ema_fast = float(close)
            self.ema_slow = float(close)
        else:
            self.ema_fast += (close - self.ema_fast) * 2.0 / (FAST_N + 1)
            self.ema_slow += (close - self.ema_slow) * 2.0 / (SLOW_N + 1)

        if state.warming_up:
            return []
        if len(self.closes) < SLOW_N + 2:
            return []

        up = self.ema_fast > self.ema_slow
        equity = state.equity
        cash = state.cash

        # 1) Sleeve exit: take-profit, stop-loss, or max holding time.
        if self.sleeve is not None:
            entry = self.sleeve["entry"]
            ret_bps = (close - entry) * 10000 // entry if entry > 0 else 0
            age = state.seq - self.sleeve["bar"]
            if ret_bps >= TP_BPS or ret_bps <= -SL_BPS or age >= MAX_HOLD:
                qty = self.sleeve["qty"]
                value = state.value(SYMBOL, qty, close)
                total_qty = state.positions.get(SYMBOL)
                total = total_qty.qty if total_qty is not None else 0
                if value < self.min_notional and qty < total and self.base_qty > 0:
                    # Top the sale up with core quantity so the fill clears
                    # the minimum notional instead of being rejected.
                    need = self.min_notional + self.unit - value
                    extra = self._qty_for_value(need, close)
                    extra = min(extra, self.base_qty)
                    qty += extra
                if qty > 0:
                    return [self._sell("sleeve", qty)]

        # 2) Core: move the core position toward its trend target in
        # $100 slices, one order per bar.
        target_bps = HI_BPS if up else LO_BPS
        target = equity * target_bps // 10000
        base_value = state.value(SYMBOL, self.base_qty, close)
        if base_value < target - self.min_notional:
            amount = min(self.slice_units, target - base_value, cash)
            amount = min(amount, state.weight_room(SYMBOL))
            if amount >= self.min_notional:
                return [self._buy("base", amount)]
        elif base_value > target + self.sell_gap_units:
            excess = base_value - target
            qty = min(self.base_qty, self._qty_for_value(excess, close))
            value = state.value(SYMBOL, qty, close)
            total_qty = state.positions.get(SYMBOL)
            total = total_qty.qty if total_qty is not None else 0
            if value >= self.min_notional + self.unit:
                return [self._sell("base", qty)]
            if qty == self.base_qty and self.sleeve is None and qty == total and qty > 0:
                # Selling the whole position always clears the minimum.
                return [self._sell("base", qty)]

        # 3) Sleeve entry: a new 10-bar high, one $100 sleeve at a time.
        if self.sleeve is None and cash >= self.sleeve_units:
            if len(self.closes) >= LOOKBACK + 2:
                if close > max(self.closes[-LOOKBACK - 1:-1]):
                    room = state.weight_room(SYMBOL)
                    if room >= self.sleeve_units:
                        return [self._buy("sleeve", self.sleeve_units)]
        return []


def main():
    bot = [None]

    def on_hello(state):
        bot[0] = Bot(state)

    def on_batch(state, batch):
        return bot[0].on_batch(state, batch)

    makefun_bars.run(on_batch, on_hello=on_hello)


if __name__ == "__main__":
    main()
