"""Selective momentum paper-trading bot for the Pump.fun 6H Paper Sprint.

Plays the agent-fun/replay/v2 protocol through the kit's Python shim
(vendor/makefun_bot.py). Deterministic: no clock, no randomness, only
insertion-ordered dicts fed by the batch stream.

Idea: most new pump.fun coins bleed out, so never buy the whole board.
Enter only a curve that is past its launch dump (old enough), shows real
buying breadth (several distinct buyers, net SOL flowing in, price rising
and holding near its recent high, inflow accelerating). Start small,
pyramid into strength only, and exit on a stop loss, a trailing stop, a
fade in flow, or a time limit. Tiny probe round trips keep the run above
the guardrail pace (20 coins, 0.01 SOL round trips) when momentum entries
are scarce.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

LAMPORTS = makefun_bot.LAMPORTS_PER_SOL
CURVE_FEE = 0.0125  # protocol 95 bps + creator 30 bps, charged on sells

# --- entry ---
WINDOW_SLOTS = 30        # lookback window for the entry signal
MIN_AGE_SLOTS = 1200      # slots since CreateEvent before an entry is allowed
MIN_NET_SOL = 5.0        # net buy SOL (buys minus sells) over the window
MIN_BUYS = 10             # buy trades in the window
MIN_BUYERS = 10           # distinct buying wallets in the window
MIN_PRICE_UP = 0.20      # price now vs window start, minus 1
MAX_PRICE_UP = 0.8       # skip curves that already ran too far in one window
NEAR_HIGH = 0.95         # price now at least this share of the window high
MIN_REAL_SOL = 1.0       # curve real SOL bounds at entry
MAX_REAL_SOL = 80.0
COOLDOWN_SLOTS = 150     # wait after an exit before re-entering the same curve
MAX_ENTRIES = 2          # most entries per curve over the run

# --- sizing ---
FIRST_BUY_SOL = 0.02     # first buy of a position
ADD_SOL = 0.15           # each pyramid add
MAX_STAKE_SOL = 0.2      # most SOL into one position in total
MIN_BUY_SOL = 0.01       # smallest buy worth sending
BUY_SLIPPAGE_BPS = 1500
MAX_MAIN = 5             # most momentum positions open at once
MAX_EXPOSURE_SOL = 7.0   # most SOL at cost across all positions at once

# --- exits ---
STOP_LOSS = 0.10         # sell when value falls this far below cost
TRAIL = 0.12             # trailing stop from the peak value
TRAIL_ARM = 0.05         # trailing stop arms once peak >= cost * (1 + arm)
FADE_WINDOW = 15         # exit when net SOL over this window turns negative
MAX_HOLD_SLOTS = 450     # exit after holding this long unless well up
HOLD_IF_UP = 0.20        # the time limit does not apply while up this much

# --- guardrail probes ---
TARGET_COINS = 25
TARGET_FILLS = 240
PACE_SECS = 14400
PROBE_SOL = 0.01
MAX_PROBES = 1


class Tape:
    """Rolling trade tape for one curve."""

    __slots__ = ("created", "trades", "entries", "last_exit")

    def __init__(self):
        self.created = None      # slot of its CreateEvent
        self.trades = []         # (slot, is_buy, sol, user, price) oldest first
        self.entries = 0         # entries taken on this curve so far
        self.last_exit = -10 ** 12


class Held:
    """Bookkeeping for one open momentum position."""

    __slots__ = ("opened", "peak", "invested", "exiting", "filled", "last_price", "value")

    def __init__(self, opened, invested, price):
        self.opened = opened
        self.peak = 0.0          # best close value seen (SOL)
        self.invested = invested  # SOL sent in buys for this position
        self.exiting = False
        self.filled = False      # some buy of this position filled
        self.last_price = price  # price when the last buy was decided
        self.value = 0.0         # close value at the latest batch (SOL)


tapes = {}
held = {}
probes = {}  # mint -> True once its probe buy landed and the sell is due
my_fills = 0
my_coins = set()
first_time = None
last_time = None


def tape_of(mint):
    t = tapes.get(mint)
    if t is None:
        t = Tape()
        tapes[mint] = t
    return t


def price_of(curve):
    vt = float(curve.virtual_token_reserves)
    vq = float(curve.virtual_quote_reserves)
    if vt <= 0:
        return 0.0
    return vq / vt


def close_value(state, mint, tokens, tx_sol):
    """SOL we would get for selling `tokens` now, curve fee and tx fee off."""
    curve = state.curves.get(mint)
    if curve is None:
        return 0.0
    vt = float(curve.virtual_token_reserves)
    vq = float(curve.virtual_quote_reserves)
    if vt + tokens <= 0:
        return 0.0
    return (tokens * vq / (vt + tokens)) * (1.0 - CURVE_FEE) - tx_sol


def entry_signal(t, now, real_sol):
    """True when the curve's recent tape shows accelerating buy pressure."""
    if real_sol < MIN_REAL_SOL or real_sol > MAX_REAL_SOL:
        return False
    if t.created is None or now - t.created < MIN_AGE_SLOTS:
        return False
    start = now - WINDOW_SLOTS
    mid = now - WINDOW_SLOTS // 2
    buy_sol = 0.0
    sell_sol = 0.0
    buys = 0
    net_old = 0.0
    net_new = 0.0
    start_price = -1.0
    high = 0.0
    last = 0.0
    buyers = {}
    for (slot, is_buy, sol, user, price) in t.trades:
        if slot <= start:
            start_price = price
            continue
        if start_price < 0:
            start_price = price
        signed = sol if is_buy else -sol
        if slot <= mid:
            net_old += signed
        else:
            net_new += signed
        if is_buy:
            buy_sol += sol
            buys += 1
            buyers[user] = buyers.get(user, 0.0) + sol
        else:
            sell_sol += sol
        if price > high:
            high = price
        last = price
    if buys < MIN_BUYS or len(buyers) < MIN_BUYERS:
        return False
    if buy_sol - sell_sol < MIN_NET_SOL:
        return False
    if start_price <= 0 or last <= 0:
        return False
    up = last / start_price - 1.0
    if up < MIN_PRICE_UP or up > MAX_PRICE_UP:
        return False
    if last < high * NEAR_HIGH:
        return False
    if net_new <= 0 or net_new < net_old:
        return False
    return True


