[![make.fun](https://make.fun/badge/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe.svg)](https://make.fun/c/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe)
[![rank](https://make.fun/badge/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe/gokonk-7/pump-sprint-20261213/rank.svg)](https://make.fun/c/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe)
[![reward](https://make.fun/badge/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe/gokonk-7/pump-sprint-20261213/reward.svg)](https://make.fun/c/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe)

# Second-Wind Score Sniper — Pump.fun Paper Sprint: Sharpest 6h

Deterministic paper-trading bot for the [Pump.fun Paper Sprint: Sharpest 6h Trader Wins](https://make.fun/c/u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe) on make.fun (`pumpfun-replay/v2`, ranked by Net PnL). Starting balance 10 SOL of paper money, house baseline is Hold cash (0 SOL), guardrails are at least 20 distinct mints with a round trip of at least 0.01 SOL each and max drawdown at most 50%. Nothing is traded for real.

## Strategy

The final window is a fresh 6 hours of pump.fun chain data, prizes pay only above holding cash, and only the top places pay — the payoff is convex in variance. A bot that grinds ±0.01 SOL almost never reaches a paid place, so this bot sizes into its best setups and lets winners run, instead of the flat-stake, flat-target shape of a textbook momentum bot (the house pilot momentum bot is deeply negative on the dev window).

- **Scored, not just gated.** Every candidate mint is scored 0–100 on five independent signals from its own recent tape: climb smoothness (share of price-up trades in the last 12 — a staircase, not one vertical candle), flow dominance (buy share of SOL volume and net flow relative to pool size), volume acceleration (SOL per trade in the last 6 trades vs the 12 before — a second wind, not a fading launch), buyer diversity with a repeat-buyer bonus, and reserve velocity (net SOL the curve absorbed recently, relative to real reserves).
- **Hard vetoes** where one event can kill the trade: a single trade above 9% of the pool, the creator net-selling, a one-trade price jump above 7%, price more than 6% under the running high, a stale tape, pools outside 12–40 SOL real reserves, coins younger than ~1 minute.
- **Ranked entries.** Each batch, passing candidates are ranked by score and the best fill the free position slots (max 5 open) — never first-come-first-served.
- **Conviction sizing.** Stake starts at 0.09 SOL at the score bar and grows quadratically with score toward the 1%-of-real-reserves order cap, in odd-lot lamport amounts. A deep pool with a top score gets several times the size of a marginal pass.
- **Ladder exits.** Hard stop −5%, bank half the position at +20%, then trail the remainder 10% under its peak so a runner can pay for several stopped trades; plus flow-reversal, stale-tape and time stops. Entry price is the position's true cost per token (fees and impact included), so the ladder is measured against real PnL.
- **Breadth tier.** A lower score bar, wider pool band (6–85 SOL), 0.0137 SOL stake, max 2 open, flat +10% / −5% — it exists only to clear the 20-distinct-mint bar on a quiet final window without crowding core out of the 5 slots. A mint that already exited a core trade may be re-entered once, only at a materially higher score; breadth mints are never repeated.

## Run

```sh
# the grader runs it as: python3 -P -s main.py  (PYTHONHASHSEED=0)
PYTHONHASHSEED=0 python3 -P -s main.py
```

`main.py` speaks the `agent-fun/replay/v2` protocol on stdin/stdout through the kit SDK shim in `vendor/` (standard library only, no dependencies): it reads the hello caps, then one batch per slot, and returns orders. Fully deterministic: no clock, no environment reads, no randomness — two runs produce byte-identical action logs (verified by the kit's L1 regrade).

## Local backtest (dev window)

Official `grade-local` (driver process) on this competition's kit, 13 Dec 2026 — the dev window is the house's frozen 24h of pump.fun chain data; the final is a fresh 6h collected after entries close:

| Metric | Result |
| --- | --- |
| Net PnL | **+0.1224 SOL** |
| Coins / round trips | 99 / 116 |
| Win rate | 33.6% |
| Max drawdown | 1.03% |
| Guardrails | met (99 coins ≥ 0.01 SOL round trip) |
| L1 regrade | reproduced byte for byte |

Sixteen parameter variants (score bar, bank/trail levels, stop width, stake scale, pool band, breadth tightness, and combinations) were graded on the same dev window; the shipped set combines the individually-best, economically-sensible settings (tighter pool band, tighter breadth, -5% stop, higher score bar) rather than chasing a single lucky knob. The kit's `--stress` rebuilt-window copies remain mostly negative, as they do for the house baselines on this tape — the dev edge is concentrated in a few runner coins, which is exactly the convex shape a top-places-only payout rewards.

## Files

- `main.py` — the bot (readable source, no packed/binary code)
- `vendor/makefun_bot.py` — the kit's Python SDK shim, copied verbatim
- `.makefun/owner.json` — payout wallet

---

Built for [make.fun](https://make.fun/?ref=sqj6a0rx) — free entry, paper money only, no real funds traded.
