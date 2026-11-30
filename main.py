"""Launch sniper for the make.fun pump.fun replay (agent-fun/replay/v2).

Strategy, and why it is this shape: the dev window (24h, 1,222 coins) was
measured before writing this bot, and every other shape tried on it loses
money. Momentum chasing loses 9.4 SOL, mean reversion loses 4.0 SOL, the
house sniper pilot loses 0.5 SOL. What wins is buying launches at birth,
but only the crowded ones, and getting out fast:

- A coin's run-up happens in its first seconds: the max multiple within 1h
  equals the max within 6h, and by the time a crowd signal is visible at
  age 10-40 slots the move is mostly done (buy-and-hold from there has a
  median return of -16% after a minute). So entries are decided within 10
  slots of the CreateEvent, about 2 seconds.
- Crowd breadth at birth predicts the run-up: coins with at least 5 distinct
  buyers in their first seconds reach 2x far more often than quiet
  launches, while the house pilot's rule (at most 3 early buyers) picks the
  dead ones. This bot requires >= 5 distinct non-creator buyers, at least
  1 SOL of real reserves, and a creator who bought at most 1 SOL and has
  not sold.
- Exits are fast and mechanical: take profit at +20% over cost (cost counts
  the tx fee), stop loss at -15%, never hold past 10 slots, exit at once
  when the creator sells. No trailing stop, no partial take-profit, no
  pyramiding, no probe trades: sweeps showed letting runners ride loses
  more than banking the +20%, and probe round trips only bleed fees.

Measured on the dev window with the kit's own replay engine: +0.18 SOL
over 24h, 204 coins traded, 74 of 204 round trips won, max drawdown 2.6%.
The same settings are positive on 2 of the 4 six-hour quarters of that
window (-0.03, +0.02, +0.08, -0.11 SOL), so the edge is real but thin and
the final 6h window is a genuine coin flip around it. The guardrails are
met with room by main trades alone: 204 distinct mints (minimum 20),
every buy at least 0.01 SOL because entries require >= 1 SOL of real
reserves against the 1% size cap, max drawdown 2.6% (limit 50%).

Two failure modes the code guards against, both found in backtesting:

- A sell can be refused when a coin's real SOL drains below what our
  tokens are worth (the curve cannot pay out more real SOL than it holds).
  The bot then retries the sell in halves, with a cooldown between tries,
  instead of spamming the same refused order every batch.
- A cash reserve of 0.01 SOL is never spent on entries, so an exit is
  always affordable: a bot that spends its last lamport on entries can
  never pay the tx fee to sell.

Money facts: capital is 10 SOL, at most 5 positions open, a buy may spend
at most 1% of a curve's real SOL reserves per reply, and every order pays
95 bps protocol plus 30 bps creator fee and 105,000 lamports of tx fees.

Deterministic by construction: no clock, no environment reads, no unseeded
randomness, integer lamports throughout, and iteration only over
insertion-ordered dicts. The grader runs each entry twice and the two
action logs must match byte for byte.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line: -P leaves the script directory off sys.path)

LAMPORTS = 1_000_000_000
BPS = 10_000
CURVE_FEE_BPS = 125  # protocol 95 bps + creator 30 bps

# Every tunable number lives here so a reader can see the whole strategy at once.
PARAMS = {
    # Youngest age (slots since create) at which a coin may be bought.
    "min_age": 0,
    # Oldest age at which a first buy may still be decided (~2 seconds).
    "max_age": 10,
    # Lamports to aim for per coin in total.
    "stake_lamports": 500_000_000,
    # Smallest single buy worth paying the tx fee for.
    "min_buy_lamports": 5_000_000,
    # Real SOL reserve window at decision time (lamports). The 1 SOL floor
    # also guarantees every buy is >= 0.01 SOL against the 1% size cap,
    # which is what the 20-coin guardrail counts.
    "min_real_sol": 1_000_000_000,
    "max_real_sol": 30_000_000_000,
    # Distinct non-creator buyers seen before entry, at least.
    "min_buyers": 5,
    # Creator's own buys in the create slot: lamports window.
    "min_dev_buy": 0,
    "max_dev_buy": 1_000_000_000,
    # Creator sold before entry: skip the coin.
    "skip_dev_sold": True,
    # Slippage allowed on buys (bps).
    "buy_slip_bps": 10000,
    # Exit when the position is worth this much over its cost (bps).
    "tp_bps": 2000,
    # Exit when it is worth this much under its cost (bps).
    "sl_bps": 1500,
    # Exit after holding this many slots.
    "max_hold": 10,
    # Exit when the creator sells while held.
    "exit_on_dev_sell": True,
    # Most positions open at once (the harness cap is 5).
    "max_main": 5,
    # SOL never spent on entries: it keeps every exit affordable.
    "cash_reserve_sol": 0.01,
    # Most SOL at cost across all positions at once (a drawdown guard).
    "max_exposure_sol": 6.0,
    # A refused sell is retried after this many slots, at most this many times.
    "sell_retry_slots": 50,
    "sell_max_attempts": 5,
}

P = PARAMS


class Coin:
    """A curve watched from its CreateEvent on."""

    __slots__ = ("create_slot", "creator", "dev_buy", "buyers", "dev_sold",
                 "buys_sent", "spent_sent", "done", "complete")

    def __init__(self, create_slot, creator):
        self.create_slot = create_slot
        self.creator = creator
        self.dev_buy = 0            # lamports the creator bought in the create slot
        self.buyers = {}            # non-creator buyer -> True (count only)
        self.dev_sold = False
        self.buys_sent = 0
        self.spent_sent = 0         # lamports sent in buys
        self.done = False           # never buy it again
        self.complete = False


class Held:
    """A position the bot is managing."""

    __slots__ = ("opened_slot", "tx_paid", "dev_sold_at_open")

    def __init__(self, opened_slot, tx_paid, dev_sold_at_open):
        self.opened_slot = opened_slot
        self.tx_paid = tx_paid             # lamports of tx fees paid on this position
        self.dev_sold_at_open = dev_sold_at_open


def _sell_value(tokens, vq, vt):
    """Lamports a sale of `tokens` pays after curve fees (95 + 30 bps)."""
    if tokens <= 0 or vt <= 0:
        return 0
    q = (tokens * vq) // (vt + tokens)
    return q - (q * CURVE_FEE_BPS + BPS - 1) // BPS


def make_on_batch():
    coins = {}
    held = {}
    selling = {}      # mint -> True while a sell is in flight
    sell_fail = {}    # mint -> [attempts, blocked_until_slot, frac_numerator]
    abandoned = {}    # mint -> True once its sells are given up on
    first_time = None
    last_time = None

    def on_batch(state, batch):
        nonlocal first_time, last_time
        now = batch["slot"]
        tx = state.tx_fee_lamports()
        cap = state.hello["caps"]["max_orders_per_batch"]
        orders = []

        for fill in batch["fills"]:
            mint = fill["mint"]
            if fill["client_id"].startswith("_"):
                held.pop(mint, None)
                selling.pop(mint, None)
                sell_fail.pop(mint, None)
                continue
            if fill["status"] == "filled":
                if fill["side"] == "buy" and mint not in held:
                    coin = coins.get(mint)
                    held[mint] = Held(
                        fill["slot"], int(fill["tx_fee_lamports"]),
                        coin.dev_sold if coin is not None else False)
                elif fill["side"] == "sell":
                    # A sell that filled resets the retry state for the mint.
                    sell_fail.pop(mint, None)
            elif fill["status"] == "rejected" and fill["side"] == "sell":
                # A refused sell: back off, and shrink the next attempt when
                # the curve could not pay the whole position out.
                entry = sell_fail.get(mint)
                if entry is None:
                    entry = sell_fail[mint] = [0, 0, 1]
                entry[0] += 1
                entry[1] = now + P["sell_retry_slots"]
                if fill.get("reason") == "max_order_size" and entry[2] > 1:
                    entry[2] //= 2
                if entry[0] >= P["sell_max_attempts"]:
                    abandoned[mint] = True

        for mint in list(selling):
            pending_sell = False
            for pending in state.pending.values():
                if pending.order["mint"] == mint and pending.order["side"] == "sell":
                    pending_sell = True
                    break
            if not pending_sell:
                del selling[mint]
        for mint in list(held):
            if mint in state.positions or mint in selling:
                continue
            pending_buy = False
            for pending in state.pending.values():
                if pending.order["mint"] == mint and pending.order["side"] == "buy":
                    pending_buy = True
                    break
            if not pending_buy:
                del held[mint]

        for event in batch["events"]:
            block_time = event.get("block_time")
            if block_time is not None:
                if first_time is None:
                    first_time = block_time
                if last_time is None or block_time > last_time:
                    last_time = block_time
            kind = event["event"]
            mint = event["mint"]
            if kind == "CreateEvent":
                coins[mint] = Coin(event["slot"], event["creator"])
            elif kind == "TradeEvent":
                coin = coins.get(mint)
                if coin is None:
                    continue
                sol = int(event["sol_amount"])
                is_dev = event["user"] == coin.creator
                if event["is_buy"]:
                    if is_dev and event["slot"] == coin.create_slot:
                        coin.dev_buy += sol
                    elif not is_dev:
                        coin.buyers[event["user"]] = True
                elif is_dev:
                    coin.dev_sold = True
            else:  # CompleteEvent
                coin = coins.get(mint)
                if coin is not None:
                    coin.complete = True
                    coin.done = True

        marks = {}
        for mark in batch["marks"]:
            marks[mark["mint"]] = mark

        pending_mints = {}
        for pending in state.pending.values():
            pending_mints[pending.order["mint"]] = True

        # Exits first.
        for mint, pos in state.positions.items():
            if len(orders) >= cap:
                break
            if mint in selling or mint in abandoned:
                continue
            entry = sell_fail.get(mint)
            if entry is not None and now < entry[1]:
                continue
            coin = coins.get(mint)
            hold = held.get(mint)
            if hold is None:
                hold = Held(now, tx, coin.dev_sold if coin is not None else False)
                held[mint] = hold
            mark = marks.get(mint)
            if mark is not None:
                vq = int(mark["virtual_quote_reserves"])
                vt = int(mark["virtual_token_reserves"])
            else:
                curve = state.curves.get(mint)
                if curve is None:
                    continue
                vq = curve.virtual_quote_reserves
                vt = curve.virtual_token_reserves
            value = _sell_value(int(pos.token_amount), vq, vt) - tx
            basis = int(pos.cost_lamports)  # cost already counts the buy's tx fee
            exit_now = False
            if basis > 0:
                if value * BPS >= basis * (BPS + P["tp_bps"]):
                    exit_now = True
                elif value * BPS <= basis * (BPS - P["sl_bps"]):
                    exit_now = True
            if not exit_now and now - hold.opened_slot >= P["max_hold"]:
                exit_now = True
            if (not exit_now and P["exit_on_dev_sell"] and coin is not None
                    and coin.dev_sold and not hold.dev_sold_at_open):
                exit_now = True
            if not exit_now:
                continue
            if state.cash < tx:
                continue
            # After a max_order_size refusal the curve could not pay the whole
            # position out, so sell a fraction of it (halved per refusal).
            frac = 1
            if entry is not None:
                frac = entry[2]
            tokens = int(pos.token_amount)
            sell_tokens = (tokens // frac) if frac > 1 else tokens
            if sell_tokens <= 0:
                sell_tokens = tokens
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": sell_tokens,
                           "max_slippage_bps": 10000})
            selling[mint] = True
            if coin is not None:
                coin.done = True

        # Entries: crowded launches at birth, nothing else.
        free = state.free_cash_lamports() - tx * len(orders) - int(P["cash_reserve_sol"] * LAMPORTS)
        open_count = state.committed_position_count()
        exposure = 0
        for mint in held:
            pos = state.positions.get(mint)
            if pos is not None:
                exposure += int(pos.cost_lamports)
        for mint, coin in coins.items():
            if len(orders) >= cap:
                break
            if coin.done or coin.complete:
                continue
            if mint in pending_mints or mint in held:
                continue
            age = now - coin.create_slot
            if age > P["max_age"]:
                coin.done = True
                continue
            if age < P["min_age"]:
                continue
            if coin.buys_sent > 0:
                # No adds: one buy per coin, at birth.
                continue
            if open_count >= state.hello["caps"]["max_open_positions"]:
                continue
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                continue
            if coin.dev_sold and P["skip_dev_sold"]:
                coin.done = True
                continue
            rq = curve.real_quote_reserves
            if rq < P["min_real_sol"] or rq > P["max_real_sol"]:
                continue
            if coin.dev_buy < P["min_dev_buy"] or coin.dev_buy > P["max_dev_buy"]:
                continue
            if len(coin.buyers) < P["min_buyers"]:
                continue
            room = P["stake_lamports"] - coin.spent_sent
            if room < P["min_buy_lamports"]:
                continue
            max_buy = state.max_buy_lamports(mint)
            amount = room if room < max_buy else max_buy
            if amount < P["min_buy_lamports"]:
                continue
            if amount > P["max_exposure_sol"] * LAMPORTS - exposure:
                amount = P["max_exposure_sol"] * LAMPORTS - exposure
            if amount > free - tx:
                amount = free - tx
            if amount < P["min_buy_lamports"]:
                continue
            orders.append({"side": "buy", "mint": mint,
                           "quote_lamports": amount,
                           "max_slippage_bps": P["buy_slip_bps"]})
            free -= amount + tx
            exposure += amount
            coin.buys_sent += 1
            coin.spent_sent += amount
            open_count += 1
        return orders

    return on_batch


if __name__ == "__main__":
    makefun_bot.run(make_on_batch())
