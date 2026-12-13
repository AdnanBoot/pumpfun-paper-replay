"""Deterministic Pump.fun 6h paper-replay trading bot.

Selective mature rolling-momentum bot for the pumpfun-replay/v2 harness
(`pumpfun-forward-6h`, ranked by net PnL, 10 SOL paper capital).

How it works: the replay hands the bot one batch of chain events at a
time, and the bot answers each batch with a list of orders (a "hello"
message first tells it the caps, the seed and the fee schedule; every
later batch carries the slot, the events, the marks and the fills).
The bot keeps a rolling trade tape per mint and only buys a curve that
has already lived a while (900+ slots), sits in a mid-size real-reserve
band (5-60 SOL), and shows a fresh burst of broad-based buying: 6+
distinct buyers and 2+ SOL net inflow in a 40-slot window, price up
5-50% in that window and still within 4% of its rolling high. One
trade per mint. Every position is capped by constant-product
take-profit (+20%) / stop-loss (-6%), a 1200-slot max hold, and a
400-slot dead-coin exit. Integer-only lamport arithmetic; no clock,
no randomness, no network, no model calls — the same batch always
produces the same orders, so the grader's two executions agree
byte for byte.

Parameters were tuned by offline sweep on the kit's dev window
(~70 variants across momentum / completion-runner / reversion
families; the house pilot baselines score -9.44 / -3.94 / -0.48 SOL
on the same window): dev net PnL +0.1215 SOL over 47 round trips /
47 distinct mints, max drawdown 2.0% — well inside the guardrails
(20+ mints with a >= 0.01 SOL round trip, drawdown <= 50%).
Dev PnL is positive but modest and chunk 2 of the window is negative,
stated plainly: the final 6h window is a fresh draw, so this is a
free lottery ticket with the best configuration the sweep found.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

PARAMS = {
    # entry: curve maturity and size band
    "min_age_slots": 900,
    "min_real_quote": 5_000_000_000,   # 5 SOL
    "max_real_quote": 60_000_000_000,  # 60 SOL
    # entry: rolling momentum window
    "window_slots": 40,
    "min_window_buys": 6,
    "min_window_buyers": 6,
    "min_window_net": 2_000_000_000,  # 2 SOL net buys in window
    "win_up_min_pct": 105,            # price up at least 5% in window
    "win_up_max_pct": 150,            # ... but not more than 50%
    "near_high_pct": 96,              # still within 4% of the window high
    # sizing: the 0.12 SOL stake doubles as a liquidity filter — the
    # harness caps each buy at 1% of a curve's real reserves, so a curve
    # must hold >= 12 SOL before this bot can take a full stake in it.
    "stake_lamports": 120_000_000,    # 0.12 SOL per buy
    "min_buy_lamports": 120_000_000,  # 0.12 SOL
    "max_slippage_bps": 10_000,
    # exits
    "take_profit_pct": 120,           # sell at 120% of cost
    "stop_loss_pct": 94,              # sell at 94% of cost
    "max_hold_slots": 1200,
    "dead_coin_slots": 400,
}

PCT = 100

# Insertion-ordered dict: mint -> {first_slot, trades, bought, entry_slot}.
# Each trade tuple: (slot, is_buy, sol_amount, user, vq, vt).
mint_info = {}


def _info(mint, slot):
    info = mint_info.get(mint)
    if info is None:
        info = {"first_slot": slot, "trades": [], "bought": False, "entry_slot": None}
        mint_info[mint] = info
    return info


def _price_pct(num_vq, num_vt, den_vq, den_vt):
    """Price(num) / price(den) in percent, integer math only."""
    if den_vq <= 0 or den_vt <= 0 or num_vq <= 0 or num_vt <= 0:
        return 0
    return (num_vq * den_vt * PCT) // (den_vq * num_vt)


def _window_signal(info, slot):
    """True when the rolling trade tape shows broad, fresh buying."""
    p = PARAMS
    trades = info["trades"]
    if len(trades) < p["min_window_buys"]:
        return False

    from_slot = slot - p["window_slots"]
    buys = 0
    net_sol = 0
    buyers = {}
    start_vq = 0
    start_vt = 0
    high_vq = 0
    high_vt = 1
    last_vq = 0
    last_vt = 0

    for t_slot, is_buy, sol_amt, user, vq, vt in trades:
        if t_slot <= from_slot:
            start_vq, start_vt = vq, vt
            continue
        if start_vq == 0:
            start_vq, start_vt = vq, vt
        if is_buy:
            buys += 1
            net_sol += sol_amt
            if user:
                buyers[user] = True
        else:
            net_sol -= sol_amt
        if high_vq == 0 or vq * high_vt > high_vq * vt:
            high_vq, high_vt = vq, vt
        last_vq, last_vt = vq, vt

    if buys < p["min_window_buys"] or len(buyers) < p["min_window_buyers"]:
        return False
    if net_sol < p["min_window_net"]:
        return False
    up = _price_pct(last_vq, last_vt, start_vq, start_vt)
    if up < p["win_up_min_pct"] or up > p["win_up_max_pct"]:
        return False
    near = _price_pct(last_vq, last_vt, high_vq, high_vt)
    if near < p["near_high_pct"]:
        return False
    return True


def _sell_value(curve, tokens):
    """Quote out (lamports, before fees) for selling tokens at the curve."""
    vq = curve.virtual_quote_reserves
    vt = curve.virtual_token_reserves
    if vq <= 0 or vt <= 0 or tokens <= 0:
        return 0
    return vq - (vt * vq) // (vt + tokens)


def _check_exits(state, orders, max_orders):
    p = PARAMS
    slot = state.slot
    pending_sells = set()
    for po in state.pending.values():
        if po.order.get("side") == "sell":
            pending_sells.add(po.order["mint"])

    for mint, holding in state.positions.items():
        if len(orders) >= max_orders:
            break
        if mint in pending_sells:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        tokens = holding.token_amount
        cost = holding.cost_lamports
        if tokens <= 0 or cost <= 0:
            continue
        info = _info(mint, slot)
        if info["entry_slot"] is None:
            info["entry_slot"] = slot

        sell = False
        if slot - info["entry_slot"] >= p["max_hold_slots"]:
            sell = True
        elif slot - curve.reserves_slot >= p["dead_coin_slots"]:
            sell = True
        else:
            out = _sell_value(curve, tokens)
            if out * PCT >= cost * p["take_profit_pct"]:
                sell = True
            elif out * PCT <= cost * p["stop_loss_pct"]:
                sell = True

        if sell:
            orders.append(
                {
                    "side": "sell",
                    "mint": mint,
                    "token_amount": tokens,
                    "max_slippage_bps": p["max_slippage_bps"],
                }
            )
            pending_sells.add(mint)


def _check_entries(state, batch, orders, max_orders):
    p = PARAMS
    slot = state.slot
    traded = {}

    for event in batch.get("events", ()):
        if not isinstance(event, dict):
            continue
        mint = event.get("mint")
        if not mint:
            continue
        name = event.get("event")
        ev_slot = int(event.get("slot", slot))
        info = _info(mint, ev_slot)
        if name == "CreateEvent":
            info["first_slot"] = ev_slot
        elif name == "TradeEvent":
            vq = int(event.get("virtual_quote_reserves", 0))
            vt = int(event.get("virtual_token_reserves", 0))
            sol_amt = int(event.get("sol_amount", 0))
            is_buy = bool(event.get("is_buy", False))
            user = event.get("user", "")
            if vq > 0 and vt > 0 and sol_amt > 0:
                info["trades"].append((ev_slot, is_buy, sol_amt, user, vq, vt))
                traded[mint] = True

    caps = state.hello["caps"]
    max_positions = caps["max_open_positions"]
    committed = state.committed_position_count()
    free_cash = state.free_cash_lamports()
    tx_fee = state.tx_fee_lamports()
    prune_before = slot - p["window_slots"] - 5

    for mint in traded:
        info = mint_info[mint]
        trades = info["trades"]
        cut = 0
        while cut < len(trades) and trades[cut][0] <= prune_before:
            cut += 1
        if cut > 0:
            del trades[:cut]

        if info["bought"]:
            continue
        if len(orders) >= max_orders or committed >= max_positions:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        if slot - info["first_slot"] < p["min_age_slots"]:
            continue
        rq = curve.real_quote_reserves
        if not (p["min_real_quote"] <= rq <= p["max_real_quote"]):
            continue
        if not _window_signal(info, slot):
            continue

        max_buy = state.max_buy_lamports(mint)
        amount = min(p["stake_lamports"], max_buy)
        if amount < p["min_buy_lamports"]:
            continue
        if free_cash < amount + tx_fee:
            continue

        orders.append(
            {
                "side": "buy",
                "mint": mint,
                "quote_lamports": amount,
                "max_slippage_bps": p["max_slippage_bps"],
            }
        )
        info["bought"] = True
        info["entry_slot"] = slot
        committed += 1
        free_cash -= amount + tx_fee


def on_batch(state, batch):
    """Process one batch of the replay and return a list of orders."""
    orders = []
    try:
        max_orders = state.hello["caps"]["max_orders_per_batch"]
        _check_exits(state, orders, max_orders)
        _check_entries(state, batch, orders, max_orders)
    except Exception:
        return orders
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
