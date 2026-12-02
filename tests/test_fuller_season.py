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


def test_refill_takes_the_fuller_season_at_the_same_team_only(db, monkeypatch):
    import scrapers.junior_sources as js
    a = StateLeagueStat(player_name="Unlisted Junior", competition="nab", season=2026, team="Western Jets", matches=4,
                        kicks=10.0, frees_for=1.0)
    b = StateLeagueStat(player_name="Namesake Junior", competition="nab", season=2026, team="Oakleigh Chargers", matches=3)
    db.session.add_all([a, b])
    db.session.commit()
    pages = {
        "Unlisted Junior": [{"season": 2026, "comp": "nab", "team": "Western Jets", "matches": 16, "kicks": 160.0,
                             "goals_total": 8.0}],
        "Namesake Junior": [{"season": 2026, "comp": "nab", "team": "Sandringham Dragons", "matches": 17, "kicks": 170.0}],
    }
    monkeypatch.setattr(js, "fetch_rookieme", lambda name, numbered=False: pages.get(name, []))
    monkeypatch.setattr(js.time, "sleep", lambda s: None)
    checked, done = js.refill_cut_short("nab", 2026, below=20, log=lambda *_: None)
    assert (checked, done) == (2, 1)
    assert a.matches == 16 and a.kicks == 10.0 and a.goals == 8.0 and a.frees_for is None and a.player_id is None
    assert b.matches == 3                # another club's man of the same name is never taken
