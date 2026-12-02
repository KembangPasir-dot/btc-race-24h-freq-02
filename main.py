"""Fresh Echo v2 -- BTC 24h trend-dip bot for btc-race-24h-20261201-1800.

Long-only, one symbol (CBBTC, Coinbase Wrapped BTC vs USDC). The bot buys
$105 lots on a dip inside an uptrend and sells each lot on its own
take-profit, stop-loss, or time exit. Lots are tracked individually from
the fills the harness reports, so early lots take profit first while later
lots stay in the trend: a ladder, not an all-or-nothing exit. A full round
trip pays about 26 bps in fees, slippage and price impact, so each lot's
take-profit sits above that.

Entry: close at least DIP_BPS below the trailing 13-bar mean, on an
uptick, while the 60-bar mean is above the 120-bar mean (uptrend). Buys
are spaced at least BUY_COOLDOWN bars apart, at most MAX_LOTS lots.

Per-lot exits: take-profit TP_BASE_BPS + TP_STEP_BPS * lot number (the
first lot sells first, later lots ride further), stop-loss SL_BPS, or a
time exit after TIME_EXIT_BARS bars.

Disaster brake: if a strong, confirmed downtrend sets in (60-bar mean well
below the 120-bar mean, close below the 60-bar mean, for
REVERSAL_CONFIRM_BARS bars), every remaining lot is sold at once. This is
a brake for a real trend turn, not a routine exit: a bare mean cross
whipsaws in chop and must not exit alone.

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
BUY_COOLDOWN = 3               # bars between buys
DIP_BPS = 8                    # buy when close is >= 8 bps below 13-bar mean
MEAN_FAST = 13                 # dip reference window
MEAN_MID = 60                  # trend filter, fast leg
MEAN_SLOW = 120                # trend filter, slow leg
TP_BASE_BPS = 50               # first lot's take-profit; later lots add TP_STEP_BPS each
TP_STEP_BPS = 10
SL_BPS = -200                  # stop loss, per lot
TIME_EXIT_BARS = 300           # longest hold per lot, in bars
REVERSAL_GAP_BPS = 20          # brake: 60-bar mean must sit this far below the 120-bar mean
REVERSAL_CONFIRM_BARS = 10     # ...and stay there this many bars, close below the 60-bar mean
REVERSAL_MIN_HOLD = 5          # bars before the brake may fire
MAX_SLIPPAGE_BPS = 100         # 1% slippage allowance; 1-minute moves rarely reach it
# Drought fallbacks (no trade yet): (first bar, dip bps, uptick required).
FALLBACKS = ((360, 5, True), (720, 3, False), (1080, 0, False))


class Lot:
    """One filled buy: its quantity, fill price, cost, and age."""

    __slots__ = ("lot_id", "lot_no", "qty", "entry_price", "entry_seq", "cost")

    def __init__(self, lot_id, lot_no, qty, entry_price, entry_seq, cost):
        self.lot_id = lot_id
        self.lot_no = lot_no
        self.qty = qty
        self.entry_price = entry_price
        self.entry_seq = entry_seq
        self.cost = cost

    def pnl_bps(self, state):
        """This lot's unrealised PnL in bps at the latest close."""
        if self.cost <= 0:
            return 0
        value = state.value(SYMBOL, self.qty)
        return (value - self.cost) * 10_000 // self.cost


