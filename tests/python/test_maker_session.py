import numpy as np
import pytest

import quantmicrostructure as qm

TICK_SCALE = dict(sigma=0.3, gamma=0.5, k=4.0, A=0.2)
MARKET = dict(limit_rate=2.0, market_rate=1.5, cancel_rate=0.2, window=10)
SESSION = dict(
    order_size=1,
    inventory_limit=5,
    latency=0.05,
    maker_fee=0.0001,
    markout_horizons=[1.0, 10.0],
)
HEADER, RECORD = 8, 50


@pytest.fixture(scope="module")
def recording():
    return qm.simulate_zero_intelligence(duration=600.0, seed=11, **MARKET)


@pytest.fixture(scope="module")
def records(recording, tmp_path_factory):
    path = tmp_path_factory.mktemp("events") / "day.qmev"
    recording.write(str(path))
    return path.read_bytes()[HEADER:]


def run(records, cuts):
    session = qm.MakerSession(**SESSION)
    session.schedule(0, **TICK_SCALE)
    for start, end in zip([0, *cuts], [*cuts, len(records) // RECORD]):
        session.push_records(records[start * RECORD : end * RECORD])
        session.snapshot()
    session.finish()
    return session


def test_the_cuts_change_nothing_and_the_whole_replay_agrees(recording, records):
    n = len(records) // RECORD
    whole = run(records, [])
    cuts = np.sort(np.random.default_rng(3).integers(0, n, 40)).tolist()
    pieces = run(records, cuts)
    assert whole.snapshot() == pieces.snapshot()
    for a, b in zip(whole.fills().values(), pieces.fills().values()):
        np.testing.assert_array_equal(a, b)

    replay = qm.market_maker_replay(
        recording,
        latency=0.05,
        maker_fee=0.0001,
        inventory_limit=5,
        markout_horizons=[1.0, 10.0],
        **TICK_SCALE,
    )
    state = whole.snapshot()
    assert state["fills"] == len(replay["fills"]["ts"]) > 20
    assert state["pnl"] == pytest.approx(replay["pnl"])
    for part in ("spread", "inventory", "fees"):
        assert state[part] == pytest.approx(replay["decomposition"][part])
    found = [np.nanmean(m) for m in whole.fills()["markouts"]]
    np.testing.assert_allclose(found, replay["markouts"]["mean"])


def test_fills_can_be_read_from_the_last_one_seen(records):
    session = run(records, [])
    every, tail = session.fills(), session.fills(since=5)
    np.testing.assert_array_equal(every["ts"][5:], tail["ts"])
    np.testing.assert_array_equal(every["markouts"][1][5:], tail["markouts"][1])
    assert len(session.fills(since=10**9)["ts"]) == 0


def test_nothing_is_quoted_without_parameters(records):
    session = qm.MakerSession(**SESSION)
    session.push_records(records)
    state = session.snapshot()
    assert state["bid"] is None and state["ask"] is None and state["fills"] == 0
    with pytest.raises(ValueError):
        session.push_records(records[:-1])


def test_no_mid_before_the_first_book():
    assert qm.MakerSession(**SESSION).snapshot()["mid"] is None
