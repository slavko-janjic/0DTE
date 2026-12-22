"""The learned 10:30 model (docs/superpowers/specs/2026-12-22-learned-morning-design.md)."""
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pytest

from analytics import learned_morning as lm


def _bar(day, hour, minute, open_, close):          # January: ET = UTC - 5
    return (datetime(day.year, day.month, day.day, hour + 5, minute, tzinfo=timezone.utc),
            open_, max(open_, close), min(open_, close), close, 1.0)


def test_the_move_runs_from_the_open_to_the_last_price_before_1030():
    d = date(2025, 1, 6)
    rows = [_bar(d, 9, 30, 100, 101), _bar(d, 10, 0, 101, 102), _bar(d, 10, 30, 102, 150)]
    assert lm.moves_since_open(rows) == {d: pytest.approx(0.02)}      # 10:30's bar is the future


def test_a_day_missing_either_bar_has_no_move():
    d = date(2025, 1, 6)
    assert lm.moves_since_open([_bar(d, 9, 30, 100, 101)]) == {}
    assert lm.moves_since_open([_bar(d, 10, 0, 100, 101)]) == {}


def test_sizes_use_only_earlier_days():
    days = [date(2025, 1, 1) + timedelta(days=i) for i in range(22)]
    moves = {d: 0.01 for d in days}
    moves[days[-1]] = -0.01
    out = lm.sized(moves, days)
    assert days[0] not in out                         # nothing to size it against yet
    assert out[days[-1]] == pytest.approx(-0.5)       # a median-size move, down
    moves[days[-1]] = 9.0
    assert lm.sized(moves, days)[days[-2]] == out[days[-2]]


def test_breadth_counts_sectors_up_minus_down_and_needs_all_nine():
    d = date(2025, 1, 6)
    moves = {s: {d: 0.01} for s in lm.SECTORS}
    moves["XLE"][d] = -0.01
    moves["XLU"][d] = 0.0
    assert lm.breadth(moves, d) == pytest.approx(6 / 9)
    del moves["XLB"][d]
    assert lm.breadth(moves, d) is None


def _planted(seed=1):
    rng = np.random.default_rng(seed)
    rows = []
    for year in range(2016, 2024):
        for i in range(100):
            x = rng.uniform(-1, 1, len(lm.INPUTS))
            rows.append(lm.Row("SPY", date(year, 1, 1) + timedelta(days=i), tuple(x),
                               20 * x[5] + rng.normal(0, 5)))
    return rows


def test_it_finds_a_planted_signal_and_ignores_the_rest():
    model = lm.fit(_planted())
    w = dict(zip(lm.INPUTS, model["weights"]))
    assert w["chips"] == pytest.approx(20, abs=2)
    assert all(abs(v) < 2 for k, v in w.items() if k != "chips")


def test_out_of_year_predictions_never_see_their_own_year():
    rows = _planted()
    before = lm.out_of_year(rows, 0.1)
    changed = [r if r.day.year != 2020 else lm.Row(r.ticker, r.day, r.x, r.y + 1000) for r in rows]
    after = lm.out_of_year(changed, 0.1)
    for r in rows:
        same = after[(r.ticker, r.day)] == pytest.approx(before[(r.ticker, r.day)])
        assert same == (r.day.year == 2020)


def test_noise_is_not_mistaken_for_skill():
    rng = np.random.default_rng(3)
    rows = [lm.Row(r.ticker, r.day, r.x, rng.normal(0, 45)) for r in _planted()]
    model = lm.fit(rows)
    assert min(model["errors"].values()) > 0.98 * model["nothing"]      # no better than guessing zero
    assert max(abs(lm.predict(model["weights"], r.x)) for r in rows) < 15


def test_two_tickers_share_one_days_weight():
    d = date(2020, 1, 2)
    rows = [lm.Row("SPY", d, (0,) * 9, 0), lm.Row("QQQ", d, (0,) * 9, 0),
            lm.Row("SPY", date(2020, 1, 3), (0,) * 9, 0)]
    assert list(lm.day_weights(rows)) == [0.5, 0.5, 1.0]


def test_it_stands_aside_below_the_cost_of_a_trade():
    assert lm.decide(3.4) == 3.4 and lm.decide(-3.4) == -3.4
    assert lm.decide(3.39) == 0.0


def _excess(t, years):
    return {"days": 200, "mean": 5.0, "t": t,
            "years": {y: {"mean": v} for y, v in zip((2024, 2025, 2026), years)}}


@pytest.mark.parametrize("t, years, days, net, early, expected", [
    (2.41, (5, 5, 5), 100, 1.0, None, "PASS"),
    (2.41, (5, 5, 5), 99, 1.0, 9.0, "NO"),
    (2.00, (5, 5, 5), 100, 1.0, 3.0, "PROMISING"),
    (2.00, (5, 5, 5), 100, 1.0, 2.0, "NO"),
    (3.00, (9, 9, -1), 100, 1.0, 3.0, "NO"),
    (3.00, (5, 5, 5), 100, -0.1, 3.0, "NO"),
])
def test_verdicts(t, years, days, net, early, expected):
    assert lm.verdict(dict(_excess(t, years), days=days), {"mean": net}, early, 2.0) == expected
