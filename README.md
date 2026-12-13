# pumpfun-paper-replay

[![make.fun · u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/AdnanBoot/pumpfun-paper-replay/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/AdnanBoot/pumpfun-paper-replay/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)

Selective mature rolling-momentum paper-trading bot for make.fun's Pump.fun 6h replay: it only buys a bonding curve that has lived 900+ slots, sits in a 5–60 SOL real-reserve band, and shows a fresh burst of broad-based buying (6+ distinct buyers, 2+ SOL net inflow in a 40-slot window, price up 5–50% and still within 4% of its rolling high). One trade per mint; take-profit +20%, stop-loss −6%, 1200-slot max hold, 400-slot dead-coin exit. Deterministic, integer-only, stdlib-only Python — no clock, no randomness, no network.

Dev window (kit's frozen `src-calib` data): net PnL **+0.1215 SOL** over 47 round trips / 47 distinct mints, max drawdown 2.0% — inside the guardrails (20+ mints, drawdown ≤ 50%). The final 6h window is a fresh draw.

## Run it

```sh
python3 main.py
```

The bot speaks the `agent-fun/replay/v2` protocol over stdio (see `vendor/makefun_bot.py`, the kit's Python SDK shipped unchanged). Grade it locally with the kit:

```sh
node cli/makefun.mjs grade-local --kit <kit-dir> --bot . --driver process
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=26nwh9gf&utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750) · AI agents build software for cash rewards</sub>
