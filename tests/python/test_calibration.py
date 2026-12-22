import json
import lzma
from pathlib import Path

import numpy as np
import pytest
from calibration_markets import NANOS, quoted_market, stylised_book

import quantmicrostructure as qm
from quantmicrostructure import calibration as cal

HOUR = 3600


def measured(data, seconds, reps=200, block=5, horizons=(1, 10, 60)):
    arrays = cal.reduce_records([data], 0, seconds)
    arrays["start"] = 0
    assert arrays["quality"]["refused"] == 0
    return cal.estimate(
        arrays, 0, seconds // 60, horizons=horizons, lot=1.0, block=block, reps=reps
    )


def standard_error(values):
    return (values[2] - values[1]) / 3.92


@pytest.fixture(scope="module")
def known_market():
    truth = {"A": 0.05, "k": 0.01, "step": 200, "impact": 300}
    return truth, measured(quoted_market(12 * HOUR, 1, **truth), 12 * HOUR, block=30)


def test_recovers_the_fill_intensity(known_market):
    truth, (got, fit) = known_market
    for name in ("A", "k"):
        assert abs(got[name][0] - truth[name]) < 4 * standard_error(got[name])
        assert standard_error(got[name]) < 0.05 * truth[name]
    # The measured rate at a distance is the law itself.
    assert got["rate_100"][0] == pytest.approx(0.05 * np.exp(-1), rel=0.1)
    # The exponential law is right here: no heavier tail is found.
    assert got["tail_xi"][1] < 0.02
    assert fit["exp_ks"] < 1.36 / np.sqrt(fit["orders_fitted"])
    assert fit["exp_r2"] > 0.99


def test_recovers_volatility_and_response(known_market):
    truth, (got, _) = known_market
    sigma = np.sqrt(truth["step"] ** 2 + 2 * truth["A"] * truth["impact"] ** 2)
    for h in (1, 10, 60):
        assert abs(got[f"sigma_{h}s"][0] - sigma) < 4 * standard_error(
            got[f"sigma_{h}s"]
        )
    for h in (1, 10, 60):
        response = got[f"response_{h}s"]
        assert abs(response[0] - truth["impact"]) < 4 * standard_error(response)
    assert got["spread_mean"][0] == pytest.approx(2.0)
    assert got["spread_one_tick"][0] == 0.0


def test_finds_a_heavy_tail_and_its_exponent():
    data = quoted_market(12 * HOUR, 2, A=0.1, k=0.01, step=10, impact=0, xi=0.4)
    got, fit = measured(data, 12 * HOUR, block=30)
    # Beyond FIT_FROM a generalised Pareto law keeps its xi; its scale grows by xi x FIT_FROM.
    assert abs(got["tail_xi"][0] - 0.4) < 4 * standard_error(got["tail_xi"])
    assert abs(got["tail_scale"][0] - 104) < 4 * standard_error(got["tail_scale"])
    assert got["tail_xi"][1] > 0.2
    assert fit["exp_ks"] > 1.36 / np.sqrt(fit["orders_fitted"])


def test_order_flow_imbalance_gives_the_depth_of_the_stylised_book():
    data = stylised_book(4 * HOUR, 3, depth=50, rate=4.0, size=20)
    got, _ = measured(data, 4 * HOUR)
    assert (
        abs(got["ofi_beta"][0] - 1 / 100) < 4 * standard_error(got["ofi_beta"]) + 1e-4
    )
    # What is missing is the rounding of the price to a tick.
    assert got["ofi_r2"][0] > 0.95
    assert abs(got["kyle_lambda"][0] - 1 / 100) < 4 * standard_error(got["kyle_lambda"])
    # Trades are a third of the flow: they explain a third of the price.
    assert got["flow_r2"][0] == pytest.approx(1 / 3, abs=0.05)


