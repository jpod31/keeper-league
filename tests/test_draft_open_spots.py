"""Off-season draft: each club picks as many as it has open list spots, a
pass ends a club's draft, and the board follows the lists (Lucas, 2026-12-01)."""

from datetime import datetime, timezone

from werkzeug.security import generate_password_hash

from models.database import (
    League, FantasyTeam, FantasyRoster, AflPlayer, User, SeasonConfig,
    DraftSession, DraftPick, LongTermInjury,
)
from models import draft_live as D


def _league(db, sizes=(3, 4, 5), cap=6, pool=20):
    """Clubs with lists of the given sizes, cap `cap`, an initial draft done,
    the season in its off-season."""
    lg = League(name="L", commissioner_id=0, season_year=2026, scoring_type="supercoach",
                squad_size=cap, on_field_count=2, num_teams=len(sizes), status="offseason")
    db.session.add(lg)
    db.session.flush()
    db.session.add(SeasonConfig(league_id=lg.id, year=2026, season_phase="offseason"))
    teams = []
    pid = 0
    for i, n in enumerate(sizes):
        u = User(username=f"u{i}", email=f"u{i}@t.t", password_hash=generate_password_hash("x"), display_name=f"U{i}")
        db.session.add(u)
        db.session.flush()
        t = FantasyTeam(league_id=lg.id, owner_id=u.id, name=f"T{i}", draft_order=i + 1)
        db.session.add(t)
        db.session.flush()
        teams.append(t)
        for _ in range(n):
            pid += 1
            p = AflPlayer(name=f"Listed {pid}", afl_team="Sydney", position="MID", draft_score=10)
            db.session.add(p)
            db.session.flush()
            db.session.add(FantasyRoster(team_id=t.id, player_id=p.id, is_active=True))
    for k in range(pool):
        db.session.add(AflPlayer(name=f"Pool {k}", afl_team="Geelong",
                                 position="RUC" if k < 4 else "FWD", draft_score=100 - k))
    db.session.add(DraftSession(league_id=lg.id, draft_round_type="initial", status="completed",
                                completed_at=datetime.now(timezone.utc)))
    db.session.commit()
    s, err = D.create_draft_session(lg.id, supplemental=True)
    assert err is None
    s.status = "scheduled"
    db.session.commit()
    return lg, teams, s


def _upcoming(s):
    return [p.team_id for p in D.ordered_rows(s.id)[1]]


def _pick(s):
    st = D.get_draft_state(s.id)
    best = D.get_available_players(s.id, limit=1)[0]
    pk, err = D.make_pick(s.id, best.id, expected_pick_id=st["current_pick_id"])
    assert err is None, err
    return pk


def test_each_club_picks_its_open_spots(db):
    lg, (a, b, c), s = _league(db)
    D.sync_scheduled_board(s)
    up = _upcoming(s)
    assert up.count(a.id) == 3 and up.count(b.id) == 2 and up.count(c.id) == 1
    # later rounds run with only the clubs that still have room
    assert up == [a.id, b.id, c.id, a.id, b.id, a.id]


def test_board_follows_a_delisting_and_an_ltil_before_the_start(db):
    lg, (a, b, c), s = _league(db)
    D.sync_scheduled_board(s)
    FantasyRoster.query.filter_by(team_id=c.id).first().is_active = False      # delisted
    r = FantasyRoster.query.filter_by(team_id=b.id, is_active=True).first()
    db.session.add(LongTermInjury(league_id=lg.id, team_id=b.id, player_id=r.player_id,
                                  year=2026, status="approved"))
    db.session.commit()
    assert D.sync_scheduled_board(s) is True
    up = _upcoming(s)
    assert up.count(c.id) == 2 and up.count(b.id) == 3
    assert D.sync_scheduled_board(s) is False      # nothing moved, nothing written


def test_a_pass_ends_the_clubs_draft_and_uses_no_number(db):
    lg, (a, b, c), s = _league(db)
    D.start_draft(s.id)
    _pick(s)                                       # 1: a
    st = D.get_draft_state(s.id)
    assert st["current_team_id"] == b.id and st["current_pick"] == 2
    D.pass_pick(s.id, expected_pick_id=st["current_pick_id"])
    st = D.get_draft_state(s.id)
    assert b.id not in [u["team_id"] for u in st["upcoming"]]
    assert st["current_team_id"] == c.id and st["current_pick"] == 2
    assert [u["pick_number"] for u in st["upcoming"]] == list(range(2, 2 + len(st["upcoming"])))
    # undo gives b its picks back
    D.undo_pick(s.id)
    st = D.get_draft_state(s.id)
    assert st["current_team_id"] == b.id
    assert [u["team_id"] for u in st["upcoming"]].count(b.id) == 2


def test_a_stale_pick_never_lands_on_the_next_club(db):
    lg, (a, b, c), s = _league(db)
    D.start_draft(s.id)
    st = D.get_draft_state(s.id)
    _pick(s)
    pk, err = D.make_pick(s.id, D.get_available_players(s.id, limit=1)[0].id,
                          expected_pick_id=st["current_pick_id"])
    assert pk is None and err == D.MOVED_ON
    pk, err = D.auto_pick(s.id, a.id, expected_pick_id=st["current_pick_id"])
    assert pk is None and err == D.MOVED_ON


def test_no_position_is_locked_and_the_draft_fills_every_list(db):
    lg, (a, b, c), s = _league(db)
    D.start_draft(s.id)
    # a takes two rucks
    rucks = [p for p in D.get_available_players(s.id, position="RUC")]
    st = D.get_draft_state(s.id)
    D.make_pick(s.id, rucks[0].id, expected_pick_id=st["current_pick_id"])
    assert D.get_position_needs(lg.id, s.id, a.id)["blocked_positions"] == []
    while D.get_draft_state(s.id)["status"] == "in_progress":
        _pick(s)
    db.session.refresh(lg)
    assert lg.status == "offseason"
    assert all(D.team_list_size(lg, t.id) == 6 for t in (a, b, c))
    nums = [p.pick_number for p in D.ordered_rows(s.id)[0]]
    assert nums == list(range(1, 7))


def test_ending_early_leaves_no_fake_passes(db):
    lg, (a, b, c), s = _league(db)
    D.start_draft(s.id)
    _pick(s)
    D.end_draft(s.id)
    rows = DraftPick.query.filter_by(draft_session_id=s.id).all()
    assert len(rows) == 1 and not rows[0].is_pass
