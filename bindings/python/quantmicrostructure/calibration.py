"""One recorded day, reduced to the parameters worth keeping.

    qm-calibrate-day btcusd-2026-12-14.qmev.xz --out calibration/

reads an order-by-order event file recorded by `data-ingest` (open or compressed; it is only
read) and writes one JSON file of a few kilobytes: for the UTC day and for each of its hours,
the parameters that the models of this library take, each with a 95 % interval. The recordings
are deleted after two weeks; these files are what stays.

Units: prices and distances in ticks, quantities in coins, times in seconds. The tick is in the
file. `sigma_60s`, `k` and `A` are what `QuotingParams` wants, up to the choice of the horizon.

What is estimated (ADR-016 has the definitions and what they assume):

- `A`, `k`: the rate, per side, at which aggressive orders reach a quote at distance d from the
  mid, A exp(-k d) (Avellaneda & Stoikov 2008). Maximum likelihood on the orders that reach at
  least `FIT_FROM` ticks, those beyond `FIT_TO` counted as such and no more. `exp_ks` and
  `exp_r2` say how good that is; `rate_d` is the measured rate itself.
- `tail_xi`, `tail_scale`: the heavier-tailed alternative, a generalised Pareto law of the same
  distances with no upper limit. xi = 0 is the exponential law; the tail is a power 1 / xi.
- `sigma_h`: volatility of the mid at horizon h, in ticks per square root of a second.
- `spread_mean`, `spread_one_tick`, `depth`: averages over time; `depth` is the mean of the two
  best quantities.
- `ofi_beta`, `ofi_r2`: price change on order flow imbalance over 10 s (Cont, Kukanov &
  Stoikov 2014); `ofi_beta_depth` is beta x 2 x depth, 1 in their stylised book.
- `kyle_lambda`, `flow_r2`: the same regression on the signed volume traded, the simple price
  impact; `response_h`: how far the mid has moved, h seconds after an aggressive order and in
  its direction, from where it was just before.

Intervals: circular block bootstrap of the minutes of the period, all measures drawn together
(blocks of 30 minutes for a day, 5 for an hour). They say how precisely this period was
measured, not how different the next one will be.
"""

from __future__ import annotations

import argparse
import calendar
import json
import lzma
import math
import os
import sys
import time
from collections.abc import Iterable
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from multiprocessing import get_context
from pathlib import Path

# One thread of linear algebra per process: more make this no faster, and one a core for each
# process starves the machine. numpy reads this once, when it is first imported: a program that
# imported it before has to set it itself.
THREAD_LIMITS = {f"{lib}_NUM_THREADS": "1" for lib in ("OMP", "OPENBLAS", "MKL")}
if "numpy" not in sys.modules:
    for _name, _value in THREAD_LIMITS.items():
        os.environ.setdefault(_name, _value)

import numpy as np  # noqa: E402

from ._core import DayReducer, build_info  # noqa: E402

VERSION = 1

HEADER_SIZE, RECORD_SIZE = 8, 50
MAGIC = b"QMEV\x01\x00\x00\x00"
NANOS = 1_000_000_000
GRID = NANOS // 10
PER_SECOND = NANOS // GRID
MINUTE = 60

#: Distances in ticks. The fit starts at 0.10 dollar on BTC/USD, where the orders that only
#: take the best price no longer weigh, and stops at 10 dollars, beyond which a day has only a
#: few dozen orders.
FIT_FROM, FIT_TO = 10.0, 1000.0
RATE_AT = (10, 50, 100, 200, 500, 1000, 2000, 5000)
FLOW_INTERVAL = 10
DAY_HORIZONS = (0.1, 1, 10, 60, 300, 1800)
HOUR_HORIZONS = (1, 10, 60)
RESPONSE_AT = (1, 10, 60)
#: Fewer orders than this in the range of the fit: no fit.
MIN_ORDERS = 30
REPS = 500
DAY_BLOCK, HOUR_BLOCK = 30, 5


# ---- Reading ----


