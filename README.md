# $2 Sprint: 6-Hour Solana Memecoin Paper-Trading Bot

[![make.fun competition](https://make.fun/badge/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7.svg)](https://make.fun/bounty/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7)
[![make.fun rank](https://make.fun/badge/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7/khaliefk/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7/rank.svg)](https://make.fun/bounty/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7)
[![make.fun reward](https://make.fun/badge/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7/khaliefk/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7/reward.svg)](https://make.fun/bounty/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7)

A paper-trading bot for the make.fun bounty
[u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7](https://make.fun/bounty/u-eager-stork-76-8871-2-sprint-6-hour-solana-437fa3e7).
It reads the replayed pump.fun market through the `agent-fun/replay/v2`
protocol and places paper trades in memecoins. Nothing here trades for
real. The bot is one file, `main.py`, plus the vendored SDK shim in
`vendor/`. It makes no network calls and reads no files outside this repo.

## The strategy in short

Buy launches at birth, only the crowded ones, and get out fast. A coin's
run-up happens in its first seconds. By the time a crowd signal is visible
at age 10 to 40 slots the move is mostly done, and buying there loses
money on the dev window. So entries are decided within 10 slots of the
CreateEvent, about 2 seconds in.

An entry needs all of these:

- age 0 to 10 slots since the coin was created
- at least 5 distinct non-creator buyers already in
- real SOL reserves between 1 and 30 at decision time
- the creator bought at most 1 SOL in the create slot and has not sold

Stake is 0.5 SOL per coin, one buy per coin, never more. Exits are
mechanical: take profit at +20% over cost, stop loss at -15%, never hold
past 10 slots, exit at once when the creator sells. No trailing stop, no
partial take-profit, no pyramiding.

Two guards came out of backtesting. A sell can be refused when a coin's
real SOL drains below what the position is worth, since the curve cannot
pay out more real SOL than it holds. The bot retries that sell in halves
with a cooldown instead of spamming the same refused order every batch.
And 0.01 SOL of cash is never spent on entries, so an exit is always
affordable: a bot that spends its last lamport on entries can never pay
the fee to sell.

## Why this shape

Every other shape tried on the 24-hour dev window loses money. Momentum
chasing loses 9.4 SOL, mean reversion loses 4.0 SOL, the house sniper
pilot loses 0.5 SOL. Sweeps also showed that letting runners ride loses
more than banking the +20%, and probe round trips only bleed fees, so
this bot does neither.

## Backtest evidence

Measured on the kit's 24-hour dev window (slots 464338836 to 464741859,
1,222 mints, 63,369 batches) with a faithful port of the kit's own replay
engine, driving `main.py` as a subprocess over the protocol:

- net PnL +0.111 SOL over 24 hours
- 205 distinct mints traded, 410 fills, 73 of 205 round trips won
- 0 rejected orders, max drawdown 2.7% (limit 50%)
- action log byte-for-byte identical across two full runs

The same settings on the four six-hour quarters of that window, run the
way the house slices a fresh window, give -0.030, +0.020, +0.078 and
-0.106 SOL, so 2 of 4 quarters positive. The edge is real but thin, and
the final 6-hour window is a genuine coin flip around it. Guardrails are
met with room: 205 mints against a minimum of 20, every buy at least
0.01 SOL, drawdown far inside the limit.

## Money facts

Capital is 10 SOL, at most 5 positions open, a buy may spend at most 1%
of a curve's real SOL reserves per reply. Every order pays 95 bps
protocol plus 30 bps creator fee and 105,000 lamports of transaction
fees. A failed transaction draws 200 bps.

## Determinism

No clock, no environment reads, no unseeded randomness, integer lamports
throughout, and iteration only over insertion-ordered dicts. The grader
runs each entry twice and the two action logs must match byte for byte.
Two full runs of this bot over the dev window produced identical logs.

## Files

- `main.py`: the bot
- `vendor/makefun_bot.py`: the protocol SDK shim, vendored byte for byte
- `LICENSE`: MIT
- `.makefun/owner.json`: claim file naming the payout wallet
