"""Fresh Echo v2 -- BTC 24h trend-dip bot for btc-race-24h-20261201-1800.

Long-only, one symbol (CBBTC, Coinbase Wrapped BTC vs USDC). The bot buys
$105 lots on a dip inside an uptrend, and sells the whole position on
take-profit, stop-loss, a trend reversal, or a time exit. Fewer, bigger
trades than a scalper: every round trip pays about 26 bps in fees, slippage
and price impact, so a trade has to catch a move larger than that.

Entry: close at least DIP_BPS below the trailing 13-bar mean, on an uptick,
while the 60-bar mean is above the 120-bar mean (uptrend). Buys are spaced
at least BUY_COOLDOWN bars apart, at most MAX_LOTS lots.

Exits (sell everything): a wide +300 bps take-profit on the position's cost,
a −200 bps stop-loss, a trailing stop (the close falling 150 bps below the
highest close since entry, which locks in a run before a pullback gives it
back), a confirmed trend reversal (60-bar mean below the 120-bar mean for 5
bars running), or a 300-bar time exit.

Drought fallbacks: if the bot has not traded at all yet, the entry is
relaxed in layers as the window runs out, so it never finishes with zero
trades (zero trades fails the dev gate, which needs net PnL above $0).

Deterministic: integer arithmetic only, no clock, no randomness, no
network, no environment reads. Two runs on the same bars give the same
orders. One bad bar cannot kill the run: the batch handler is wrapped so
any unexpected error answers with no orders.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

SYMBOL = "CBBTC"
USDC = 1_000_000  # quote units per USDC (capital quote_scale is 6)

# --- strategy parameters -------------------------------------------------
LOT_NOTIONAL = 105 * USDC      # $105 per lot
MAX_LOTS = 9                   # at most $945 deployed, $55 cash buffer
BUY_COOLDOWN = 5               # bars between buys
DIP_BPS = 8                    # buy when close is >= 8 bps below 13-bar mean
MEAN_FAST = 13                 # dip reference window
MEAN_MID = 60                  # trend filter, fast leg
MEAN_SLOW = 120                # trend filter, slow leg
TP_BPS = 300                   # take profit on position cost (wide: let winners run)
SL_BPS = -200                  # stop loss on position cost
TRAIL_BPS = 150                # trailing stop: sell if close falls this far below the peak since entry
REVERSAL_CONFIRM_BARS = 5      # bars the 60/120 cross must persist before it exits
TIME_EXIT_BARS = 300           # longest hold, in bars
REVERSAL_MIN_HOLD = 5          # bars before the trend-reversal exit may fire
MAX_SLIPPAGE_BPS = 100         # 1% slippage allowance; 1-minute moves rarely reach it
# Drought fallbacks (no trade yet): (first bar, dip bps, uptick required).
FALLBACKS = ((360, 5, True), (720, 3, False), (1080, 0, False))


class Bot:
    """Keeps the close history and the open-position bookkeeping."""

    def __init__(self):
        self.closes = []          # close prices, raw integer units, oldest first
        self.n_lots = 0           # lots bought into the current position
        self.entry_seq = None     # seq of the first buy of the current position
        self.buys_total = 0       # buys sent over the whole run
        self.last_buy_seq = -10**9
        self.peak = None          # highest close since entry (trailing-stop anchor)
        self.reversal_bars = 0    # consecutive bars with 60-bar mean below 120-bar mean

    def mean(self, n):
        """Integer mean of the last n closes, or None when too few bars."""
        if len(self.closes) < n:
            return None
        return sum(self.closes[-n:]) // n

    def entry_params(self, seq):
        """(dip bps, uptick required) for this bar, with drought fallbacks."""
        dip = DIP_BPS
        need_uptick = True
        if self.buys_total == 0:
            for first_bar, fb_dip, fb_uptick in FALLBACKS:
                if seq >= first_bar:
                    dip, need_uptick = fb_dip, fb_uptick
        return dip, need_uptick

    def reconcile(self, state):
        """Keep lot bookkeeping consistent with the real position.

        A buy fills at the next bar's open; a sell can be rejected. If the
        harness holds a position we forgot (or we remember one it sold),
        rebuild the count from the position's value.
        """
        pos = state.positions.get(SYMBOL)
        if pos is None or pos.qty == 0:
            self.n_lots = 0
            self.entry_seq = None
            self.peak = None
            self.reversal_bars = 0
            return pos
        if self.n_lots == 0:
            held = state.value(SYMBOL, pos.qty)
            self.n_lots = max(1, held // LOT_NOTIONAL)
            if self.entry_seq is None:
                self.entry_seq = state.seq
        return pos

    def should_buy(self, state):
        """Entry decision on the current bar. Returns True when a lot may be bought."""
        if len(self.closes) < MEAN_SLOW:
            return False
        if self.n_lots >= MAX_LOTS:
            return False
        if state.seq - self.last_buy_seq < BUY_COOLDOWN:
            return False
        mean_fast = self.mean(MEAN_FAST)
        mean_mid = self.mean(MEAN_MID)
        mean_slow = self.mean(MEAN_SLOW)
        if mean_fast is None or mean_mid is None or mean_slow is None:
            return False
        if mean_mid <= mean_slow:
            return False  # no uptrend, no dip-buying
        close = self.closes[-1]
        dip_bps, need_uptick = self.entry_params(state.seq)
        dip = (mean_fast - close) * 10_000 // mean_fast
        if dip < dip_bps:
            return False
        if need_uptick and len(self.closes) >= 2 and close <= self.closes[-2]:
            return False
        return True

    def exit_reason(self, state, pos):
        """Why the whole position should be sold now, or None to keep holding."""
        if pos is None or pos.qty == 0:
            return None
        if self.entry_seq is None:
            return None
        held = state.value(SYMBOL, pos.qty)
        if pos.cost <= 0:
            return None
        pnl_bps = (held - pos.cost) * 10_000 // pos.cost
        if pnl_bps <= SL_BPS:
            return "stop-loss"
        if pnl_bps >= TP_BPS:
            return "take-profit"
        held_bars = state.seq - self.entry_seq
        if held_bars >= TIME_EXIT_BARS:
            return "time-exit"
        # Trailing stop: the close has fallen TRAIL_BPS below the peak since entry.
        # This is the fast exit that locks in a run; it reacts to price, not to
        # lagging means, so it sells before a pullback gives the profit back.
        close = self.closes[-1]
        if self.peak is not None and close * 10_000 <= self.peak * (10_000 - TRAIL_BPS):
            return "trailing-stop"
        if held_bars >= REVERSAL_MIN_HOLD:
            mean_mid = self.mean(MEAN_MID)
            mean_slow = self.mean(MEAN_SLOW)
            if mean_mid is not None and mean_slow is not None and mean_mid < mean_slow:
                if self.reversal_bars >= REVERSAL_CONFIRM_BARS:
                    return "trend-reversal"
        return None

    def on_batch(self, state, batch):
        """One reply per batch. Never raises: any surprise answers with no orders."""
        try:
            return self._on_batch(state, batch)
        except Exception as exc:  # noqa: BLE001 - a crash fails the whole run
            print(f"bot error at seq {state.seq}: {exc!r}", file=sys.stderr)
            return []

    def _on_batch(self, state, batch):
        if state.warming_up:
            bar = self._bar(batch)
            if bar is not None:
                self.closes.append(int(bar["c"]))
            return []
        bar = self._bar(batch)
        if bar is None:
            return []  # minute with no bar: no new price, no trade
        self.closes.append(int(bar["c"]))
        pos = self.reconcile(state)

        # Track the trailing-stop anchor and the reversal confirmation while holding.
        if pos is not None and pos.qty > 0:
            close = self.closes[-1]
            if self.peak is None or close > self.peak:
                self.peak = close
            mean_mid = self.mean(MEAN_MID)
            mean_slow = self.mean(MEAN_SLOW)
            if mean_mid is not None and mean_slow is not None and mean_mid < mean_slow:
                self.reversal_bars += 1
            else:
                self.reversal_bars = 0

        # Exits first: a position that must go is sold whole, never added to.
        reason = self.exit_reason(state, pos)
        if reason is not None:
            print(f"seq {state.seq}: exit {reason} qty {pos.qty}", file=sys.stderr)
            self.n_lots = 0
            self.entry_seq = None
            self.peak = None
            self.reversal_bars = 0
            return [{
                "side": "sell",
                "symbol": SYMBOL,
                "qty": pos.qty,
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            }]

        # Entry: one lot per decision, spaced out, capped.
        if self.should_buy(state):
            spend = LOT_NOTIONAL
            if spend > state.cash - USDC:
                spend = state.cash - USDC
            room = state.weight_room(SYMBOL)
            if spend > room:
                spend = room
            if spend < USDC:
                return []
            self.n_lots += 1
            self.buys_total += 1
            self.last_buy_seq = state.seq
            if self.entry_seq is None:
                self.entry_seq = state.seq
            print(f"seq {state.seq}: buy lot {self.n_lots} spend {spend}", file=sys.stderr)
            return [{
                "side": "buy",
                "symbol": SYMBOL,
                "notional_quote_units": spend,
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            }]
        return []

    @staticmethod
    def _bar(batch):
        """This batch's CBBTC bar, or None when the minute has none."""
        for bar in batch.get("bars", []):
            if bar.get("symbol") == SYMBOL:
                return bar
        return None


BOT = Bot()


def on_batch(state, batch):
    return BOT.on_batch(state, batch)


makefun_bars.run(on_batch)