def reduce_records(blocks: Iterable[bytes], start: int, seconds: int) -> dict:
    """Runs the reducer over blocks of whole records. `start` in nanoseconds."""
    reducer = DayReducer(start, seconds, GRID)
    for block in blocks:
        reducer.push_records(block)
    reducer.finish(start + seconds * NANOS)
    return reducer.arrays()


def file_blocks(path: Path, records: int = 200_000) -> Iterable[bytes]:
    """The records of an event file, plain or .xz, without loading it."""
    opener = lzma.open if path.name.endswith(".xz") else open
    with opener(path, "rb") as stream:
        if stream.read(HEADER_SIZE) != MAGIC:
            raise ValueError(f"{path}: not a version-1 event file")
        while block := stream.read(records * RECORD_SIZE):
            if len(block) % RECORD_SIZE:
                raise ValueError(f"{path}: truncated record")
            yield block


# ---- Estimators ----
#
# Each one is a function of sums over the minutes of the period, so that a bootstrap draw is a
# vector of weights: `weights` has one row per draw and one column per minute, and every
# function returns one value per draw. The estimate itself is the draw of ones.


def _ratio(a, b):
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(b > 0, a / np.where(b > 0, b, 1), np.nan)


def _per_minute(minute, minutes, values):
    return np.bincount(minute, weights=values, minlength=minutes)


def _regression(weights, minute, minutes, x, y):
    """Slope and R2 of y on x with an intercept, per draw."""

    def total(v):
        return weights @ _per_minute(minute, minutes, v)

    n, sx, sy = total(np.ones_like(x)), total(x), total(y)
    sxx = total(x * x) - _ratio(sx * sx, n)
    syy = total(y * y) - _ratio(sy * sy, n)
    sxy = total(x * y) - _ratio(sx * sy, n)
    return _ratio(sxy, sxx), _ratio(sxy**2, sxx * syy)


def generalized_pareto(weights, minute, minutes, excess):
    """Maximum likelihood of P(X > x) = (1 + xi x / scale)^(-1 / xi), per draw.

    With t = xi / scale, the best xi for a given t is the mean of log(1 + t x) (Grimshaw 1993):
    one dimension is left, searched on a grid of t from the exponential limit to very heavy
    tails, then refined by a parabola. Restricted to xi >= 0, the question being whether the
    tail is heavier than exponential.
    """
    mean = excess.mean()
    t = np.geomspace(1e-4, 1e3, 281) / mean
    logs = np.log1p(np.outer(excess, t))
    table = np.empty((minutes, len(t)))
    for j in range(len(t)):
        table[:, j] = _per_minute(minute, minutes, logs[:, j])
    n = weights @ np.bincount(minute, minlength=minutes)
    xi = _ratio(weights @ table, n[:, None])
    with np.errstate(divide="ignore", invalid="ignore"):
        like = -(np.log(xi / t) + xi + 1)
    like = np.where(np.isfinite(like), like, -np.inf)
    best = np.clip(np.argmax(like, axis=1), 1, len(t) - 2)
    row = np.arange(len(best))
    a, b, c = like[row, best - 1], like[row, best], like[row, best + 1]
    bend = a - 2 * b + c
    with np.errstate(divide="ignore", invalid="ignore"):
        shift = np.where(bend < 0, np.clip(0.5 * (a - c) / bend, -1, 1), 0.0)
    left = np.where(shift < 0, best - 1, best)
    part = np.abs(np.where(shift < 0, 1 + shift, shift))
    out = np.exp((1 - part) * np.log(xi[row, left]) + part * np.log(xi[row, left + 1]))
    tail = np.exp((1 - part) * np.log(t[left]) + part * np.log(t[left + 1]))
    missing = n == 0
    return np.where(missing, np.nan, out), np.where(missing, np.nan, out / tail)


