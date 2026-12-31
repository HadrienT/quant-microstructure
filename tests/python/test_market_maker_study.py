"""The study of ADR-017, from a recorded day to its tables, on a market built by hand."""

import json
import runpy
from pathlib import Path

import numpy as np
import pytest

import quantmicrostructure.calibration as cal
import quantmicrostructure.market_maker as mm
from calibration_markets import NANOS, RECORD, quoted_market

STUDY = Path(__file__).parents[2] / "scripts" / "market_maker_study.py"
START = 1_796_515_200 * NANOS  # 2026-12-06
LOT = 1e-8


@pytest.fixture(scope="module")
def day(tmp_path_factory):
    folder = tmp_path_factory.mktemp("day")
    events = np.frombuffer(
        quoted_market(7_200, 4, A=0.2, k=0.004, step=20, impact=5), RECORD
    ).copy()
    for column in ("ts", "ts_recv"):
        events[column] += START
    events["qty"] *= 10**6  # 0.01 coin
    path = folder / "btcusd-2026-12-06.qmev"
    path.write_bytes(cal.MAGIC + events.tobytes())
    (folder / "btcusd-2026-12-06.json").write_text(
        json.dumps({"tick_size": "0.01", "lot_size": "0.00000001"})
    )
    parameters = {"sigma_60s": [30.0, 0, 0], "k": [0.004, 0, 0], "A": [0.2, 0, 0]}
    (folder / "btcusd-2026-12-05.json").write_text(
        json.dumps({"parameters": parameters})
    )
    return path


def test_a_day_through_the_study(day, tmp_path, capsys):
    study = runpy.run_path(str(STUDY))
    result = study["study_day"]((day, day.parent, tmp_path))
    base = result["configurations"]["base"]
    account = base["account"]
    assert account["fills"] > 20 and base["takers"] == 0
    assert account["pnl"] == pytest.approx(
        account["spread"] + account["inventory"] - account["fees"]
    )
    assert account["fees"] == pytest.approx(0.003 * base["notional"])
    assert base["largest_inventory"] <= 0.1 + 1e-9
    # Quotes at 1/k = $2.50 and more from the mid, in dollars per coin.
    assert account["spread"] / base["coins"] > 2.5
    # The mid moves by a few cents after a fill here: almost all of it is kept.
    ten = base["markouts"][1]
    kept = sum(ten["dollars"]) / sum(ten["coins"])
    assert kept == pytest.approx(account["spread"] / base["coins"], rel=0.2)
    study["report"](tmp_path)
    printed = capsys.readouterr().out
    assert "| base |" in printed and "nan" not in printed


def test_no_default_for_a_day_that_was_not_measured():
    good = {"sigma_60s": 500.0, "k": 0.004, "A": 0.06}
    assert mm.quoting_parameters(good, 1e-5) == {
        "sigma": 500.0,
        "k": 0.004,
        "A": 0.06,
        "gamma": 1e-5,
    }
    for bad in ({}, good | {"k": None}, good | {"A": float("nan")}):
        with pytest.raises(ValueError):
            mm.quoting_parameters(bad, 1e-5)
    with pytest.raises(ValueError):
        mm.lots(1.5e-8, LOT)
