"""Does the daily calibration find what is there, and do its 95 % intervals hold it?

    python scripts/validate_calibration.py [--days 200] [--jobs 6]

Simulates whole days whose parameters are known (tests/python/calibration_markets.py), runs the
calibration on each, and prints per parameter the bias in standard errors of the mean and as a
share of the truth, and the share of the days whose interval holds the truth. With 200 days, a
true 95 % shows between 92 and 98 %.
"""

import argparse
import os
import sys
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests" / "python"))

DAY = 86_400
MARKET = {"A": 0.04, "k": 0.004, "step": 400, "impact": 370}


def truth(xi):
    sigma = np.sqrt(MARKET["step"] ** 2 + 2 * MARKET["A"] * MARKET["impact"] ** 2)
    out = {f"sigma_{h}s": sigma for h in ("1", "10", "60", "300", "1800")}
    out |= {f"response_{h}s": MARKET["impact"] for h in (1, 10, 60)}
    out["order_rate"] = MARKET["A"]
    if xi == 0:
        out |= {"A": MARKET["A"], "k": MARKET["k"]}
    else:
        out |= {"tail_xi": xi, "tail_scale": 1 / MARKET["k"] + xi * 10}
    return out


def one_day(job):
    from calibration_markets import quoted_market, stylised_book

    from quantmicrostructure import calibration as cal

    case, seed = job
    if case == "stylised book":
        data = stylised_book(DAY // 4, seed, depth=50, rate=4.0, size=20)
        seconds, block, known = DAY // 4, 30, {"ofi_beta": 0.01, "kyle_lambda": 0.01}
    else:
        xi = 0.3 if case == "heavy tail" else 0.0
        data = quoted_market(DAY, seed, **MARKET, xi=xi, clustered=case == "clustered")
        seconds, block, known = DAY, cal.DAY_BLOCK, truth(xi)
    arrays = cal.reduce_records([data], 0, seconds) | {"start": 0}
    got, _ = cal.estimate(
        arrays,
        0,
        seconds // 60,
        horizons=(1, 10, 60, 300, 1800),
        lot=1.0,
        block=block,
        seed=seed,
    )
    return case, {name: (value, got[name]) for name, value in known.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=200)
    parser.add_argument("--jobs", type=int, default=6)
    args = parser.parse_args()
    for library in ("OMP", "OPENBLAS", "MKL"):
        os.environ.setdefault(f"{library}_NUM_THREADS", "1")
    cases = ("exponential", "clustered", "heavy tail", "stylised book")
    jobs = [(case, seed) for case in cases for seed in range(1, args.days + 1)]
    found = {}
    with ProcessPoolExecutor(args.jobs, mp_context=get_context("spawn")) as pool:
        for case, day in pool.map(one_day, jobs, chunksize=4):
            for name, (value, (estimate, low, high)) in day.items():
                found.setdefault((case, name), []).append((value, estimate, low, high))
    print(
        "| market | parameter | truth | mean estimate | bias | bias / se | coverage |"
    )
    print("|---|---|---|---|---|---|---|")
    for (case, name), rows in found.items():
        value, estimate, low, high = np.array(rows).T
        bias = estimate.mean() - value[0]
        se = estimate.std(ddof=1) / np.sqrt(len(rows))
        covered = ((low <= value) & (value <= high)).mean()
        print(
            f"| {case} | `{name}` | {value[0]:.4g} | {estimate.mean():.4g} | "
            f"{bias / value[0]:+.1%} | {bias / se:+.1f} | {covered:.1%} |"
        )


if __name__ == "__main__":
    main()
