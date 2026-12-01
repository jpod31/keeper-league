"""Win probability (2026-12-01): certain once everything is in, even before,
and the side expected to score more is favoured."""

from models.win_prob import _prob


def test_even_sides_are_a_coin_flip():
    side = [(0.0, 100.0, 1.0)] * 23
    assert abs(_prob(side, side) - 0.5) < 1e-9


def test_finished_is_certain():
    assert _prob([(2000.0, 0.0, 0.0)], [(1999.0, 0.0, 0.0)]) == 1.0


def test_more_expected_is_favoured_and_time_left_matters():
    ahead = [(1000.0, 1000.0, 0.5)]
    behind = [(900.0, 1000.0, 0.5)]
    early = _prob(ahead, behind)
    late = _prob([(1950.0, 50.0, 0.05)], [(1850.0, 50.0, 0.05)])
    assert 0.5 < early < late
