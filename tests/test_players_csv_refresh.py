"""The players.csv refresh must never duplicate a player or undo newer data.

It once matched on name AND club, so anyone who had changed clubs came back as a
second player, and it wrote the file's blank ratings over the real ones.
"""

from types import SimpleNamespace

import app as app_module
from models.database import db, AflPlayer
from models.player import Player
from models.player_sync import match_people


def X(name, team, dob=None):
    return SimpleNamespace(name=name, team=team, dob=dob)


def P(name, team, dob=None):
    return SimpleNamespace(name=name, afl_team=team, dob=dob)


def test_traded_player_matches_his_row():
    p = P("Lachie Neale", "Collingwood", "24 May 1993")
    pairs, left = match_people([X("Lachie Neale", "Brisbane Lions", "24 May 1993")], [p])
    assert pairs[0][1] is p and not left


def test_namesakes_stay_apart():
    a, b = P("Max King", "St Kilda", "7 Jul 2000"), P("Max King", "Sydney", "1 Jan 2007")
    pairs, left = match_people(
        [X("Max King", "Sydney", "1 Jan 2007"), X("Max King", "St Kilda", "7 Jul 2000")], [a, b])
    assert [r for _x, r in pairs] == [b, a] and not left


def test_same_name_different_birthday_is_not_him():
    pairs, left = match_people([X("Max King", "Carlton", "7 Jul 2000")], [P("Max King", "Sydney", "1 Jan 2007")])
    assert not pairs and len(left) == 1


def test_refresh_adds_nobody_and_only_fills_blanks(app, monkeypatch, tmp_path):
    with app.app_context():
        neale = AflPlayer(name="Lachie Neale", afl_team="Collingwood", position="MID", age=34,
                          rating=86, potential=86, career_games=320)
        former = AflPlayer(name="Old Timer", afl_team="Carlton", position="DEF", list_status="former")
        db.session.add_all([neale, former])
        db.session.commit()
        ids = (neale.id, former.id)
        before = AflPlayer.query.count()

    (tmp_path / "players.csv").write_text("x")
    monkeypatch.setattr(app_module.config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr("models.player.load_players_csv", lambda: [
        Player(name="Lachie Neale", team="Brisbane Lions", position="MID/FWD", age=33, games=310, height=177),
        Player(name="Old Timer", team="Carlton", position="DEF", age=35),
        Player(name="Lennox Hoffman", team="Geelong", position="DEF", age=19),
    ])
    app_module._sync_players_to_db(app, force=True)

    with app.app_context():
        assert AflPlayer.query.count() == before
        n = db.session.get(AflPlayer, ids[0])
        assert (n.afl_team, n.position, n.age, n.rating, n.potential, n.career_games) == (
            "Collingwood", "MID", 34, 86, 86, 320)
        assert n.height_cm == 177
        assert db.session.get(AflPlayer, ids[1]).list_status == "former"
