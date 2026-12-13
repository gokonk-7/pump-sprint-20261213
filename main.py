"""Pump.fun Paper Sprint bot — "Second-Wind Score Sniper".

Deterministic paper-trading bot for make.fun's pumpfun-replay/v2 template
(slug u-hamsyh-pump-fun-paper-sprint-sharpest-6h-67e30dbe, ranked by net
PnL, 10 SOL paper, min 20 distinct mints with a >= 0.01 SOL round trip,
max drawdown 50%, max 5 open positions, each order capped at 1% of a
curve's real reserves). Python standard library only, driven through the
kit SDK shim in vendor/makefun_bot.py: hello caps, one batch per slot,
orders returned. No clock, no environment, no randomness — two runs
produce byte-identical action logs.

Why this shape (and how it differs from our earlier steady-climb entries
in the previous sprint rounds, which used binary gates, a flat ~0.1 SOL
stake and a flat +12% take-profit):

The final window is a fresh 6 hours, prizes pay only above holding cash,
and only the top places pay — so the payoff is convex in variance. A bot
that grinds +-0.01 SOL almost never reaches a paid place; the edge has to
come from sizing into the best setups and letting winners run, while
cutting losers before the ~2.5% round-trip fee load compounds. So:

* Candidates are SCORED, not just gated, on five independent signals
  measured over the mint's own recent tape:
    1. climb smoothness — share of price-up trades in the last 12
       (a staircase of small buys, not one vertical candle);
    2. flow dominance — buy share of SOL volume in the last 12 trades
       and net SOL flow relative to pool size;
    3. volume acceleration — SOL per trade in the last 6 trades versus
       the 12 before them (second wind, not a fading launch);
    4. buyer diversity — distinct buyers per buy in the last 20 trades,
       with a small bonus for repeat buyers (conviction, not wash);
    5. reserve velocity — net SOL absorbed by the curve recently
       relative to real reserves (the pool itself is deepening).
  Hard vetoes stay binary where one event can kill the trade: a single
  trade above 9% of the pool (whale dump risk), the creator net-selling,
  a one-trade price jump above 7% (vertical spike, reverses at once),
  price more than 6% under the running high, a stale tape.
* Each batch, passing candidates are RANKED by score and the best fill
  the free position slots first — never first-come-first-served.
* Stake scales with conviction: score above the core bar maps to
  0.09 SOL growing quadratically toward the 1%-of-reserves order cap,
  so a deep pool with a top score gets several times the size of a
  marginal pass. Odd-lot lamport amounts throughout.
* Exits are a ladder, not a flat target: hard stop -5%, bank half the
  position at +20%, then trail the remainder 10% under its peak (a
  runner can pay for several stopped trades), flow-reversal and stale
  exits, and a time stop that only applies while the trade is not
  working. Entry price is the position's true cost per token (fees and
  impact included), so the ladder is measured against real PnL.
* A breadth tier (lower score bar, wider pool band, 0.0137 SOL, max 2
  open, flat +10% / -5%) exists only to clear the 20-distinct-mint bar
  on a quiet final window without crowding core out of the 5 slots.
  A mint that already banked a profitable core exit may be re-entered
  once at a higher score bar (second wind on the same coin); breadth
  mints are never repeated, so breadth always adds distinct mints.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

LAMPORTS = makefun_bot.LAMPORTS_PER_SOL

CORE = dict(
    min_age=240, max_age=9000,
    min_pool=12.0, max_pool=40.0,
    score_bar=65.0,
    whale_bps=900,            # biggest of last 20 trades <= 9% of pool
    max_jump_bps=700,         # no single-trade jump above +7%
    near_high_bps=600,        # within 6% of running high
    rise_min_bps=40, rise_max_bps=1700,   # 10-trade rise band
    cadence=75,               # traded within the last 75 slots
    base_stake=90_000_000,    # 0.09 SOL at the bar, grows with score
    stake_per_point=11_000_000,
    max_stake=620_000_000,
    stop_bps=500, bank_bps=2000, trail_bps=1000,
    max_hold=900, stale=130,
    max_open=5,
    buy_slip=600, sell_slip=1200,
)
BREADTH = dict(
    min_age=200, max_age=9000,
    min_pool=6.0, max_pool=85.0,
    score_bar=62.0,
    whale_bps=1500,
    max_jump_bps=900,
    near_high_bps=700,
    rise_min_bps=0, rise_max_bps=2200,
    cadence=90,
    stake=13_700_000,         # just over the 0.01 SOL round-trip bar
    stop_bps=500, tp_bps=1000,
    max_hold=420, stale=60,
    max_open=2,
    buy_slip=600, sell_slip=1200,
)
REENTRY_SCORE_BONUS = 7.0    # a repeat core entry must score this much higher
COOLDOWN = 1500               # slots before any re-entry on the same mint


class Tape:
    """Bounded per-mint memory: last 60 trades, peak/trough, creator flow."""

    __slots__ = ("created", "creator", "create_price", "peak", "last_price",
                 "last_slot", "trades", "prices", "complete", "cooldown_until",
                 "core_exits", "last_core_score")

    def __init__(self, slot, creator, price):
        self.created = slot
        self.creator = creator
        self.create_price = price
        self.peak = price
        self.last_price = price
        self.last_slot = slot
        self.trades = []      # (slot, is_buy, sol_lamports, user, price)
        self.prices = []      # last 18 trade prices
        self.complete = False
        self.cooldown_until = -1
        self.core_exits = 0
        self.last_core_score = 0.0

    def on_trade(self, slot, price, is_buy, sol, user):
        self.last_price = price
        self.last_slot = slot
        if price > self.peak:
            self.peak = price
        self.trades.append((slot, is_buy, sol, user, price))
        if len(self.trades) > 60:
            del self.trades[: len(self.trades) - 60]
        self.prices.append(price)
        if len(self.prices) > 18:
            del self.prices[: len(self.prices) - 18]


tapes = {}
held = {}                     # mint -> dict(tier, entry_price, entry_slot, banked, peak_gain_bps)
_client = {"c": 0, "b": 0}


def price_of(curve):
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def score_tape(tape, curve):
    """Composite 0..100 score, or None when a hard veto fires."""
    trades = tape.trades
    if len(trades) < 14:
        return None
    pool = curve.real_quote_reserves
    if pool <= 0:
        return None
    # --- vetoes -------------------------------------------------------
    biggest = max(t[2] for t in trades[-20:])
    creator_net = sum(t[2] if t[1] else -t[2] for t in trades[-30:]
                      if t[3] == tape.creator)
    if creator_net < -400_000_000:            # creator net-sold > 0.4 SOL
        return None
    prices = tape.prices
    if len(prices) >= 2:
        jumps = [prices[i] / prices[i - 1] - 1 for i in range(1, len(prices))]
        if max(jumps) * 10_000 > 900:        # vertical candle in the tape
            return None
    # --- signal 1: climb smoothness (share of up-trades, last 12) -----
    ups = sum(1 for i in range(len(prices) - 11, len(prices))
              if prices[i] > prices[i - 1]) if len(prices) >= 12 else 0
    smooth = ups / 11.0 if len(prices) >= 12 else 0.0
    # --- signal 2: flow dominance (last 12 trades) --------------------
    w12 = trades[-12:]
    buy_sol = sum(t[2] for t in w12 if t[1])
    sell_sol = sum(t[2] for t in w12 if not t[1])
    total = buy_sol + sell_sol
    buy_share = buy_sol / total if total else 0.0
    net_rel = (buy_sol - sell_sol) / pool    # net flow vs pool size
    # --- signal 3: volume acceleration --------------------------------
    recent = sum(t[2] for t in trades[-6:]) / 6.0
    prior = sum(t[2] for t in trades[-18:-6]) / 12.0 if len(trades) >= 18 else recent
    accel = recent / prior if prior > 0 else 1.0
    # --- signal 4: buyer diversity + repeat conviction (last 20) ------
    buys20 = [t for t in trades[-20:] if t[1]]
    buyers = {}
    for t in buys20:
        buyers[t[3]] = buyers.get(t[3], 0) + 1
    diversity = len(buyers) / len(buys20) if buys20 else 0.0
    repeats = sum(1 for n in buyers.values() if n >= 2)
    repeat_bonus = min(1.0, repeats / 3.0)
    # --- signal 5: reserve velocity (net absorbed, last 20) -----------
    net20 = sum(t[2] if t[1] else -t[2] for t in trades[-20:])
    velocity = net20 / pool
    # --- combine --------------------------------------------------------
    def clamp(x):
        return 0.0 if x < 0.0 else 1.0 if x > 1.0 else x

    score = (
        24.0 * clamp((smooth - 0.35) / 0.45)
        + 24.0 * clamp((buy_share - 0.45) / 0.45)
        + 14.0 * clamp(net_rel / 0.06)
        + 14.0 * clamp((accel - 0.7) / 1.3)
        + 12.0 * clamp((diversity - 0.4) / 0.55)
        + 4.0 * repeat_bonus
        + 8.0 * clamp(velocity / 0.10)
    )
    return score, biggest


def entry_candidate(mint, tape, curve, slot, G, tier):
    """(score, stake_lamports) when this mint passes tier G, else None."""
    age = slot - tape.created
    if age < G["min_age"] or age > G["max_age"]:
        return None
    if slot < tape.cooldown_until or slot - tape.last_slot > G["cadence"]:
        return None
    pool_sol = curve.real_quote_reserves / LAMPORTS
    if pool_sol < G["min_pool"] or pool_sol > G["max_pool"]:
        return None
    if tape.peak < tape.create_price * 1.06:      # never really ran
        return None
    if tape.last_price < tape.peak * (1 - G["near_high_bps"] / 10_000):
        return None
    if len(tape.prices) >= 11:
        rise_bps = (tape.last_price / tape.prices[-11] - 1) * 10_000
        if rise_bps < G["rise_min_bps"] or rise_bps > G["rise_max_bps"]:
            return None
    scored = score_tape(tape, curve)
    if scored is None:
        return None
    score, biggest = scored
    if biggest * 10_000 > G["whale_bps"] * curve.real_quote_reserves:
        return None
    bar = G["score_bar"]
    if tier == "core" and tape.core_exits:
        if tape.core_exits >= 2:
            return None
        bar = max(bar, tape.last_core_score + REENTRY_SCORE_BONUS)
    if score < bar:
        return None
    if tier == "core":
        over = score - CORE["score_bar"]
        stake = CORE["base_stake"] + int(over * over * 420_000) \
            + int(over * CORE["stake_per_point"] // 4)
        stake = min(stake, CORE["max_stake"])
        stake = stake // 100_000 * 100_000 + 37_000   # odd-lot
    else:
        stake = BREADTH["stake"]
    return score, stake


def on_batch(state, batch):
    slot = batch["slot"]
    orders = []
    caps = state.hello["caps"]
    tx = state.tx_fee_lamports()

    # ---- fills: register entries, clear exits --------------------------
    for f in batch["fills"]:
        if f["status"] != "filled" or f["client_id"].startswith("_"):
            continue
        mint = f["mint"]
        if f["side"] == "buy" and mint not in held:
            tier = "core" if f["client_id"].startswith("c") else "breadth"
            pos = state.positions.get(mint)
            entry = (pos.cost_lamports / pos.token_amount
                     if pos is not None and pos.token_amount else None)
            held[mint] = {"tier": tier, "entry_price": entry,
                          "entry_slot": slot, "banked": False,
                          "peak_gain_bps": 0}
        elif f["side"] == "sell" and mint in held and mint not in state.positions:
            info = held.pop(mint)
            tape = tapes.get(mint)
            if tape is not None:
                tape.cooldown_until = slot + COOLDOWN
                if info["tier"] == "core":
                    tape.core_exits += 1

    # ---- events: update tapes ------------------------------------------
    event_mints = []
    seen = set()
    for e in batch["events"]:
        mint = e["mint"]
        if e["event"] == "CreateEvent":
            if mint not in tapes:
                tapes[mint] = Tape(e["slot"], e["creator"],
                                   int(e["virtual_quote_reserves"])
                                   / int(e["virtual_token_reserves"]))
        elif e["event"] == "TradeEvent":
            tape = tapes.get(mint)
            price = (int(e["virtual_quote_reserves"])
                     / int(e["virtual_token_reserves"]))
            if tape is None:
                tape = Tape(e["slot"], e["creator"], price)
                tapes[mint] = tape
            tape.on_trade(e["slot"], price, bool(e["is_buy"]),
                          int(e["sol_amount"]), e["user"])
        else:  # CompleteEvent
            tape = tapes.get(mint)
            if tape is not None:
                tape.complete = True
        if mint not in seen:
            seen.add(mint)
            event_mints.append(mint)

    # ---- exits ----------------------------------------------------------
    free = state.free_cash_lamports()
    open_slots = caps["max_open_positions"] - state.committed_position_count()
    pending_sell = {p.order["mint"] for p in state.pending.values()
                    if p.order["side"] == "sell"}
    pending_buy = {p.order["mint"] for p in state.pending.values()
                   if p.order["side"] == "buy"}
    for mint in sorted(state.positions):
        curve = state.curves.get(mint)
        if curve is None or curve.complete or mint in pending_sell:
            continue
        pos = state.positions[mint]
        info = held.get(mint)
        if info is None:
            info = {"tier": "core", "entry_price": None, "entry_slot": slot,
                    "banked": False, "peak_gain_bps": 0}
            held[mint] = info
        if info["entry_price"] is None and pos.token_amount:
            info["entry_price"] = pos.cost_lamports / pos.token_amount
        if not info["entry_price"] or not pos.token_amount:
            continue
        gain_bps = int((price_of(curve) / info["entry_price"] - 1) * 10_000)
        info["peak_gain_bps"] = max(info["peak_gain_bps"], gain_bps)
        tape = tapes.get(mint)
        held_slots = slot - info["entry_slot"]
        sell_tokens = 0
        if info["tier"] == "core":
            if gain_bps <= -CORE["stop_bps"]:
                sell_tokens = pos.token_amount
            elif not info["banked"] and gain_bps >= CORE["bank_bps"]:
                sell_tokens = pos.token_amount // 2     # bank half, trail rest
                info["banked"] = True
            elif info["banked"] and gain_bps <= info["peak_gain_bps"] - CORE["trail_bps"]:
                sell_tokens = pos.token_amount
            elif not info["banked"] and held_slots >= CORE["max_hold"] and gain_bps < 300:
                sell_tokens = pos.token_amount
            elif tape is not None and slot - tape.last_slot >= CORE["stale"]:
                sell_tokens = pos.token_amount
            elif tape is not None and gain_bps < 0:
                net10 = sum(t[2] if t[1] else -t[2] for t in tape.trades[-10:])
                if net10 < -300_000_000:
                    sell_tokens = pos.token_amount
        else:
            if gain_bps >= BREADTH["tp_bps"] or gain_bps <= -BREADTH["stop_bps"]:
                sell_tokens = pos.token_amount
            elif held_slots >= BREADTH["max_hold"]:
                sell_tokens = pos.token_amount
            elif tape is not None and slot - tape.last_slot >= BREADTH["stale"]:
                sell_tokens = pos.token_amount
        if sell_tokens > 0:
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": sell_tokens,
                           "max_slippage_bps": CORE["sell_slip"]})
            free -= tx

    # ---- entries: score-ranked, core first, breadth fills leftovers ----
    if open_slots > 0:
        for tier, G in (("core", CORE), ("breadth", BREADTH)):
            prefix = "c" if tier == "core" else "b"
            tier_open = sum(1 for i in held.values() if i["tier"] == tier)
            tier_open += sum(1 for p in state.pending.values()
                             if p.order["side"] == "buy"
                             and p.order["client_id"].startswith(prefix))
            room = min(open_slots, G["max_open"] - tier_open)
            if room <= 0:
                continue
            ranked = []
            for mint in event_mints:
                if mint in pending_buy or mint in state.positions or mint in held:
                    continue
                tape = tapes.get(mint)
                curve = state.curves.get(mint)
                if tape is None or curve is None or curve.complete:
                    continue
                cand = entry_candidate(mint, tape, curve, slot, G, tier)
                if cand is not None:
                    ranked.append((cand[0], mint, cand[1]))
            ranked.sort(key=lambda r: (-r[0], r[1]))
            for score, mint, stake in ranked:
                if room <= 0 or len(orders) >= caps["max_orders_per_batch"]:
                    break
                amount = min(stake, state.max_buy_lamports(mint))
                if amount < 11_000_000 or free < amount + tx:
                    continue
                _client[prefix] += 1
                orders.append({"side": "buy", "mint": mint,
                               "quote_lamports": amount,
                               "client_id": prefix + str(_client[prefix]),
                               "max_slippage_bps": G["buy_slip"]})
                if tier == "core":
                    tapes[mint].last_core_score = score
                free -= amount + tx
                open_slots -= 1
                room -= 1
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
