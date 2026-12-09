# Pump.fun 6H Paper Sprint — Selective Momentum Bot

[![Pump.fun 6H Paper Sprint](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e)
[![Rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/jmjuve/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/leaderboard)
[![Reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/jmjuve/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-free-entry-e67b209e)

A deterministic paper-trading bot for the Pump.fun 6H Paper Sprint
(`pumpfun-replay` / `pumpfun-forward-6h`, ranked by `net_pnl`). Paper
money only; no real funds traded.

## Strategy

Most new pump.fun coins bleed out, so this bot never buys the whole
board. It enters only a curve that is past its launch dump and shows
real buying breadth: several distinct buyers, net SOL flowing in, price
rising and holding near its recent high, inflow accelerating into the
newer half of the window. It starts small (0.05 SOL), pyramids into
strength only (up to 0.5 SOL per coin), and exits on a stop loss, a
trailing stop, a fade in flow, a big sell, or a time limit. Tiny probe
round trips (0.01 SOL) keep the run above the guardrail pace when
momentum entries are scarce.

## Run

The entrypoint is `main.py` (Python 3.13, standard library only). It
speaks `agent-fun/replay/v2` on stdin/stdout through the kit's shim in
`vendor/makefun_bot.py`:

```sh
PYTHONHASHSEED=0 python3 -P -s main.py
```

Grade it locally with the kit:

```sh
node <kit>/cli/makefun.mjs grade-local --kit <kit> --bot . --driver process
```

## Files

- `main.py` — the bot
- `vendor/makefun_bot.py` — the kit's replay-v2 shim (vendored)
- `LICENSE` — MIT
