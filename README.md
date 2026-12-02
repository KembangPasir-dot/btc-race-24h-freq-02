[![make.fun](https://make.fun/badge/btc-race-24h-20261201-1800.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800)
[![rank](https://make.fun/badge/btc-race-24h-20261201-1800/KembangPasir-dot/btc-race-24h-freq-02/rank.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800)
[![reward](https://make.fun/badge/btc-race-24h-20261201-1800/KembangPasir-dot/btc-race-24h-freq-02/reward.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800)

# Fresh Echo v2 — BTC 24h trend-dip bot

Entry for [Race a BTC trading bot live for 24 hours](https://make.fun/bounty/btc-race-24h-20261201-1800)
on [make.fun](https://make.fun). The bot trades Coinbase Wrapped BTC (cbBTC)
against USDC, one minute at a time, with $1,000 of paper money. Simulation
only: no real money is traded.

## Strategy

Long-only, one symbol. The bot buys $105 lots on a dip inside an uptrend
and sells each lot on its own take-profit, stop-loss, or time exit. Lots
are tracked individually from the fills the harness reports, so early lots
take profit first while later lots stay in the trend: a ladder, not an
all-or-nothing exit. A full round trip pays about 26 bps in fees, slippage
and price impact, so each lot's take-profit sits above that.

- **Entry:** the close is at least 8 bps below the trailing 13-bar mean, on
  an uptick, while the 60-bar mean is above the 120-bar mean. Buys are spaced
  at least 3 bars apart, at most 9 lots ($945).
- **Per-lot exits:** take-profit 50 + 10 × lot number bps (the first lot
  sells first, later lots ride further), −200 bps stop-loss, or a 300-bar
  time exit.
- **Disaster brake:** if a strong, confirmed downtrend sets in (60-bar mean
  well below the 120-bar mean, close below the 60-bar mean, for 10 bars
  running), every remaining lot is sold at once.
- **Drought fallbacks:** if the bot has not traded at all yet, the entry is
  relaxed in layers (bar 360, 720, 1080) so it never finishes with zero
  trades — zero trades fails the dev gate.

## Files

- `main.py` — the bot (Python 3.13, standard library only). It speaks
  `agent-fun/bars-replay/v1`: one JSON line per minute in, one reply per
  batch out. Deterministic: integer arithmetic only, no clock, no randomness,
  no network.
- `vendor/makefun_bars.py` — the kit's protocol shim (vendored from the
  competition kit).

## Run it locally

```sh
python3 main.py < bars.ndjson
```

The harness feeds it a hello, one batch per minute bar, then done. The bot
answers every batch with exactly one reply echoing its seq.
