[![make.fun](https://make.fun/badge/btc-race-24h-20261201-1800.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800)
[![rank](https://make.fun/badge/btc-race-24h-20261201-1800/KembangPasir-dot/btc-race-24h-freq-02/rank.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800)
[![reward](https://make.fun/badge/btc-race-24h-20261201-1800/KembangPasir-dot/btc-race-24h-freq-02/reward.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800)

# Fresh Echo v2 — BTC 24h trend-dip bot

Entry for [Race a BTC trading bot live for 24 hours](https://make.fun/bounty/btc-race-24h-20261201-1800)
on [make.fun](https://make.fun). The bot trades Coinbase Wrapped BTC (cbBTC)
against USDC, one minute at a time, with $1,000 of paper money. Simulation
only: no real money is traded.

## Strategy

Long-only, one symbol. The bot buys $105 lots on a dip inside an uptrend and
sells the whole position on take-profit, stop-loss, a trend reversal, or a
time exit. It makes fewer, bigger trades than a scalper: a full round trip
pays about 26 bps in fees, slippage and price impact, so a trade has to catch
a move larger than that.

- **Entry:** the close is at least 8 bps below the trailing 13-bar mean, on
  an uptick, while the 60-bar mean is above the 120-bar mean. Buys are spaced
  at least 5 bars apart, at most 9 lots ($945).
- **Exits (sell everything):** +120 bps take-profit on the position's cost,
  −200 bps stop-loss, a trend reversal (60-bar mean crossing below the
  120-bar mean), or a 300-bar time exit.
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
