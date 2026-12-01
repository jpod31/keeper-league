"""Coach IQ's best side (2026-12-01): the highest-scoring 23 under the slots,
with each player only where his positions allow, the flex open to anyone."""

from models.coach_iq import best_side, _rate

SLOTS = ["DEF"] * 2 + ["MID"] * 2 + ["RUC"] + ["FLEX"]


def test_best_side_respects_positions_and_flex():
    pos = {1: {"DEF"}, 2: {"DEF"}, 3: {"DEF"}, 4: {"MID"}, 5: {"MID"}, 6: {"RUC"}, 7: {"FWD"}}
    scores = {1: 100, 2: 90, 3: 80, 4: 120, 5: 110, 6: 70, 7: 130}
    total, chosen = best_side(pos.keys(), scores, pos, SLOTS)
    # the FWD has no FWD slot here, but he is the best flex
    assert set(chosen) == {1, 2, 4, 5, 6, 7}
    assert total == 100 + 90 + 120 + 110 + 70 + 130


def test_best_side_doubles_the_captain_when_scored():
    pos = {1: {"MID"}, 2: {"MID"}}
    total, _ = best_side([1, 2], {1: 100, 2: 50}, pos, ["MID", "MID"], captain=True)
    assert total == 250


def test_rating_moves_toward_each_round_and_starts_at_100():
    rows = [{"year": 2026, "round": 1, "team_id": 1, "eff": .96},
            {"year": 2026, "round": 1, "team_id": 2, "eff": .92}]
    iq, hist = _rate(rows, [1, 2])
    assert iq[1] > 100 > iq[2]
    assert round(iq[1] - 100, 6) == round(100 - iq[2], 6)
