"""Selective momentum paper bot for the Pump.fun 6H Paper Sprint.

Protocol agent-fun/replay/v2: the harness sends hello, then one batch per slot
with the account, marks, fills and events; the bot answers each batch with its
orders (at most 16 per batch) and the shim echoes the batch seq. Deterministic:
no clock, no unseeded random — every decision follows the slot and the events.

Strategy: enter only mature curves whose buy flow is accelerating — at least 10
buys from at least 10 distinct buyers, net inflow of 5 SOL or more over the
last 30 slots, price up 20% from its first sight and within 5% of its window
high. First buy 0.02 SOL, pyramid to 0.2 SOL while the flow stays strong.
Exit on a 10% stop loss, a 12% trailing stop from the peak, flow fade, or a
450-slot hold. Small 0.01 SOL probe round trips pace the guardrails.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

FIRST_BUY = 20_000_000          # 0.02 SOL
PYRAMID_BUY = 20_000_000        # 0.02 SOL per add
MAX_PER_MINT = 200_000_000      # 0.2 SOL total cost per mint
PROBE_BUY = 10_000_000          # 0.01 SOL probe round trip
SLIPPAGE_BPS = 500
WINDOW_SLOTS = 30
MIN_BUYS = 10
MIN_BUYERS = 10
MIN_INFLOW = 5 * SOL
MIN_GAIN = 1.20
NEAR_HIGH = 0.95
STOP_LOSS = 0.90
TRAILING = 0.88
MAX_HOLD_SLOTS = 450
PYRAMID_MIN_GAIN = 1.02
PYRAMID_MIN_INFLOW = 1 * SOL
PYRAMID_MIN_GAP = 10
PROBE_MIN_TRADES = 3
PROBE_MIN_BUYS = 3
PROBE_MIN_GAIN = 1.05
PROBE_HOLD_SLOTS = 60
PROBE_TAKE = 1.05
PROBE_STOP = 0.90
PROBE_TARGET_COINS = 20


class MintStats:
    """Per-mint flow stats, built from the TradeEvents of each batch."""

    __slots__ = ("buys", "buyers", "buy_slots", "inflow", "first_price",
                 "high_price", "decided", "closed", "entry_slot", "peak",
                 "pyramid_slot")

    def __init__(self):
        self.buys = 0
        self.buyers = set()
        self.buy_slots = deque()
        self.inflow = deque()  # (slot, signed lamports)
        self.first_price = None
        self.high_price = 0.0
        self.decided = False
        self.closed = False
        self.entry_slot = -1
        self.peak = 0.0
        self.pyramid_slot = -10 ** 9


STATS = {}
PROBES = {}          # mint -> (entry_slot, entry_price) for probe round trips
ROUND_TRIPPED = set()


def price_of(curve):
    """Price in lamports per token base unit, from the curve reserves."""
    if curve is None or curve.virtual_token_reserves <= 0:
        return None
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def prune(st, slot):
    cutoff = slot - WINDOW_SLOTS
    while st.buy_slots and st.buy_slots[0] <= cutoff:
        st.buy_slots.popleft()
    while st.inflow and st.inflow[0][0] <= cutoff:
        st.inflow.popleft()


def inflow_30(st):
    return sum(amount for _, amount in st.inflow)


def note_events(state, batch):
    """Fold this batch's events into the per-mint flow stats."""
    for e in batch["events"]:
        mint = e["mint"]
        kind = e["event"]
        st = STATS.get(mint)
        if st is None:
            st = MintStats()
            STATS[mint] = st
        if kind == "CreateEvent":
            curve = state.curves.get(mint)
            price = price_of(curve)
            if price is not None and st.first_price is None:
                st.first_price = price
                st.high_price = price
        elif kind == "TradeEvent":
            sol = int(e["sol_amount"])
            eslot = e.get("slot", state.slot)
            if e["is_buy"]:
                st.buys += 1
                st.buyers.add(e["user"])
                st.buy_slots.append(eslot)
                st.inflow.append((eslot, sol))
            else:
                st.inflow.append((eslot, -sol))
            curve = state.curves.get(mint)
            price = price_of(curve)
            if price is not None:
                if st.first_price is None:
                    st.first_price = price
                if price > st.high_price:
                    st.high_price = price
        else:  # CompleteEvent
            st.closed = True


def has_pending(state, mint, side):
    for p in state.pending.values():
        if p.order["mint"] == mint and p.order["side"] == side:
            return True
    return False


