"""A state-league row only ever moves to MORE games (2026-12-03: DFS Australia's 2026 Talent League and SANFL U18
stop at round 7 and its SANFL at 13, and the weekly feed was cutting wheeloratings' full SANFL season back to 13)."""
from models.database import StateLeagueStat
from scrapers.junior_sources import store


def _row(db, p, **kw):
    r = StateLeagueStat(player_name=p.name, competition="nab", season=2026, team="Western Jets", **kw)
    db.session.add(r)
    db.session.commit()
    return r


def test_a_fuller_season_replaces_a_feed_row_cut_short(db, seed_data):
    p = list(seed_data["players"].values())[0]
    r = _row(db, p, matches=4, kicks=11.5, frees_for=0.8, disposals=19.3)
    n = store(p, [{"season": 2026, "comp": "nab", "team": "Western Jets", "matches": 15, "kicks": 218.0,
                   "handballs": 99.0, "disposals": 317.0, "goals_total": 30.0}])
    db.session.commit()
    assert n == 1
    assert r.matches == 15 and r.kicks == round(218 / 15, 2) and r.goals == 30.0 and r.goals_avg == 2.0
    assert r.frees_for is None          # the partial season's number this source does not carry goes
    assert r.player_id == p.id


def test_a_shorter_season_never_replaces_a_fuller_one(db, seed_data):
    p = list(seed_data["players"].values())[0]
    r = _row(db, p, matches=15, kicks=14.5)
    n = store(p, [{"season": 2026, "comp": "nab", "team": "Western Jets", "matches": 4, "kicks": 46.0}])
    db.session.commit()
    assert n == 0 and r.matches == 15 and r.kicks == 14.5
