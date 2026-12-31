#!/usr/bin/env python3
"""The market maker on recorded days: the study of ADR-017, whose protocol was written
before its results.

    python scripts/market_maker_study.py run FILES... --calibration DIR --out DIR --jobs 2
    python scripts/market_maker_study.py report DIR

`run` replays each day (`<pair>-<day>.qmev[.xz]`, its sidecar beside it) once, in every
configuration of `CONFIGURATIONS`, with the parameters calibrated the day before, and
writes one JSON per day. It opens the recordings read-only. `report` prints the tables.
"""

from __future__ import annotations

import argparse
import json
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import numpy as np

from quantmicrostructure import build_info
from quantmicrostructure.calibration import file_blocks
from quantmicrostructure.market_maker import (
    HORIZONS,
    Settings,
    in_units,
    open_session,
    quoting_parameters,
)

BASE = Settings()
#: One departure from the base at a time. The fee is not one: the quotes ignore it, so
#: that its cost is the traded notional times any rate.
CONFIGURATIONS = {
    "base": BASE,
    "gamma 1e-6": replace(BASE, gamma=1e-6),
    "gamma 1e-4": replace(BASE, gamma=1e-4),
    "latency 20 ms": replace(BASE, latency=0.02),
    "latency 500 ms": replace(BASE, latency=0.5),
    "order 0.001": replace(BASE, order_size=0.001, inventory_limit=0.01),
    "order 0.1": replace(BASE, order_size=0.1, inventory_limit=1.0),
    "no skew": replace(BASE, skew=False),
}
HOUR = 3_600 * 10**9


def day_of(path: Path) -> date:
    return date.fromisoformat(path.name.split(".")[0][-10:])


