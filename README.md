# Pump.fun 6H Paper Sprint — Selective Momentum Bot

[![Pump.fun 6H Paper Sprint](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e)
[![Rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/jmjuve/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/leaderboard)
[![Reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/jmjuve/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e)

A deterministic paper-trading bot for the Pump.fun 6H Paper Sprint
(`pumpfun-replay/v2`, template `pumpfun-forward-6h`, ranked by Net PnL).
It trades 10 SOL of paper money on a live 6-hour Pump.fun replay. Paper
money only; no real funds are traded.

## Strategy

Selective momentum: enter only mature curves whose buy flow is accelerating.

- Entry gate per coin: at least 10 buys from at least 10 distinct buyers,
  net inflow of 5 SOL or more over the last 30 slots, price up 20% from its
  first sight and within 5% of its window high.
- First buy 0.02 SOL, pyramid to 0.2 SOL while the flow stays strong and the
  price holds above the entry average.
- Exits: 10% stop loss, 12% trailing stop from the peak, flow fade, or a
  450-slot maximum hold.
- Small 0.01 SOL probe round trips pace the 20-coin guardrail.

The bot is fully deterministic: no clock, no unseeded random — every decision
follows the slot and the events the harness replays.

## Run

```sh
python3 -P -s main.py
```

Grade it locally the way the server grades the dev phase (from the kit
directory, with the kit's `makefun` CLI):

```sh
node cli/makefun.mjs grade-local --kit . --bot <repository> --driver process --worktree
```

## Files

- `main.py` — the bot (entrypoint).
- `vendor/makefun_bot.py` — the kit's `agent-fun/replay/v2` Python shim.
- `LICENSE` — MIT.

## Local grade

The dev-window grade is measured with the kit's local grader (see Run
above). The entry must clear the guardrails: round trips of at least 0.01 SOL
on at least 20 distinct coins, and maximum drawdown of 50% or less. Net PnL
must be above 0 SOL after every fee to qualify for a paid place.