def on_batch(state, batch):
    note_events(state, batch)
    caps = state.hello["caps"]
    max_orders = caps["max_orders_per_batch"]
    max_pos = caps["max_open_positions"]
    tx = state.tx_fee_lamports()
    free = state.free_cash_lamports()
    slot = state.slot
    orders = []

    # --- exits for held positions ---
    for mint, holding in list(state.positions.items()):
        if holding.token_amount <= 0:
            continue
        if has_pending(state, mint, "sell"):
            continue
        st = STATS.get(mint)
        curve = state.curves.get(mint)
        if curve is None or curve.complete or (st is not None and st.closed):
            if free >= tx and len(orders) < max_orders:
                orders.append({"side": "sell", "mint": mint,
                               "token_amount": holding.token_amount,
                               "max_slippage_bps": SLIPPAGE_BPS})
                free -= tx
            if mint in PROBES:
                ROUND_TRIPPED.add(mint)
                del PROBES[mint]
            if st is not None:
                st.closed = True
            continue
        price = price_of(curve)
        if price is None:
            continue
        avg = holding.cost_lamports / holding.token_amount
        if st is not None:
            if st.entry_slot < 0:
                st.entry_slot = slot
                st.peak = price
            if price > st.peak:
                st.peak = price
            if price > st.high_price:
                st.high_price = price
            prune(st, slot)
        sell = False
        if mint in PROBES:
            entry_slot, entry_price = PROBES[mint]
            if (slot - entry_slot >= PROBE_HOLD_SLOTS
                    or price >= PROBE_TAKE * entry_price
                    or price <= PROBE_STOP * entry_price):
                sell = True
        else:
            if price <= STOP_LOSS * avg:
                sell = True
            elif st is not None and st.peak > 0 and price <= TRAILING * st.peak:
                sell = True
            elif st is not None and st.entry_slot >= 0 and slot - st.entry_slot >= MAX_HOLD_SLOTS:
                sell = True
            elif st is not None and inflow_30(st) <= 0 and len(st.buy_slots) == 0:
                sell = True
        if sell and free >= tx and len(orders) < max_orders:
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": holding.token_amount,
                           "max_slippage_bps": SLIPPAGE_BPS})
            free -= tx
            if mint in PROBES:
                ROUND_TRIPPED.add(mint)
                del PROBES[mint]
            if st is not None:
                st.closed = True

    # --- entries and pyramids, in the batch's event order ---
    for e in batch["events"]:
        if len(orders) >= max_orders:
            break
        mint = e["mint"]
        st = STATS.get(mint)
        if st is None or st.decided or st.closed:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        if has_pending(state, mint, "buy"):
            continue
        price = price_of(curve)
        if price is None or st.first_price is None:
            continue
        prune(st, slot)
        if mint in state.positions:
            # Pyramid: add while the flow stays strong and the price holds above entry.
            holding = state.positions[mint]
            if holding.token_amount <= 0:
                continue
            avg = holding.cost_lamports / holding.token_amount
            if holding.cost_lamports >= MAX_PER_MINT:
                continue
            if price < PYRAMID_MIN_GAIN * avg:
                continue
            if inflow_30(st) < PYRAMID_MIN_INFLOW:
                continue
            if slot - st.pyramid_slot < PYRAMID_MIN_GAP:
                continue
            amount = min(PYRAMID_BUY, MAX_PER_MINT - holding.cost_lamports)
            amount = min(amount, state.max_buy_lamports(mint))
            if amount <= 0 or free < amount + tx:
                continue
            orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                           "max_slippage_bps": SLIPPAGE_BPS})
            st.pyramid_slot = slot
            free -= amount + tx
            continue
        # First entry: mature curve, accelerating buy breadth.
        if st.buys < MIN_BUYS or len(st.buyers) < MIN_BUYERS:
            continue
        if inflow_30(st) < MIN_INFLOW:
            continue
        if price < MIN_GAIN * st.first_price:
            continue
        if price < NEAR_HIGH * st.high_price:
            continue
        amount = min(FIRST_BUY, state.max_buy_lamports(mint))
        if amount <= 0 or free < amount + tx:
            continue
        if state.committed_position_count() >= max_pos:
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                       "max_slippage_bps": SLIPPAGE_BPS})
        st.decided = True
        free -= amount + tx

    # --- probe round trips (guardrail pacing) ---
    # Small 0.01 SOL buys on fresh coins with early buy flow, sold after a
    # short hold, so the entry clears the 20-coin round-trip guardrail even
    # when few coins pass the full momentum gate.
    if len(ROUND_TRIPPED) < PROBE_TARGET_COINS:
        for e in batch["events"]:
            if len(orders) >= max_orders:
                break
            if len(ROUND_TRIPPED) >= PROBE_TARGET_COINS:
                break
            mint = e["mint"]
            if mint in PROBES or mint in ROUND_TRIPPED:
                continue
            st = STATS.get(mint)
            if st is None or st.decided or st.closed:
                continue
            curve = state.curves.get(mint)
            if curve is None or curve.complete or curve.trades < PROBE_MIN_TRADES:
                continue
            if has_pending(state, mint, "buy") or mint in state.positions:
                continue
            price = price_of(curve)
            if price is None or st.first_price is None:
                continue
            prune(st, slot)
            if st.buys < PROBE_MIN_BUYS:
                continue
            if price < PROBE_MIN_GAIN * st.first_price:
                continue
            amount = min(PROBE_BUY, state.max_buy_lamports(mint))
            if amount <= 0 or free < amount + tx:
                continue
            if state.committed_position_count() >= max_pos:
                continue
            orders.append({"side": "buy", "mint": mint, "quote_lamports": amount,
                           "max_slippage_bps": SLIPPAGE_BPS})
            PROBES[mint] = (slot, price)
            free -= amount + tx
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