def study_day(job) -> dict:
    path, calibration, out = job
    day = day_of(path)
    pair = path.name.split(".")[0][:-11]
    sidecar = json.loads((path.parent / f"{pair}-{day}.json").read_text())
    tick, lot = float(sidecar["tick_size"]), float(sidecar["lot_size"])
    before = calibration / f"{pair}-{day - timedelta(days=1)}.json"
    parameters = {
        name: v[0] for name, v in json.loads(before.read_text())["parameters"].items()
    }

    sessions = {}
    for name, settings in CONFIGURATIONS.items():
        sessions[name] = open_session(settings, lot)
        sessions[name].schedule(0, **quoting_parameters(parameters, settings.gamma))
    for block in file_blocks(path):
        for session in sessions.values():
            session.push_records(block)

    midnight = int((day - date(1970, 1, 1)).days) * 24 * HOUR
    result = {
        "day": str(day),
        "library": build_info(),
        "calibration": before.name,
        "configurations": {},
    }
    for name, session in sessions.items():
        session.finish()
        fills = session.fills()
        coins = fills["qty"] * lot
        dollars = coins * fills["price"] * tick
        hour = np.clip((fills["ts"] - midnight) // HOUR, 0, 23).astype(int)
        inventory = np.cumsum(fills["sign"] * coins)
        # Coins and dollars per hour and per horizon: what the averages are made of.
        markouts = []
        for sign_move in fills["markouts"]:
            known = np.isfinite(sign_move)
            markouts.append(
                {
                    "coins": np.bincount(hour[known], coins[known], 24).tolist(),
                    "dollars": np.bincount(
                        hour[known], (coins * sign_move * tick)[known], 24
                    ).tolist(),
                }
            )
        result["configurations"][name] = {
            "settings": CONFIGURATIONS[name].as_dict(),
            "account": in_units(session.snapshot(), tick, lot),
            "takers": int((~fills["maker"].astype(bool)).sum()),
            "coins": float(coins.sum()),
            "notional": float(dollars.sum()),
            "largest_inventory": float(np.abs(inventory).max(initial=0.0)),
            "markouts": markouts,
        }
    (out / f"{pair}-{day}.json").write_text(json.dumps(result, indent=1) + "\n")
    return result


def interval(days: np.ndarray, reps: int = 2000) -> tuple[float, float]:
    """95 % interval of the mean of the days: they are resampled whole."""
    draws = np.random.default_rng(0).integers(0, len(days), (reps, len(days)))
    low, high = np.percentile(days[draws].mean(axis=1), [2.5, 97.5])
    return float(low), float(high)


def ratio_interval(top, bottom, reps: int = 2000) -> tuple[float, float]:
    top, bottom = np.asarray(top), np.asarray(bottom)
    draws = np.random.default_rng(0).integers(0, len(top), (reps, len(top)))
    with np.errstate(invalid="ignore", divide="ignore"):
        ratios = top[draws].sum(axis=1) / bottom[draws].sum(axis=1)
    low, high = np.nanpercentile(ratios, [2.5, 97.5])
    return float(low), float(high)


def report(folder: Path) -> None:
    days = [json.loads(p.read_text()) for p in sorted(folder.glob("*.json"))]
    print(f"{len(days)} days, {days[0]['day']} to {days[-1]['day']}\n")
    print(
        "Mean per day, in dollars; P&L before fees with its 95 % interval over days.\n"
    )
    print(
        "| configuration | fills | coins | spread | inventory | P&L before fees | days won "
        "| fees at 0.3 % | P&L after fees | refused | orders sent |"
    )
    print("|---|---|---|---|---|---|---|---|---|---|---|")
    for name in CONFIGURATIONS:
        runs = [d["configurations"][name] for d in days]

        def mean(get):
            return float(np.mean([get(r) for r in runs]))

        gross = np.array([r["account"]["pnl"] + r["account"]["fees"] for r in runs])
        low, high = interval(gross)
        print(
            f"| {name} | {mean(lambda r: r['account']['fills']):.0f} "
            f"| {mean(lambda r: r['coins']):.2f} "
            f"| {mean(lambda r: r['account']['spread']):.2f} "
            f"| {mean(lambda r: r['account']['inventory']):.2f} "
            f"| {gross.mean():.2f} [{low:.2f}, {high:.2f}] | {(gross > 0).sum()}/{len(gross)} "
            f"| {mean(lambda r: r['account']['fees']):.2f} "
            f"| {mean(lambda r: r['account']['pnl']):.2f} "
            f"| {mean(lambda r: r['account']['post_only_rejected']):.0f} "
            f"| {mean(lambda r: r['account']['orders_sent']):.0f} |"
        )
    print("\nPer coin traded, in dollars: spread earned, then markouts [95 %].\n")
    print(
        "| configuration | spread | "
        + " | ".join(f"after {h:.0f} s" for h in HORIZONS)
        + " | break-even fee |"
    )
    print("|---|---|" + "---|" * (len(HORIZONS) + 1))
    for name in CONFIGURATIONS:
        runs = [d["configurations"][name] for d in days]
        coins = [r["coins"] for r in runs]
        cells = [f"{sum(r['account']['spread'] for r in runs) / sum(coins):.2f}"]
        for h in range(len(HORIZONS)):
            top = [sum(r["markouts"][h]["dollars"]) for r in runs]
            bottom = [sum(r["markouts"][h]["coins"]) for r in runs]
            low, high = ratio_interval(top, bottom)
            cells.append(f"{sum(top) / sum(bottom):.2f} [{low:.2f}, {high:.2f}]")
        gross = sum(r["account"]["pnl"] + r["account"]["fees"] for r in runs)
        cells.append(f"{1e4 * gross / sum(r['notional'] for r in runs):.3f} bp")
        print(f"| {name} | " + " | ".join(cells) + " |")
    print("\nBase configuration, day by day, in dollars.\n")
    print(
        "| day | fills | spread | inventory | P&L before fees | fees at 0.3 % "
        "| largest inventory | seconds unknown |"
    )
    print("|---|---|---|---|---|---|---|---|")
    for d in days:
        r = d["configurations"]["base"]
        a = r["account"]
        print(
            f"| {d['day']} | {a['fills']} | {a['spread']:.2f} | {a['inventory']:.2f} "
            f"| {a['pnl'] + a['fees']:.2f} | {a['fees']:.2f} | {r['largest_inventory']:.3f} "
            f"| {a['unknown_seconds']:.1f} |"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run")
    run.add_argument("files", nargs="+", type=Path)
    run.add_argument("--calibration", type=Path, required=True)
    run.add_argument("--out", type=Path, required=True)
    run.add_argument("--jobs", type=int, default=1)
    commands.add_parser("report").add_argument("folder", type=Path)
    args = parser.parse_args()
    if args.command == "report":
        report(args.folder)
        return 0
    args.out.mkdir(parents=True, exist_ok=True)
    jobs = [(path, args.calibration, args.out) for path in args.files]
    with ProcessPoolExecutor(args.jobs) as pool:
        for result in pool.map(study_day, jobs):
            base = result["configurations"]["base"]["account"]
            print(result["day"], base["fills"], "fills", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