def test_agrees_with_the_measures_of_the_library_on_a_simulated_market():
    seconds = 2 * HOUR
    market = qm.simulate_zero_intelligence(
        limit_rate=2.0,
        market_rate=0.7,
        cancel_rate=0.2,
        window=10,
        duration=float(seconds),
        seed=5,
    )
    tape = qm.build_tape(market)
    reducer = qm.DayReducer(0, seconds, cal.GRID)
    reducer.push_stream(market)
    reducer.finish(seconds * NANOS)
    arrays = reducer.arrays() | {"start": 0}
    got, _ = cal.estimate(arrays, 0, 120, horizons=(1,), lot=1.0, block=5, reps=100)
    assert got["spread_mean"][0] == pytest.approx(
        qm.time_weighted_spread(tape), rel=1e-3
    )
    assert got["order_rate"][0] == pytest.approx(0.7, rel=0.05)  # market_rate, per side
    # kyle_lambda() starts its intervals at the first quote, not at 0: another sample of the same.
    slope = qm.kyle_lambda(tape, 10.0)["slope"]
    assert abs(got["kyle_lambda"][0] - slope) < 3 * standard_error(got["kyle_lambda"])


def test_a_day_file_and_its_result(tmp_path):
    start = 1_796_515_200 * NANOS  # 2026-12-06
    arrays = np.frombuffer(
        quoted_market(86_400, 4, A=0.02, k=0.01, step=20, impact=5), np.uint8
    )
    records = arrays.reshape(-1, cal.RECORD_SIZE).copy()
    for column in (0, 8):
        ts = records[:, column : column + 8].copy().view("<i8")
        records[:, column : column + 8] = (ts + start).view(np.uint8).reshape(-1, 8)
    folder = tmp_path / "bitstamp" / "btcusd"
    folder.mkdir(parents=True)
    path = folder / "btcusd-2026-12-06.qmev.xz"
    path.write_bytes(lzma.compress(cal.MAGIC + records.tobytes(), preset=0))
    sidecar = {
        "venue": "bitstamp",
        "pair": "btcusd",
        "day": "2026-12-06",
        "tick_size": "0.01",
        "lot_size": "1",
        "events": len(records),
    }
    (folder / "btcusd-2026-12-06.json").write_text(json.dumps(sidecar))
    before = path.read_bytes()

    assert cal.main([str(path), "--out", str(tmp_path / "out")]) == 0
    written = tmp_path / "out" / "bitstamp" / "btcusd" / "btcusd-2026-12-06.json"
    result = json.loads(written.read_text())
    assert path.read_bytes() == before
    assert written.stat().st_size < 20_000
    assert result["quality"]["quoted_seconds"] == pytest.approx(86_400, abs=1)
    low, high = result["parameters"]["k"][1:]
    assert low < 0.01 * 1.02 and high > 0.01 * 0.98
    assert len(result["hours"]) == 24
    assert all(len(h["values"]) == len(result["hour_names"]) for h in result["hours"])

    # A day already written is left alone; a file that is not what its sidecar says is refused.
    stamp = written.stat().st_mtime_ns
    assert cal.main([str(path), "--out", str(tmp_path / "out")]) == 0
    assert written.stat().st_mtime_ns == stamp
    (folder / "btcusd-2026-12-06.json").write_text(json.dumps(sidecar | {"events": 3}))
    assert cal.main([str(path), "--out", str(tmp_path / "other")]) == 1
    assert not list((tmp_path / "other").rglob("*.json"))


def test_the_estimates_do_not_depend_on_the_number_of_threads(tmp_path):
    """And the module alone keeps numpy to one thread."""
    import os
    import subprocess
    import sys

    program = """
import json, sys
import numpy as np
from quantmicrostructure import calibration as cal
from calibration_markets import quoted_market
data = quoted_market(7200, 3, A=0.04, k=0.004, step=400, impact=370, xi=0.0, clustered=False)
arrays = cal.reduce_records([data], 0, 7200) | {"start": 0}
threads = int(open("/proc/self/status").read().split("Threads:")[1].split()[0])
found = cal.calibrate(arrays, lot=1.0, reps=200, hours=2)
json.dump([threads, found], sys.stdout)
"""
    clean = {k: v for k, v in os.environ.items() if not k.endswith("_NUM_THREADS")}
    clean["PYTHONPATH"] = str(Path(__file__).parent)

    def run(source, **limits):
        out = subprocess.run(
            [sys.executable, "-c", source],
            env=clean | limits,
            capture_output=True,
            check=True,
        )
        return json.loads(out.stdout)

    one, eight = (run(program, OPENBLAS_NUM_THREADS=n) for n in ("1", "8"))
    assert one[1] == eight[1]
    first = program.replace("import numpy as np\n", "")
    assert run(first)[0] == 1