def exponential_quality(reach, k):
    """How far the exponential law is from the distances it was fitted to: the largest gap
    between the two survival functions on the range of the fit (Kolmogorov-Smirnov), and the R2
    of the logarithm of the measured rate on the distance, at 12 distances."""
    inside = np.sort(reach[reach >= FIT_FROM])
    n = len(inside)
    seen = inside[inside < FIT_TO]
    model = -np.expm1(-k * (seen - FIT_FROM))
    rank = np.arange(len(seen))
    ks = np.max(np.maximum(model - rank / n, (rank + 1) / n - model), initial=0.0)
    at = np.geomspace(FIT_FROM, FIT_TO, 12)
    beyond = n - np.searchsorted(inside, at)
    use = beyond > 0
    rate = np.log(beyond[use])
    if len(rate) < 3 or np.ptp(rate) == 0:
        return float(ks), math.nan
    r = np.corrcoef(at[use], rate)[0, 1]
    return float(ks), float(r * r)


def block_weights(minutes, block, reps, seed):
    """How many times each minute is drawn: a first row of ones, then `reps` circular block
    bootstrap draws (Politis & Romano 1992) of as many minutes."""
    rng = np.random.default_rng(seed)
    count = -(-minutes // block)
    starts = rng.integers(0, minutes, (reps, count))
    index = (starts[:, :, None] + np.arange(block)).reshape(reps, -1)[
        :, :minutes
    ] % minutes
    offset = index + minutes * np.arange(reps)[:, None]
    draws = np.bincount(offset.ravel(), minlength=reps * minutes).reshape(reps, minutes)
    return np.vstack([np.ones(minutes), draws]).astype(float)


def estimate(arrays, first_minute, minutes, *, horizons, lot, block, reps=REPS, seed=0):
    """Every parameter of the period of `minutes` minutes that starts at `first_minute`:
    {name: [estimate, low, high]}, NaN where it cannot be measured."""
    w = block_weights(minutes, block, reps, seed)
    out = {}

    # Sums over seconds.
    a, b = first_minute * MINUTE, (first_minute + minutes) * MINUTE
    by_second = {k: v[a:b] for k, v in arrays["seconds"].items()}

    def held(name):
        return w @ by_second[name].reshape(minutes, MINUTE).sum(1)

    quoted = held("quoted")
    exposure = quoted / NANOS
    out["spread_mean"] = _ratio(held("spread_time"), quoted)
    out["spread_one_tick"] = _ratio(held("at_one_tick"), quoted)
    out["depth"] = _ratio(held("depth_time"), quoted) * lot

    # The mid price on the grid, one point past the end.
    grid = arrays["twice_mid"]
    mid = np.where(grid >= 0, grid / 2.0, np.nan)
    window = mid[a * PER_SECOND : b * PER_SECOND + 1]
    for h in horizons:
        step = round(h * PER_SECOND)
        change = np.diff(window[::step])
        at = np.arange(len(change)) * step // (MINUTE * PER_SECOND)
        ok = ~np.isnan(change)
        total = w @ _per_minute(at[ok], minutes, change[ok] ** 2)
        n = w @ np.bincount(at[ok], minlength=minutes)
        out[f"sigma_{h:g}s"] = np.sqrt(_ratio(total, n * h))

    # Flow against price over 10 s.
    step = FLOW_INTERVAL
    change = np.diff(window[:: step * PER_SECOND])
    at = np.arange(len(change)) * step // MINUTE
    ofi = by_second["ofi"].reshape(-1, step).sum(1) * lot
    volume = by_second["signed_volume"].reshape(-1, step).sum(1) * lot
    ok = ~np.isnan(change)
    out["ofi_beta"], out["ofi_r2"] = _regression(
        w, at[ok], minutes, ofi[ok], change[ok]
    )
    out["ofi_beta_depth"] = out["ofi_beta"] * 2 * out["depth"]
    out["kyle_lambda"], out["flow_r2"] = _regression(
        w, at[ok], minutes, volume[ok], change[ok]
    )

    # The aggressive orders that found a trusted book.
    orders = arrays["orders"]
    begin = arrays["start"] + a * NANOS
    inside = (orders["ts"] >= begin) & (orders["ts"] < begin + minutes * MINUTE * NANOS)
    inside &= orders["twice_mid"] >= 0
    since = orders["ts"][inside] - arrays["start"]
    minute = (since // (MINUTE * NANOS)).astype(np.int64) - first_minute
    sign = orders["sign"][inside].astype(float)
    before = orders["twice_mid"][inside] / 2.0
    reach = sign * (orders["farthest"][inside] - before)

    def rate(mask):
        return _ratio(w @ np.bincount(minute[mask], minlength=minutes), 2 * exposure)

    out["order_rate"] = rate(np.ones(len(reach), bool))
    for h in RESPONSE_AT:
        later = -(-since // GRID) + h * PER_SECOND
        ok = later < len(mid)
        moved = np.full(len(reach), np.nan)
        moved[ok] = sign[ok] * (mid[later[ok]] - before[ok])
        ok = ~np.isnan(moved)
        total = w @ _per_minute(minute[ok], minutes, moved[ok])
        out[f"response_{h}s"] = _ratio(
            total, w @ np.bincount(minute[ok], minlength=minutes)
        )

    # Fill intensity by distance.
    for d in RATE_AT:
        out[f"rate_{d}"] = rate(reach >= d)
    deep = reach >= FIT_FROM
    names = ("A", "k", "tail_xi", "tail_scale")
    out |= {name: np.full(len(w), np.nan) for name in names}
    fit_quality = {"orders": int(len(reach)), "orders_fitted": int(deep.sum())}
    if deep.sum() >= MIN_ORDERS:
        excess = reach[deep] - FIT_FROM
        ends = w @ np.bincount(minute[reach >= FIT_FROM], minlength=minutes)
        ends -= w @ np.bincount(minute[reach >= FIT_TO], minlength=minutes)
        travelled = np.minimum(excess, FIT_TO - FIT_FROM)
        out["k"] = _ratio(ends, w @ _per_minute(minute[deep], minutes, travelled))
        out["A"] = rate(deep) * np.exp(out["k"] * FIT_FROM)
        # The law starts at FIT_FROM: a zero excess would carry no information on the scale.
        out["tail_xi"], out["tail_scale"] = generalized_pareto(
            w, minute[deep], minutes, np.maximum(excess, 0.25)
        )
        ks, r2 = exponential_quality(reach, out["k"][0])
        fit_quality |= {"exp_ks": ks, "exp_r2": r2}

    params = {}
    for name, draws in out.items():
        sample = draws[1:][np.isfinite(draws[1:])]
        # An interval from the few draws that could be computed would lie.
        enough = len(sample) >= 0.95 * reps
        low, high = np.quantile(sample, [0.025, 0.975]) if enough else (np.nan, np.nan)
        params[name] = [float(draws[0]), float(low), float(high)]
    return params, fit_quality


# ---- A day ----


def _short(value, digits=4):
    """JSON has no NaN, and the fifth digit of an estimate means nothing."""
    if isinstance(value, float):
        return float(f"{value:.{digits}g}") if math.isfinite(value) else None
    return value


def calibrate(arrays, *, lot, reps=REPS, hours=24) -> dict:
    """The day and its hours. `arrays`: reduce_records(), with its `start` (ns) added."""
    day, fit = estimate(
        arrays,
        0,
        hours * 60,
        horizons=DAY_HORIZONS,
        lot=lot,
        block=DAY_BLOCK,
        reps=reps,
    )
    out = {"day": {k: [_short(x) for x in v] for k, v in day.items()}}
    out["fit"] = {k: _short(v) for k, v in fit.items()}
    names, table = None, []
    for hour in range(hours):
        params, fit = estimate(
            arrays,
            hour * 60,
            60,
            horizons=HOUR_HORIZONS,
            lot=lot,
            block=HOUR_BLOCK,
            reps=reps,
            seed=hour + 1,
        )
        quoted = (
            arrays["seconds"]["quoted"][hour * 3600 : (hour + 1) * 3600].sum() / NANOS
        )
        flat = {k: v for k, v in params.items() if not k.startswith("rate_")}
        names = list(flat)
        table.append(
            {
                "quoted_seconds": round(quoted, 1),
                **{k: _short(v) for k, v in fit.items()},
                "values": [[_short(x, 3) for x in v] for v in flat.values()],
            }
        )
    out["hour_names"] = names
    out["hours"] = table
    return out


def calibrate_file(path: Path) -> dict:
    """One day file and its sidecar (same name, `.json`), which has the tick, the lot and what
    the recorder counted."""
    stem = path.name.removesuffix(".xz").removesuffix(".qmev")
    sidecar = json.loads(path.with_name(stem + ".json").read_text())
    began = time.monotonic()
    start = calendar.timegm(date.fromisoformat(sidecar["day"]).timetuple()) * NANOS
    arrays = reduce_records(file_blocks(path), start, 86_400)
    arrays["start"] = start
    quality = arrays["quality"]
    quality["quoted_seconds"] = float(arrays["seconds"]["quoted"].sum() / NANOS)
    recorder = sidecar.get("quality", {})
    result = {
        "version": VERSION,
        "library": build_info(),
        "venue": sidecar["venue"],
        "pair": sidecar["pair"],
        "day": sidecar["day"],
        "tick_size": sidecar["tick_size"],
        "lot_size": sidecar["lot_size"],
        "quality": {k: round(v, 3) for k, v in quality.items()},
        "recorder": {
            k: recorder.get(k, 0)
            for k in (
                "disconnections",
                "chain_breaks",
                "checkpoints_ok",
                "checkpoints_failed",
            )
        },
        "events_expected": sidecar["events"],
        "fit_range_ticks": [FIT_FROM, FIT_TO],
        "bootstrap": {
            "reps": REPS,
            "day_block_min": DAY_BLOCK,
            "hour_block_min": HOUR_BLOCK,
        },
    }
    estimates = calibrate(arrays, lot=float(sidecar["lot_size"]))
    result["parameters"] = estimates.pop("day")
    result |= estimates
    if quality["events"] != sidecar["events"]:
        raise ValueError(
            f"{path}: {quality['events']} events read, the sidecar has {sidecar['events']}"
        )
    print(
        f"{stem}: {quality['events']:,} events in {time.monotonic() - began:.0f} s",
        flush=True,
    )
    return result


def _write(job):
    path, target = job
    result = calibrate_file(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(result, separators=(",", ":")) + "\n")
    os.replace(temporary, target)
    return target


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "files", nargs="+", type=Path, help="closed day files, .qmev or .qmev.xz"
    )
    parser.add_argument(
        "--out", type=Path, required=True, help="writes <out>/<venue>/<pair>/"
    )
    parser.add_argument(
        "--jobs", type=int, default=1, help="days at once, one process each"
    )
    parser.add_argument(
        "--force", action="store_true", help="redo the days already written"
    )
    args = parser.parse_args(argv)
    jobs = []
    for path in args.files:
        stem = path.name.removesuffix(".xz").removesuffix(".qmev")
        target = args.out / path.parent.parent.name / path.parent.name / f"{stem}.json"
        if args.force or not target.exists():
            jobs.append((path, target))
    failed = 0
    # Fresh processes, which read the limits whatever this one imported first.
    for name, value in THREAD_LIMITS.items():
        os.environ.setdefault(name, value)
    with ProcessPoolExecutor(args.jobs, mp_context=get_context("spawn")) as pool:
        for job, done in [(job, pool.submit(_write, job)) for job in jobs]:
            try:
                done.result()
            except (OSError, EOFError, ValueError, KeyError, lzma.LZMAError) as exc:
                failed += 1
                print(f"{job[0].name}: FAILED: {exc}", flush=True)
    print(
        f"{len(jobs) - failed} written, {len(args.files) - len(jobs)} already there, {failed} failed"
    )
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
