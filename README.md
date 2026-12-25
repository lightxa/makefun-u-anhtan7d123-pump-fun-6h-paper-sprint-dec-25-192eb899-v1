# makefun-u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899-v1
[![make.fun · u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899.svg)](https://make.fun/bounty/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899?utm_source=github&utm_medium=readme&utm_campaign=u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)
[![rank](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899/lightxa/makefun-u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899-v1/rank.svg)](https://make.fun/bounty/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)
[![reward](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899/lightxa/makefun-u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899-v1/reward.svg)](https://make.fun/bounty/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899?utm_source=github&utm_medium=readme&utm_campaign=u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)

## Organic Crossing

A deterministic pump.fun paper-trading bot for the make.fun replay harness
(`agent-fun/replay/v2`, `pumpfun-replay/v2`), written in Python 3 with the
standard library only. The vendored `vendor/makefun_bot.py` is the kit SDK
shim that speaks the wire protocol; `main.py` is the strategy.

## Strategy

Most bonding-curve coins that sprint to several SOL of real reserves in
their first moments got there because the wallet that created them, and its
bundle, bought heavily. Those coins are usually dumped into the next buyer,
so chasing raw momentum buys the top of someone else's exit.

This bot instead buys one specific pattern, once per coin, on the batch
where it first appears:

- The coin crosses 8 SOL of real quote reserves within 300 slots of
  creation, and has not already blown past 24 SOL in that same slot.
- The creator wallet (the sender of the create transaction) has bought at
  most 0.8 SOL in total, so the demand is coming from other wallets.
- The creator has not sold at all, and cumulative sells are at most
  2.5 SOL, so nobody is distributing into the move yet.

Sizing respects the harness caps exactly: each buy is the smaller of the
per-batch size cap (1% of real reserves) and 0.6 SOL, never below
0.02 SOL, never more than five open positions, and free cash must cover
the buy plus the transaction fee. Buys allow 4000 bps of slippage over the
two-slot latency; sells allow any slippage, because exit certainty matters
more than exit price when a coin breaks.

Exits are always the full position, on the first of:

- 2.2x average entry price (take profit),
- 28% below average entry price (stop loss),
- 30% below the peak after reaching 1.6x entry (trailing stop),
- the creator wallet selling more than 0.2 SOL,
- a single sell larger than 8% of real reserves with price 8% under its
  peak (a whale leaving),
- real reserves halving from their peak while the position is not in
  profit,
- 2500 slots held without a 5% gain, or 40000 slots held at all.

A second, small-stake sleeve exists only for the qualification bar (a
round trip of at least 0.01 SOL on at least 20 coins, maximum drawdown
50%). It stays off while the distinct round-trip count is on pace for
about 24 coins over the window. If the count falls behind pace, it buys
6 SOL crossings with relaxed creator and sell-volume filters at most
0.05 SOL each, keeping one position slot free for the main sleeve; late
in the window, if qualification is still at risk, it relaxes further at
0.04 SOL each. A drawdown guard halts all buying and flattens everything
if marked equity ever falls 35% from its peak, well inside the limit.

The bot is fully deterministic: no clock, no network, no randomness, no
environment or file reads, so two executions produce identical orders.

## Run

The grader runs the entrypoint directly:

```sh
PYTHONHASHSEED=0 python3 -P -s main.py
```

It reads `hello`, `batch`, and `done` JSON lines on stdin and writes one
`reply` line per batch on stdout, per the `agent-fun/replay/v2` protocol.
Diagnostics, if any, belong on stderr; this bot prints none.

## License

MIT. See `LICENSE`. The vendored kit shim in `vendor/` is provided by the
competition kit for entrants to copy into their repositories.
