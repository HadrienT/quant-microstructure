"""The paper market maker on a recorded day: its settings, the parameters it takes from
the calibration of the day before, and its account in dollars and coins.

The study of ADR-017 (`scripts/market_maker_study.py`) and the live service of
data-ingest both go through here, so that they run the same thing."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Mapping

import numpy as np

from ._core import MakerSession

#: The volatility the quotes use: at 60 s, the time a position is held rather than
#: the time of a tick (daily calibration, ADR-016).
SIGMA = "sigma_60s"
HORIZONS = (1.0, 10.0, 60.0)
MONEY = ("pnl", "spread", "inventory", "fees")


@dataclass(frozen=True)
class Settings:
    """Quantities in coins, gamma per tick and per order of `order_size`, latency in
    seconds, fee as a fraction of the notional."""

    gamma: float = 1e-5
    order_size: float = 0.01
    inventory_limit: float = 0.1
    latency: float = 0.1
    maker_fee: float = 0.003
    skew: bool = True

    def as_dict(self) -> dict:
        return asdict(self)


def lots(coins: float, lot: float) -> int:
    count = round(coins / lot)
    if abs(count * lot - coins) > 1e-9 * coins:
        raise ValueError(f"{coins} is not a whole number of lots of {lot}")
    return count


def open_session(settings: Settings, lot: float) -> MakerSession:
    """A session that quotes nothing until it is given parameters."""
    return MakerSession(
        order_size=lots(settings.order_size, lot),
        inventory_limit=lots(settings.inventory_limit, lot),
        latency=settings.latency,
        maker_fee=settings.maker_fee,
        markout_horizons=list(HORIZONS),
        skew=settings.skew,
    )


def quoting_parameters(parameters: Mapping[str, float | None], gamma: float) -> dict:
    """The arguments of `MakerSession.schedule`, from the values of a calibrated day
    (ticks, seconds: the units of the quotes). Raises ValueError if one is missing: there
    is no default for a day that was not measured."""
    found = {"sigma": SIGMA, "k": "k", "A": "A"}
    values = {name: parameters.get(key) for name, key in found.items()}
    missing = [
        found[n] for n, v in values.items() if v is None or not np.isfinite(v) or v <= 0
    ]
    if missing:
        raise ValueError(f"the calibration has no usable {', '.join(missing)}")
    return {name: float(v) for name, v in values.items()} | {"gamma": gamma}


def in_units(snapshot: Mapping, tick: float, lot: float) -> dict:
    """A snapshot with prices and money in dollars and quantities in coins."""
    out = dict(snapshot)
    for name in ("bid", "ask", "mid"):
        out[name] = None if snapshot[name] is None else snapshot[name] * tick
    for name in ("bid_qty", "ask_qty", "position"):
        out[name] = snapshot[name] * lot
    for name in (*MONEY, "cash"):
        out[name] = snapshot[name] * tick * lot
    return out