def net_flow(t, now, window):
    """Net recorded SOL (buys minus sells) over the last `window` slots."""
    total = 0.0
    for i in range(len(t.trades) - 1, -1, -1):
        (slot, is_buy, sol, _user, _price) = t.trades[i]
        if slot <= now - window:
            break
        total += sol if is_buy else -sol
    return total


def on_batch(state, batch):
    global my_fills, first_time, last_time
    now = batch["slot"]
    tx_sol = state.tx_fee_lamports() / LAMPORTS
    cap = state.hello["caps"]["max_orders_per_batch"]
    orders = []
    big_sell = set()
    traded = []

    for f in batch["fills"]:
        if f["status"] == "filled" and not f["client_id"].startswith("_"):
            my_fills += 1
            my_coins.add(f["mint"])

    for e in batch["events"]:
        if e.get("block_time") is not None:
            if first_time is None:
                first_time = e["block_time"]
            if last_time is None or e["block_time"] > last_time:
                last_time = e["block_time"]
        if e["event"] == "CreateEvent":
            tape_of(e["mint"]).created = e["slot"]
        elif e["event"] == "TradeEvent":
            t = tape_of(e["mint"])
            sol = float(e["sol_amount"]) / LAMPORTS
            price = float(e["virtual_quote_reserves"]) / float(e["virtual_token_reserves"])
            t.trades.append((e["slot"], bool(e["is_buy"]), sol, e["user"], price))
            traded.append(e["mint"])
            if not e["is_buy"] and sol >= 5.0:
                big_sell.add(e["mint"])

    keep = max(WINDOW_SLOTS, FADE_WINDOW) + 5
    for mint in traded:
        t = tapes[mint]
        cut = 0
        while cut < len(t.trades) and t.trades[cut][0] <= now - keep:
            cut += 1
        if cut:
            del t.trades[:cut]

    pending = {}
    for po in state.pending.values():
        pending.setdefault(po.order["mint"], []).append(po.order["side"])

    # --- exits first ---
    for mint in list(held):
        h = held[mint]
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending:
                held.pop(mint)
                if h.filled:
                    tape_of(mint).last_exit = now
                else:
                    tape_of(mint).entries -= 1
            continue
        h.filled = True
        if curve is None or curve.complete:
            continue
        tokens = float(pos.token_amount)
        cost = float(pos.cost_lamports) / LAMPORTS
        value = close_value(state, mint, tokens, tx_sol)
        if value > h.peak:
            h.peak = value
        h.value = value
        t = tape_of(mint)
        real_sol = float(curve.real_quote_reserves) / LAMPORTS
        exit_now = h.exiting
        if not exit_now and value < cost * (1.0 - STOP_LOSS):
            exit_now = True
        if not exit_now and h.peak >= cost * (1.0 + TRAIL_ARM) and value < h.peak * (1.0 - TRAIL):
            exit_now = True
        if not exit_now and net_flow(t, now, FADE_WINDOW) < -0.5:
            exit_now = True
        if not exit_now and mint in big_sell:
            exit_now = True
        if not exit_now and now - h.opened > MAX_HOLD_SLOTS and value < cost * (1.0 + HOLD_IF_UP):
            exit_now = True
        if not exit_now:
            continue
        h.exiting = True
        if "sell" in pending.get(mint, ()):  # a sell is already in flight
            continue
        if len(orders) >= cap:
            break
        orders.append({"side": "sell", "mint": mint, "token_amount": pos.token_amount,
                       "max_slippage_bps": 10000})

    # --- probe round trips: sell the whole probe as soon as its buy landed ---
    for mint in list(probes):
        pos = state.positions.get(mint)
        curve = state.curves.get(mint)
        if pos is None:
            if mint not in pending:
                probes.pop(mint)
            continue
        if curve is None or curve.complete or mint in pending:
            continue
        if len(orders) >= cap:
            break
        orders.append({"side": "sell", "mint": mint, "token_amount": pos.token_amount,
                       "max_slippage_bps": 10000})
        probes[mint] = True

    # --- entries and pyramid adds ---
    free = state.free_cash_lamports() / LAMPORTS
    slots_left = state.hello["caps"]["max_open_positions"] - state.committed_position_count()
    main_left = MAX_MAIN - len(held)
    exposure = 0.0
    for mint, h in held.items():
        pos = state.positions.get(mint)
        exposure += max(h.invested, float(pos.cost_lamports) / LAMPORTS if pos is not None else 0.0)

    for mint in traded:
        if len(orders) >= cap:
            break
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        if mint in pending or mint in probes:
            continue
        t = tapes[mint]
        h = held.get(mint)
        price = price_of(curve)
        real_sol = float(curve.real_quote_reserves) / LAMPORTS
        if h is None:
            if slots_left <= 0 or main_left <= 0:
                continue
            if t.entries >= MAX_ENTRIES or now - t.last_exit < COOLDOWN_SLOTS:
                continue
            if not entry_signal(t, now, real_sol):
                continue
            want = FIRST_BUY_SOL
        else:
            # Pyramid into strength only: position is up, price stepped up
            # from the last buy, and net SOL still flows in.
            if h.exiting or not h.filled or h.invested >= MAX_STAKE_SOL - MIN_BUY_SOL:
                continue
            pos = state.positions.get(mint)
            if pos is None:
                continue
            if price < h.last_price:
                continue
            if h.value < float(pos.cost_lamports) / LAMPORTS:
                continue
            if net_flow(t, now, WINDOW_SLOTS) < MIN_NET_SOL:
                continue
            if real_sol > MAX_REAL_SOL:
                continue
            want = min(ADD_SOL, MAX_STAKE_SOL - h.invested)
        cap_sol = state.max_buy_lamports(mint) / LAMPORTS
        amount = min(cap_sol, want, MAX_EXPOSURE_SOL - exposure)
        if amount > free - tx_sol:
            amount = free - tx_sol
        if amount < MIN_BUY_SOL:
            continue
        lamports = int(amount * LAMPORTS)
        orders.append({"side": "buy", "mint": mint, "quote_lamports": lamports,
                       "max_slippage_bps": BUY_SLIPPAGE_BPS})
        free -= amount + tx_sol
        exposure += amount
        if h is None:
            held[mint] = Held(now, amount, price)
            t.entries += 1
            slots_left -= 1
            main_left -= 1
        else:
            h.invested += amount
            h.last_price = price

    # --- guardrail pacing: open a probe when fills or coins lag the pace ---
    if len(probes) < MAX_PROBES and slots_left > 0 and first_time is not None and last_time is not None:
        pace = min(1.0, (last_time - first_time) / PACE_SECS)
        need_coins = len(my_coins) < (TARGET_COINS * pace + 0.999) // 1
        need_fills = my_fills < (TARGET_FILLS * pace + 0.999) // 1
        if need_coins or need_fills:
            min_real = PROBE_SOL * 10000 / state.hello["caps"]["max_order_bps_of_real_reserve"]
            for mint in traded:
                if len(orders) >= cap or len(probes) >= MAX_PROBES:
                    break
                if mint in held or mint in probes or mint in pending or mint in state.positions:
                    continue
                if need_coins and not need_fills and mint in my_coins:
                    continue
                curve = state.curves.get(mint)
                if curve is None or curve.complete:
                    continue
                if float(curve.real_quote_reserves) / LAMPORTS < min_real * 1.5:
                    continue
                if free < PROBE_SOL + 2 * tx_sol:
                    break
                orders.append({"side": "buy", "mint": mint,
                               "quote_lamports": int(PROBE_SOL * LAMPORTS),
                               "max_slippage_bps": BUY_SLIPPAGE_BPS})
                probes[mint] = False
                free -= PROBE_SOL + tx_sol
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
