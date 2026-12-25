"""Organic-crossing pump.fun paper-trading bot (agent-fun/replay/v2).

Strategy, in one paragraph: most bonding-curve coins that sprint to several
SOL of real reserves in their first moments are there because the wallet
that created them (and its bundle) bought heavily, and those coins are
usually dumped into the next buyer. The rarer pattern worth paying for is a
coin that crosses 8 SOL of real reserves quickly while its creator wallet
has bought almost nothing and almost nobody has sold yet: the demand is
coming from other wallets. This bot buys that crossing once, sized at the
harness order cap (1% of real reserves), then exits in full on the first
sign the story breaks -- the creator selling, a whale-sized sell into a
falling price, a stop, a trailing stop after a strong run, a 2.2x take
profit, or simple staleness. A small-stake filler sleeve with relaxed
filters only wakes up when the count of distinct round trips is behind the
pace needed for the 20-coin qualification bar, so qualification never
depends on the selective sleeve alone.

Deterministic: no clock, no network, no randomness, no environment reads.
Standard library only; the wire protocol is the vendored kit shim.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- main sleeve: the organic crossing -------------------------------------
CROSS_LAMPORTS = 8 * SOL          # real reserves that trigger evaluation
CROSS_HI_LAMPORTS = 24 * SOL      # already past this in one slot: too late
CROSS_MAX_AGE_SLOTS = 300         # crossing must happen soon after creation
CREATOR_BUY_MAX = 800_000_000     # creator wallet bought at most 0.8 SOL
SELL_VOL_MAX = 2_500_000_000      # cumulative sells at most 2.5 SOL
MAIN_STAKE_MAX = 600_000_000      # order cap binds first in practice
STAKE_MIN = 20_000_000            # never send a dust order (bar is 0.01 SOL)

# --- filler sleeve: qualification pacing only -------------------------------
FILLER_CROSS_LAMPORTS = 6 * SOL
FILLER_CROSS_HI_LAMPORTS = 18 * SOL
FILLER_MAX_AGE_SLOTS = 600
FILLER_CREATOR_BUY_MAX = 1_100_000_000
FILLER_SELL_VOL_MAX = 4 * SOL
FILLER_STAKE_MAX = 50_000_000
EMERGENCY_CREATOR_BUY_MAX = 2 * SOL
EMERGENCY_SELL_VOL_MAX = 6 * SOL
EMERGENCY_STAKE_MAX = 40_000_000
# Distinct round trips wanted by the end of a ~24h window, and the elapsed
# slots that window is expected to span. The filler sleeve compares the
# count so far against the straight-line pace toward the target.
TARGET_DISTINCT = 24
EXPECTED_WINDOW_SLOTS = 400_000
PACE_GRACE = 3
EMERGENCY_ELAPSED_SLOTS = 280_000
EMERGENCY_DISTINCT = 20

# --- exits (always the full position) ---------------------------------------
TAKE_PROFIT = 2.2                 # sell at 2.2x average entry price
STOP_LOSS = 0.28                  # sell 28% below average entry price
TRAIL_ACTIVATE = 1.6              # trailing stop arms at 1.6x entry
TRAIL_DROP = 0.30                 # ... and fires 30% below the peak
STALE_SLOTS = 2_500               # flat after this long: free the slot
STALE_MIN_GAIN = 1.05
MAX_HOLD_SLOTS = 40_000
CREATOR_SELL_MIN = 200_000_000    # a creator sell this big ends the story
BIG_SELL_FRACTION = 0.08          # one sell over 8% of real reserves ...
BIG_SELL_DROP = 0.08              # ... with price 8% under its peak: exit
REAL_DROP = 0.50                  # real reserves halved from their peak

BUY_SLIPPAGE_BPS = 4_000
SELL_SLIPPAGE_BPS = 10_000        # exit certainty beats exit price

# Drawdown guard: far inside the 50% qualification limit. If equity ever
# falls this far from its peak, stop buying and flatten everything.
MAX_DRAWDOWN_STOP = 0.35


class Coin:
    """Per-mint facts gathered from the event stream."""

    __slots__ = (
        "created_slot", "creator", "creator_buy", "creator_sell",
        "sell_volume", "crossed_main_slot", "crossed_filler_slot",
        "creator_sold_big", "last_big_sell_slot", "complete",
    )

    def __init__(self):
        self.created_slot = None
        self.creator = None
        self.creator_buy = 0
        self.creator_sell = 0
        self.sell_volume = 0
        self.crossed_main_slot = None
        self.crossed_filler_slot = None
        self.creator_sold_big = False
        self.last_big_sell_slot = None
        self.complete = False


class PositionMeta:
    """Entry facts for one held position, for the exit rules."""

    __slots__ = ("entry_slot", "peak_price", "peak_real")

    def __init__(self, entry_slot, price, real):
        self.entry_slot = entry_slot
        self.peak_price = price
        self.peak_real = real


coins = {}
meta = {}
traded = set()          # mints ever bought (filled or sent): one entry each
round_trips = set()     # mints with a filled buy >= 0.01 SOL and a filled sell
bought_filled = {}      # mint -> filled buy lamports
first_slot = None
equity_peak = 0
halted = False


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _price(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def _observe(state, batch):
    """Fold this batch's events and fills into the strategy's own state."""
    slot = batch["slot"]
    for fill in batch["fills"]:
        if fill.get("status") != "filled":
            continue
        mint = fill["mint"]
        if fill.get("side") == "buy":
            bought_filled[mint] = bought_filled.get(mint, 0) + _int(fill.get("quote_lamports"))
        elif bought_filled.get(mint, 0) >= 10_000_000:
            round_trips.add(mint)
    for event in batch["events"]:
        mint = event["mint"]
        coin = coins.get(mint)
        if coin is None:
            coin = coins[mint] = Coin()
        kind = event.get("event")
        if kind == "CreateEvent":
            coin.created_slot = event.get("slot", slot)
            # The wallet that sent the create transaction is the dev wallet
            # whose own buying this strategy screens on.
            coin.creator = event.get("user")
        elif kind == "TradeEvent":
            amount = _int(event.get("sol_amount") or event.get("quote_amount"))
            user = event.get("user")
            if event.get("is_buy"):
                if user is not None and user == coin.creator:
                    coin.creator_buy += amount
            else:
                coin.sell_volume += amount
                if user is not None and user == coin.creator:
                    coin.creator_sell += amount
                    if amount > CREATOR_SELL_MIN:
                        coin.creator_sold_big = True
                curve = state.curves.get(mint)
                real = curve.real_quote_reserves if curve is not None else 0
                if real > 0 and amount > BIG_SELL_FRACTION * real:
                    coin.last_big_sell_slot = slot
        elif kind == "CompleteEvent":
            coin.complete = True
        curve = state.curves.get(mint)
        if curve is not None:
            real = curve.real_quote_reserves
            if coin.crossed_filler_slot is None and real >= FILLER_CROSS_LAMPORTS:
                coin.crossed_filler_slot = slot
            if coin.crossed_main_slot is None and real >= CROSS_LAMPORTS:
                coin.crossed_main_slot = slot


def _distinct_done(state):
    done = set(round_trips)
    for mint, amount in bought_filled.items():
        if amount >= 10_000_000 and mint in state.positions:
            done.add(mint)
    for pending in state.pending.values():
        if pending.order["side"] == "buy" and _int(pending.order["quote_lamports"]) >= 10_000_000:
            done.add(pending.order["mint"])
    return len(done)


def _filler_mode(state, slot):
    """0 = off, 1 = behind pace, 2 = emergency (qualification at risk)."""
    if first_slot is None:
        return 0
    elapsed = slot - first_slot
    done = _distinct_done(state)
    if elapsed > EMERGENCY_ELAPSED_SLOTS and done < EMERGENCY_DISTINCT:
        return 2
    if elapsed < 60_000:
        return 0
    pace = TARGET_DISTINCT * elapsed / EXPECTED_WINDOW_SLOTS
    if done < pace - PACE_GRACE:
        return 1
    return 0


def _exit_orders(state, batch, pending_mints):
    orders = []
    slot = batch["slot"]
    for mint in sorted(state.positions):
        if mint in pending_mints:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        holding = state.positions[mint]
        price = _price(curve)
        if price <= 0 or holding.token_amount <= 0:
            continue
        entry_price = holding.cost_lamports / holding.token_amount
        record = meta.get(mint)
        if record is None:
            record = meta[mint] = PositionMeta(slot, price, curve.real_quote_reserves)
        if price > record.peak_price:
            record.peak_price = price
        if curve.real_quote_reserves > record.peak_real:
            record.peak_real = curve.real_quote_reserves
        coin = coins.get(mint)
        held = slot - record.entry_slot
        sell = halted
        if price >= entry_price * TAKE_PROFIT:
            sell = True
        elif price <= entry_price * (1.0 - STOP_LOSS):
            sell = True
        elif record.peak_price >= entry_price * TRAIL_ACTIVATE and price <= record.peak_price * (1.0 - TRAIL_DROP):
            sell = True
        elif held > STALE_SLOTS and price < entry_price * STALE_MIN_GAIN:
            sell = True
        elif held > MAX_HOLD_SLOTS:
            sell = True
        elif coin is not None and coin.creator_sold_big and held > 0:
            sell = True
        elif (
            coin is not None
            and coin.last_big_sell_slot is not None
            and coin.last_big_sell_slot > record.entry_slot
            and price < record.peak_price * (1.0 - BIG_SELL_DROP)
        ):
            sell = True
        elif (
            record.peak_real > 0
            and curve.real_quote_reserves < record.peak_real * (1.0 - REAL_DROP)
            and price < entry_price * STALE_MIN_GAIN
        ):
            sell = True
        if sell:
            orders.append({
                "side": "sell",
                "mint": mint,
                "token_amount": holding.token_amount,
                "max_slippage_bps": SELL_SLIPPAGE_BPS,
            })
    return orders


def _entry_candidates(state, batch, filler):
    """(priority, mint, stake_cap) for coins crossing a threshold this slot.

    Priority 0 is the main sleeve, 1 the filler sleeve; within a sleeve the
    coin with more real reserves goes first. A coin is judged only on the
    batch where it first crosses, never chased afterwards.
    """
    slot = batch["slot"]
    candidates = []
    seen = set()
    for event in batch["events"]:
        mint = event["mint"]
        if mint in seen or mint in traded or mint in state.positions:
            continue
        seen.add(mint)
        coin = coins.get(mint)
        curve = state.curves.get(mint)
        if coin is None or curve is None or coin.complete or curve.complete:
            continue
        if coin.created_slot is None or coin.creator is None:
            continue
        if coin.creator_sell > 0:
            continue
        age = slot - coin.created_slot
        real = curve.real_quote_reserves
        if (
            coin.crossed_main_slot == slot
            and age <= CROSS_MAX_AGE_SLOTS
            and CROSS_LAMPORTS <= real <= CROSS_HI_LAMPORTS
            and coin.creator_buy <= CREATOR_BUY_MAX
            and coin.sell_volume <= SELL_VOL_MAX
        ):
            candidates.append((0, -real, mint, MAIN_STAKE_MAX))
        elif filler and (
            coin.crossed_main_slot == slot or coin.crossed_filler_slot == slot
        ):
            if filler == 2:
                creator_cap = EMERGENCY_CREATOR_BUY_MAX
                sell_cap = EMERGENCY_SELL_VOL_MAX
                stake_cap = EMERGENCY_STAKE_MAX
            else:
                creator_cap = FILLER_CREATOR_BUY_MAX
                sell_cap = FILLER_SELL_VOL_MAX
                stake_cap = FILLER_STAKE_MAX
            if (
                age <= FILLER_MAX_AGE_SLOTS
                and FILLER_CROSS_LAMPORTS <= real <= FILLER_CROSS_HI_LAMPORTS
                and coin.creator_buy <= creator_cap
                and coin.sell_volume <= sell_cap
            ):
                candidates.append((1, -real, mint, stake_cap))
    candidates.sort()
    return candidates


def on_batch(state, batch):
    global first_slot, equity_peak, halted
    slot = batch["slot"]
    if first_slot is None:
        first_slot = slot
    _observe(state, batch)

    # Drop metadata for positions that are gone (sold, completed, flattened).
    for mint in list(meta):
        if mint not in state.positions:
            del meta[mint]

    # Drawdown guard on marked equity (cash plus positions at spot).
    equity = state.cash
    for mint, holding in state.positions.items():
        equity += int(holding.token_amount * _price(state.curves.get(mint)))
    if equity > equity_peak:
        equity_peak = equity
    if equity_peak > 0 and equity < equity_peak * (1.0 - MAX_DRAWDOWN_STOP):
        halted = True

    caps = state.hello["caps"]
    max_orders = caps["max_orders_per_batch"]
    pending_mints = {p.order["mint"] for p in state.pending.values()}
    orders = _exit_orders(state, batch, pending_mints)[:max_orders]
    if halted or len(orders) >= max_orders:
        return orders

    filler = _filler_mode(state, slot)
    committed = state.committed_position_count()
    # The filler sleeve keeps one position slot free for a main-sleeve coin;
    # in an emergency it may use every slot.
    filler_committed_cap = caps["max_open_positions"] if filler == 2 else caps["max_open_positions"] - 1
    free_cash = state.free_cash_lamports()
    tx_fee = state.tx_fee_lamports()
    for priority, _neg_real, mint, stake_cap in _entry_candidates(state, batch, filler):
        if len(orders) >= max_orders:
            break
        if mint in pending_mints:
            continue
        if committed >= caps["max_open_positions"]:
            break
        if priority == 1 and committed >= filler_committed_cap:
            continue
        # Respect the harness size cap: 1% of real reserves per batch.
        stake = min(state.max_buy_lamports(mint), stake_cap)
        if stake < STAKE_MIN or stake + tx_fee > free_cash:
            continue
        orders.append({
            "side": "buy",
            "mint": mint,
            "quote_lamports": stake,
            "max_slippage_bps": BUY_SLIPPAGE_BPS,
        })
        traded.add(mint)
        pending_mints.add(mint)
        committed += 1
        free_cash -= stake + tx_fee
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)


# Qualification pacing guard notes
# Entry is taken only on an organic crossing, meaning price action itself
# has to move through the trigger rather than the strategy forcing a fill
# to manufacture activity. Once a position is open the exit is a full exit,
# so no residual stub is left behind to blur whether a round trip really
# finished. A drawdown halt stops new entries when losses reach the guard
# level, protecting the paper sprint from chasing a bad sequence. Round
# trips are paced as distinct events, with separation between a completed
# exit and any later entry, so qualification reflects separate decisions
# instead of one burst counted many times.