class Bot:
    """Keeps the close history and the open lots, tracked from fills."""

    def __init__(self):
        self.closes = []          # close prices, raw integer units, oldest first
        self.lots = []            # open lots, in buy order
        self.pending_sells = {}   # client_id -> lot, for sells awaiting their fill
        self.buys_total = 0       # buys sent over the whole run
        self.last_buy_seq = -10**9
        self.lot_counter = 0      # lot numbers within the current position
        self.next_lot_id = 1
        self.reversal_bars = 0    # consecutive bars with a strong, confirmed downtrend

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

    def process_fills(self, batch):
        """Fold this batch's fills into the lot book."""
        for fill in batch.get("fills", []):
            if fill.get("symbol") != SYMBOL:
                continue
            cid = fill.get("client_id")
            if fill.get("status") != "filled":
                # A rejected sell leaves its lot open.
                if fill.get("side") == "sell":
                    self.pending_sells.pop(cid, None)
                continue
            if fill.get("side") == "buy":
                self.lot_counter += 1
                lot = Lot(
                    lot_id=self.next_lot_id,
                    lot_no=self.lot_counter,
                    qty=int(fill["qty"]),
                    entry_price=int(fill["price"]),
                    entry_seq=int(fill["decided_bar"]),
                    cost=int(fill["notional_quote_units"]) + int(fill["fee_quote_units"]),
                )
                self.next_lot_id += 1
                self.lots.append(lot)
            elif fill.get("side") == "sell":
                lot = self.pending_sells.pop(cid, None)
                if lot is not None and lot in self.lots:
                    self.lots.remove(lot)

    def reconcile(self, state):
        """Keep the lot book consistent with the real position.

        If the harness holds no position but lots are booked (a flatten at
        the end, or a sell the fills did not report), drop them. If it holds
        a position but no lot is booked, rebuild one lot from the position.
        """
        pos = state.positions.get(SYMBOL)
        if pos is None or pos.qty == 0:
            self.lots = []
            self.pending_sells = {}
            self.lot_counter = 0
            self.reversal_bars = 0
            return pos
        if not self.lots and not self.pending_sells:
            close = state.close(SYMBOL)
            lot = Lot(
                lot_id=self.next_lot_id,
                lot_no=1,
                qty=pos.qty,
                entry_price=close if close is not None else 0,
                entry_seq=state.seq,
                cost=int(pos.cost),
            )
            self.next_lot_id += 1
            self.lot_counter = 1
            self.lots.append(lot)
        return pos

    def should_buy(self, state):
        """Entry decision on the current bar. Returns True when a lot may be bought."""
        if len(self.closes) < MEAN_SLOW:
            return False
        if len(self.lots) + len(self.pending_sells) >= MAX_LOTS:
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

    def lot_exit_reason(self, state, lot):
        """Why this one lot should be sold now, or None to keep holding it."""
        pnl = lot.pnl_bps(state)
        if pnl <= SL_BPS:
            return "stop-loss"
        if pnl >= TP_BASE_BPS + TP_STEP_BPS * lot.lot_no:
            return "take-profit"
        if state.seq - lot.entry_seq >= TIME_EXIT_BARS:
            return "time-exit"
        return None

    def sell_order(self, lot):
        """A sell for exactly this lot, tagged so its fill finds the lot back."""
        cid = f"s{lot.lot_id}"
        self.pending_sells[cid] = lot
        return {
            "side": "sell",
            "symbol": SYMBOL,
            "qty": lot.qty,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
            "client_id": cid,
        }

    def brake_on(self, state):
        """True when the disaster brake fires: a strong, confirmed downtrend."""
        if not self.lots:
            return False
        oldest = min(lot.entry_seq for lot in self.lots)
        if state.seq - oldest < REVERSAL_MIN_HOLD:
            return False
        return self.reversal_bars >= REVERSAL_CONFIRM_BARS

    def on_batch(self, state, batch):
        """One reply per batch. Never raises: any surprise answers with no orders."""
        try:
            return self._on_batch(state, batch)
        except Exception as exc:  # noqa: BLE001 - a crash fails the whole run
            print(f"bot error at seq {state.seq}: {exc!r}", file=sys.stderr)
            return []

    def _on_batch(self, state, batch):
        self.process_fills(batch)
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

        # Track the brake while holding: it counts only bars where the
        # downtrend is strong (wide mean gap) and the close sits below the
        # fast mean. A bare cross does not count.
        if pos is not None and pos.qty > 0:
            mean_mid = self.mean(MEAN_MID)
            mean_slow = self.mean(MEAN_SLOW)
            close = self.closes[-1]
            strong = (
                mean_mid is not None
                and mean_slow is not None
                and mean_mid < mean_slow
                and (mean_slow - mean_mid) * 10_000 // mean_slow >= REVERSAL_GAP_BPS
                and close < mean_mid
            )
            if strong:
                self.reversal_bars += 1
            else:
                self.reversal_bars = 0

        orders = []

        # Disaster brake first: sell every remaining lot at once.
        if self.brake_on(state):
            print(f"seq {state.seq}: brake, selling {len(self.lots)} lots", file=sys.stderr)
            for lot in list(self.lots):
                orders.append(self.sell_order(lot))
            return orders

        # Per-lot exits: each lot sells on its own take-profit, stop-loss,
        # or time exit. A lot that must go is sold, never added to.
        for lot in list(self.lots):
            reason = self.lot_exit_reason(state, lot)
            if reason is not None:
                print(f"seq {state.seq}: exit {reason} lot {lot.lot_no} qty {lot.qty}", file=sys.stderr)
                orders.append(self.sell_order(lot))
        if orders:
            return orders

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
            self.buys_total += 1
            self.last_buy_seq = state.seq
            print(f"seq {state.seq}: buy lot spend {spend}", file=sys.stderr)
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
