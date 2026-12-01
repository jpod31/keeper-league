"""Trade advisor (2026-12-01): only deals that help both clubs, and every
yes or no shifts what comes next."""

import json
from models.trade_advisor import _features, _util, WINDOW_WEIGHTS, _key


class _P:
    def __init__(self, pos, age):
        self.position, self.age = pos, age


def test_a_window_decides_which_seasons_count():
    now_heavy = _util([10, 0, 0, -10], WINDOW_WEIGHTS["now"])
    later_heavy = _util([10, 0, 0, -10], WINDOW_WEIGHTS["future"])
    assert now_heavy > 0 > later_heavy


def test_features_describe_the_deal():
    players = {1: _P("DEF", 31), 2: _P("FWD/MID", 22)}
    x = _features({"partner_id": 9, "give": [1], "get": [2], "mine": [5, 0, 0, 20], "theirs": [0, 0, 0, 0]}, players)
    assert x["give:1"] == 1 and x["get:2"] == 1 and x["partner:9"] == 1
    assert x["getpos:FWD"] == 1 and x["givepos:DEF"] == 1
    assert x["younger"] > 0 and x["tilt_now"] < 0


def test_keys_are_stable_whatever_the_order():
    assert _key([3, 1], [9]) == _key([1, 3], [9])
