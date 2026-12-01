"""Career games (2026-12-01): no player is left out because draftguru could
not match his name, and a namesake's games never count."""

from models.database import AflPlayer, AflListHistory, PlayerStat
from models.career_games import refresh


def _player(db, name, team, career=0):
    p = AflPlayer(name=name, afl_team=team, position="MID", career_games=career)
    db.session.add(p)
    db.session.flush()
    return p


def _games(db, p, year, n):
    for r in range(1, n + 1):
        db.session.add(PlayerStat(player_id=p.id, year=year, round=r, supercoach_score=80))


def _history(db, p, rows, stored_name=None):
    for season, club, g in rows:
        db.session.add(AflListHistory(player_id=p.id, player_name=stored_name or p.name,
                                      season=season, club=club, games=g))


def test_a_player_draftguru_missed_counts_our_own_games(db):
    p = _player(db, "Mitchell Edwards", "Geelong")
    _games(db, p, 2026, 20)
    db.session.commit()
    refresh(year=2026)
    assert db.session.get(AflPlayer, p.id).career_games == 20


def test_a_complete_record_can_lower_a_wrong_figure(db):
    p = _player(db, "Will Hayes", "Collingwood", career=23)   # namesake's games in it
    _history(db, p, [(2025, "Collingwood", 2), (2026, "Collingwood", 10)])
    _games(db, p, 2026, 10)
    db.session.commit()
    refresh(year=2026)
    assert db.session.get(AflPlayer, p.id).career_games == 12


def test_a_partial_record_never_lowers(db):
    p = _player(db, "Old Hand", "Carlton", career=200)
    _history(db, p, [(2015, "Carlton", 20)])                  # scrape stopped early
    db.session.commit()
    refresh(year=2026)
    assert db.session.get(AflPlayer, p.id).career_games == 200


def test_shared_names_use_draftguru_only(db):
    saints = _player(db, "Max King", "St Kilda", career=83)
    swans = _player(db, "Max King", "Sydney")
    _history(db, saints, [(2024, "St Kilda", 83), (2026, "St Kilda", 1)], "Max King (St Kilda)")
    _history(db, swans, [(2026, "Sydney", 0)], "Max King (Sydney)")
    _games(db, swans, 2026, 1)                                # the feed gave him the Saint's game
    db.session.commit()
    refresh(year=2026)
    assert db.session.get(AflPlayer, saints.id).career_games == 84
    assert db.session.get(AflPlayer, swans.id).career_games == 0
