"""Order-by-order markets whose parameters are known, for the tests of the calibration and for
scripts/validate_calibration.py. The simulators of the library have no known fill intensity,
volatility or flow impact; these two do, by construction. Both give event records."""

import numpy as np

import quantmicrostructure as qm

ADD, CANCEL, TRADE = 0, 1, 2
BUY, SELL = 0, 1
NANOS = 1_000_000_000
RECORD = np.dtype(
    [
        ("ts", "<i8"),
        ("ts_recv", "<i8"),
        ("seq", "<u8"),
        ("order_id", "<u8"),
        ("price", "<i8"),
        ("qty", "<i8"),
        ("type", "u1"),
        ("side", "u1"),
    ]
)


def records(rows):
    out = np.zeros(len(rows), RECORD)
    table = np.array(rows, dtype=np.int64)
    out["ts"] = out["ts_recv"] = table[:, 0]
    out["seq"] = np.arange(1, len(rows) + 1)
    for i, name in enumerate(("order_id", "price", "qty", "type", "side"), start=1):
        out[name] = table[:, i]
    return out.tobytes()


def quoted_market(
    seconds, seed, *, A, k, step, impact, xi=0.0, clustered=False, start=1_000_000
):
    """One order at each best price, one tick from a mid that moves by +-`step` every second and
    by `impact` in the direction of each aggressive order, for good.

    Aggressive orders reach a distance d from the mid at the rate A exp(-k d) per side, or
    A (1 + xi k d)^(-1 / xi) with `xi`: each one takes the best price, then an order waiting at
    the distance it was drawn. With `clustered`, they arrive as a Hawkes process of the library
    of the same mean rate, half of them triggered by the others.

    Known: A and k, the variance per second step^2 + 2 A impact^2, the response `impact`.
    """
    rng = np.random.default_rng(seed)
    if clustered:
        times = qm.simulate_hawkes(
            mu=A, alpha=0.05, beta=0.1, horizon=float(seconds), seed=seed
        )
        times = np.asarray(times)
    else:
        times = np.sort(rng.uniform(0, seconds, rng.poisson(2 * A * seconds)))
    n = len(times)
    signs = rng.choice([-1, 1], n)
    u = rng.uniform(size=n)
    reach = -np.log(u) / k if xi == 0 else (u**-xi - 1) / (xi * k)
    moves = rng.choice([-step, step], seconds)

    rows, next_id, mid = [], 1, start
    best = {}

    def quote(ts):
        nonlocal next_id
        for side, price in ((BUY, mid - 1), (SELL, mid + 1)):
            if side in best:
                rows.append((ts, *best[side], 10, CANCEL, side))
            best[side] = (next_id, price)
            rows.append((ts, next_id, price, 10, ADD, side))
            next_id += 1

    quote(0)
    i = 0
    for second in range(seconds):
        while i < n and times[i] < second + 1:
            ts = max(int(times[i] * NANOS), second * NANOS + 1)
            sign = int(signs[i])
            resting = SELL if sign > 0 else BUY
            taker = BUY if sign > 0 else SELL
            # The order reaches a quote at d if its draw is at least d.
            far = int(np.floor(reach[i]))
            if far > 1:
                rows.append((ts, next_id, mid + sign * far, 1, ADD, resting))
            rows.append((ts, *best.pop(resting), 10, TRADE, taker))
            if far > 1:
                rows.append((ts, next_id, mid + sign * far, 1, TRADE, taker))
                next_id += 1
            mid += sign * impact
            quote(ts)
            i += 1
        mid += int(moves[second])
        quote((second + 1) * NANOS - 1)
    return records(rows)


def stylised_book(seconds, seed, *, depth, rate, size, start=1_000_000):
    """The book of Cont, Kukanov & Stoikov (2014), section 2.2: `depth` lots at every price, all
    the flow at the best prices. Orders of 1 to `size` lots are added, cancelled and traded, each
    of the three at `rate` a second and per side. The best price moves when its queue is empty,
    or when it is full and an order opens the next one.

    Known: the price change is the order flow imbalance / (2 depth), up to rounding; and, limit
    and cancelled orders being independent of the trades, so is Kyle's lambda, 1 / (2 depth).
    The two sides are independent, so they start far apart in order not to meet.
    """
    rng = np.random.default_rng(seed)
    gap = 20_000
    kinds = rng.poisson(rate * seconds, (2, 3))
    draws = [
        (t, side, kind)
        for side in (BUY, SELL)
        for kind in range(3)
        for t in rng.uniform(0, seconds, kinds[side, kind])
    ]
    draws.sort()
    sizes = rng.integers(1, size + 1, len(draws))
    price = {BUY: start - gap, SELL: start + gap}
    better = {BUY: 1, SELL: -1}
    queue = {BUY: depth // 2, SELL: depth // 2}
    rows = []

    # One resting order at the best price of each side, one a tick behind it.
    ids = {BUY: 1, SELL: 2}
    behind = {}
    next_id = 3
    for side in (BUY, SELL):
        rows.append((0, ids[side], price[side], queue[side], ADD, side))
        behind[side] = next_id
        rows.append((0, next_id, price[side] - better[side], depth, ADD, side))
        next_id += 1
    for (t, side, kind), left in zip(draws, sizes.tolist()):
        ts = int(t * NANOS) + 1
        while left:
            if kind == ADD:
                room = depth - queue[side]
                if room == 0:
                    # The full level becomes the one behind, the old one goes.
                    old = price[side] - better[side]
                    rows.append((ts, behind[side], old, depth, CANCEL, side))
                    behind[side] = ids[side]
                    price[side] += better[side]
                    queue[side], ids[side], next_id = 0, next_id, next_id + 1
                    room = depth
                part = min(left, room)
                # A level is one order: replaced by a larger one, or opened.
                if queue[side]:
                    rows.append(
                        (ts, next_id, price[side], queue[side] + part, ADD, side)
                    )
                    rows.append((ts, ids[side], price[side], queue[side], CANCEL, side))
                    ids[side], next_id = next_id, next_id + 1
                else:
                    rows.append((ts, ids[side], price[side], part, ADD, side))
                queue[side] += part
            else:
                part = min(left, queue[side])
                aggressor = side if kind == CANCEL else 1 - side
                rows.append((ts, ids[side], price[side], part, kind, aggressor))
                queue[side] -= part
                if queue[side] == 0:
                    price[side] -= better[side]
                    queue[side], ids[side] = depth, behind[side]
                    behind[side], next_id = next_id, next_id + 1
                    row = (
                        ts,
                        behind[side],
                        price[side] - better[side],
                        depth,
                        ADD,
                        side,
                    )
                    rows.append(row)
            left -= part
    return records(rows)
