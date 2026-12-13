"""Selective mature-momentum paper bot for the pump.fun 6h replay.

The bot watches every new bonding curve and only steps in once a coin
has proven it can hold attention: it is old enough to have a history,
its real reserves sit in a mid-size band, and the last short window
shows fresh money coming in from several different buyers while the
price climbs toward its recent high. Each entry risks one small fixed
stake and leaves on a take-profit, a stop-loss, or a maximum hold.
Everything is standard library only and fully deterministic: no clock,
no randomness, no environment reads.
"""

import os
import sys
from collections import deque

_VENDOR_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor")
if _VENDOR_DIR not in sys.path:
    sys.path.insert(0, _VENDOR_DIR)

import makefun_bot

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- strategy knobs (all in lamports / slots / ratios) ---
STAKE = 12 * SOL // 100            # 0.12 SOL per entry
MIN_BUY = 5 * SOL // 100           # ignore fills smaller than this
SLIPPAGE_BPS = 10000
WINDOW = 40                        # rolling window, in slots
MIN_SPAN = 30                      # window must cover at least this many slots
MIN_AGE = 900                      # coin must be at least this old, in slots
RESERVE_LOW = 5 * SOL              # real quote reserves band, lower end
RESERVE_HIGH = 60 * SOL            # real quote reserves band, upper end
MIN_INFLOW = 3 * SOL               # net buy inflow over the window
MIN_BUYERS = 8                     # distinct buyers over the window
RISE_MIN = 1.08                    # price now vs window start, lower end
RISE_MAX = 1.35                    # price now vs window start, upper end
NEAR_HIGH = 0.96                   # price now must be this close to window high
TAKE_PROFIT = 1.20                 # exit when price reaches this multiple of entry
STOP_LOSS = 0.94                   # exit when price falls to this multiple of entry
MAX_HOLD = 1200                    # exit after this many slots, whatever the price


class CoinLog:
    """Short rolling history for one mint: recent trades and prices."""

    __slots__ = ("first_slot", "trades", "prices")

    def __init__(self, first_slot):
        self.first_slot = first_slot
        # entries are (slot, is_buy, sol_lamports, user)
        self.trades = deque()
        # entries are (slot, price), price = virtual quote / virtual token
        self.prices = deque()


# mint -> CoinLog, kept in first-seen order (insertion order is deterministic)
_LOGS = {}
# mints already bought once; never enter the same mint twice
_ENTERED = set()
# mint -> (entry price, entry slot) for open positions
_OPEN = {}


def _curve_price(curve):
    """Current price of a curve from its virtual reserves, or None."""
    if curve is None:
        return None
    tokens = curve.virtual_token_reserves
    if tokens <= 0:
        return None
    return curve.virtual_quote_reserves / tokens


def _trim(log, now):
    """Drop log entries older than the rolling window."""
    edge = now - WINDOW
    while log.trades and log.trades[0][0] < edge:
        log.trades.popleft()
    while log.prices and log.prices[0][0] < edge:
        log.prices.popleft()


def _note_batch(state, batch):
    """Fold this batch's events and marks into the per-mint logs."""
    now = state.slot
    touched = set()
    for event in batch["events"]:
        mint = event["mint"]
        touched.add(mint)
        log = _LOGS.get(mint)
        if log is None:
            log = _LOGS[mint] = CoinLog(now)
        kind = event["event"]
        if kind == "TradeEvent":
            log.trades.append(
                (int(event["slot"]), bool(event["is_buy"]), int(event["sol_amount"]), event["user"])
            )
            tokens = int(event["virtual_token_reserves"])
            quote = int(event["virtual_quote_reserves"])
            if tokens > 0:
                log.prices.append((int(event["slot"]), quote / tokens))
        elif kind == "CreateEvent":
            tokens = int(event["virtual_token_reserves"])
            quote = int(event["virtual_quote_reserves"])
            if tokens > 0:
                log.prices.append((int(event["slot"]), quote / tokens))
    for mint in touched:
        _trim(_LOGS[mint], now)


def _looks_ripe(state, mint, log):
    """True when a mint passes every entry filter right now."""
    now = state.slot
    curve = state.curves.get(mint)
    if curve is None or curve.complete:
        return False
    born = curve.created_slot if curve.created_slot is not None else log.first_slot
    if now - born < MIN_AGE:
        return False
    reserves = curve.real_quote_reserves
    if reserves < RESERVE_LOW or reserves > RESERVE_HIGH:
        return False
    _trim(log, now)
    if not log.prices:
        return False
    if log.prices[-1][0] - log.prices[0][0] < MIN_SPAN:
        return False
    price_now = _curve_price(curve)
    if price_now is None or price_now <= 0:
        return False
    start_price = log.prices[0][1]
    if start_price <= 0:
        return False
    climb = price_now / start_price
    if climb < RISE_MIN or climb > RISE_MAX:
        return False
    peak = log.prices[0][1]
    for _, seen_price in log.prices:
        if seen_price > peak:
            peak = seen_price
    if price_now < NEAR_HIGH * peak:
        return False
    inflow = 0
    buyers = set()
    for _, was_buy, sol, user in log.trades:
        if was_buy:
            inflow += sol
            buyers.add(user)
        else:
            inflow -= sol
    if inflow < MIN_INFLOW:
        return False
    if len(buyers) < MIN_BUYERS:
        return False
    return True


def _sell_pending(state, mint):
    """True when a sell for this mint is already in flight."""
    for pending in state.pending.values():
        order = pending.order
        if order["side"] == "sell" and order["mint"] == mint:
            return True
    return False


def on_batch(state, batch):
    _note_batch(state, batch)
    now = state.slot
    caps = state.hello["caps"]
    fee = state.tx_fee_lamports()
    free = state.free_cash_lamports()
    room = caps["max_open_positions"] - state.committed_position_count()
    orders = []

    # --- exits: take-profit, stop-loss, or hold expiry on open positions ---
    for mint, holding in list(state.positions.items()):
        opened = _OPEN.get(mint)
        if opened is None:
            if holding.token_amount > 0:
                _OPEN[mint] = (holding.cost_lamports / holding.token_amount, now)
            continue
        entry_price, entry_slot = opened
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        price = _curve_price(curve)
        if price is None:
            continue
        done = (
            price >= TAKE_PROFIT * entry_price
            or price <= STOP_LOSS * entry_price
            or now - entry_slot >= MAX_HOLD
        )
        if not done or _sell_pending(state, mint):
            continue
        if len(orders) >= caps["max_orders_per_batch"]:
            break
        orders.append(
            {"side": "sell", "mint": mint, "token_amount": holding.token_amount,
             "max_slippage_bps": SLIPPAGE_BPS}
        )
        free -= fee

    # --- entries: one fixed-stake buy per mint that passes every filter ---
    for event in batch["events"]:
        if len(orders) >= caps["max_orders_per_batch"] or room <= 0:
            break
        mint = event["mint"]
        if mint in _ENTERED or mint in state.positions:
            continue
        log = _LOGS.get(mint)
        if log is None or not _looks_ripe(state, mint, log):
            continue
        ceiling = state.max_buy_lamports(mint)
        amount = STAKE if STAKE < ceiling else ceiling
        if amount < MIN_BUY or free < amount + fee:
            continue
        orders.append(
            {"side": "buy", "mint": mint, "quote_lamports": amount,
             "max_slippage_bps": SLIPPAGE_BPS}
        )
        _ENTERED.add(mint)
        free -= amount + fee
        room -= 1

    # --- housekeeping: forget positions that are gone ---
    for mint in list(_OPEN):
        if mint not in state.positions:
            del _OPEN[mint]
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
