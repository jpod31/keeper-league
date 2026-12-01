"""Win probability for a matchup (2026-12-01).

Lucas picked "live win probability: each matchup gets a live chance-of-winning
line that moves as players score ... after the game the chart is the story of
the match".

A club's final score = what it has banked + what its players still to play
are expected to add. For each player in the side:
  game finished    his score, certain
  game under way   his score so far + his expected score for the time left
  game not started his expected score
Expected score = his average that season before this round (3 or more games),
otherwise blended with last season's, otherwise 70. Each player's score
spreads about 30% either side of expectation, shrinking with the time left
(variance x fraction left). The chance a club wins is the chance its total
beats the other's, from the two sums (normal approximation).

Live rounds store a snapshot each time the scores poll (win_prob_snapshot);
completed rounds before that are REPLAYED: every AFL game of the round in
kick-off order, a point at each quarter, the players of the two clubs in it
banking a quarter of their final score each quarter. The replay knows the
order games were played in and each player's final, not when in a game he
scored, and says so.
"""

import math
from collections import defaultdict
from datetime import datetime, timedelta

from models.database import (
    db, AflGame, AflListHistory, AflPlayer, Fixture, FantasyTeam, LineupSlot,
    PlayerStat, RoundScore, WeeklyLineup,
)

SPREAD = 0.30
GAME_MINUTES = 130
_memo = {}

ABBR = {"Adelaide": "ADE", "Brisbane Lions": "BRL", "Carlton": "CAR", "Collingwood": "COL", "Essendon": "ESS",
        "Fremantle": "FRE", "Geelong": "GEE", "Gold Coast": "GCS", "GWS": "GWS", "Hawthorn": "HAW",
        "Melbourne": "MEL", "North Melbourne": "NTH", "Port Adelaide": "PTA", "Richmond": "RIC",
        "St Kilda": "STK", "Sydney": "SYD", "West Coast": "WCE", "Western Bulldogs": "WBD"}


def _phi(z):
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


def _prob(home, away):
    """home/away: lists of (banked, expected_rest, fraction_rest)."""
    mean = sum(b + e for b, e, _ in home) - sum(b + e for b, e, _ in away)
    var = sum((SPREAD * e / max(f, 1e-9)) ** 2 * f if f > 0 else 0 for _, e, f in home + away)
    if var <= 1e-6:
        return 1.0 if mean > 0 else 0.0 if mean < 0 else 0.5
    return _phi(mean / math.sqrt(var))


def _expected(year, rnd, pids):
    rows = db.session.query(PlayerStat.player_id, PlayerStat.year, PlayerStat.round, PlayerStat.supercoach_score).filter(
        PlayerStat.player_id.in_(list(pids) or [0]), PlayerStat.year.in_([year, year - 1])).all()
    this, last = defaultdict(list), defaultdict(list)
    for pid, y, r, s in rows:
        if s is None:
            continue
        if y == year and r < rnd:
            this[pid].append(s)
        elif y == year - 1:
            last[pid].append(s)
    out = {}
    for pid in pids:
        a, b = this.get(pid, []), last.get(pid, [])
        if len(a) >= 3:
            out[pid] = sum(a) / len(a)
        elif a and b:
            w = len(a) / 3
            out[pid] = w * sum(a) / len(a) + (1 - w) * sum(b) / len(b)
        elif b:
            out[pid] = sum(b) / len(b)
        elif a:
            out[pid] = sum(a) / len(a)
        else:
            out[pid] = 70.0
    return out


def _clubs(year, pids):
    """player -> AFL club that season (list history, else his club now)."""
    club = {pid: c for pid, c in db.session.query(AflListHistory.player_id, AflListHistory.club).filter(
        AflListHistory.player_id.in_(list(pids) or [0]), AflListHistory.season == year).all()}
    for p in AflPlayer.query.filter(AflPlayer.id.in_(list(pids) or [0])).all():
        club.setdefault(p.id, p.afl_team)
    return club


def _side(fixture, tid):
    """The players who count for a club this round: from the saved score when
    the round is done (emergency call-ups included), else the named 23."""
    rs = RoundScore.query.filter_by(team_id=tid, year=fixture.year, afl_round=fixture.afl_round).first()
    if fixture.status == "completed" and rs and rs.breakdown:
        return [int(str(k).split("_")[-1]) for k in rs.breakdown]
    lu = WeeklyLineup.query.filter_by(team_id=tid, year=fixture.year, afl_round=fixture.afl_round).first()
    if not lu:
        return []
    return [s.player_id for s in LineupSlot.query.filter_by(lineup_id=lu.id).all()
            if not s.is_emergency and (s.position_code or "").upper() in ("DEF", "MID", "FWD", "RUC", "FLEX")]


def replay(fixture_id):
    if fixture_id in _memo:
        return _memo[fixture_id]
    f = db.session.get(Fixture, fixture_id)
    if not f or f.status != "completed":
        return None
    home, away = _side(f, f.home_team_id), _side(f, f.away_team_id)
    pids = set(home) | set(away)
    exp = _expected(f.year, f.afl_round, pids)
    final = {pid: (s or 0) for pid, s in db.session.query(PlayerStat.player_id, PlayerStat.supercoach_score).filter(
        PlayerStat.player_id.in_(list(pids) or [0]), PlayerStat.year == f.year, PlayerStat.round == f.afl_round).all()}
    club = _clubs(f.year, pids)
    from models.player_photos import photo_url
    plist = AflPlayer.query.filter(AflPlayer.id.in_(list(pids) or [0])).all()
    names = {p.id: p.name for p in plist}
    teams_of = {p.id: p.afl_team for p in plist}
    games = sorted(AflGame.query.filter_by(year=f.year, afl_round=f.afl_round).all(),
                   key=lambda g: g.scheduled_start or datetime.max)
    game_of = {}
    for g in games:
        game_of[g.home_team] = g
        game_of[g.away_team] = g
    done = {pid: 0.0 for pid in pids}         # fraction of his game played

    def state():
        def team(ids):
            out = []
            for pid in ids:
                frac = done[pid]
                out.append((final.get(pid, 0) * frac, exp[pid] * (1 - frac) if pid in final or frac < 1 else 0, 1 - frac))
            return out
        h, a = team(home), team(away)
        return _prob(h, a), sum(b + e for b, e, _ in h), sum(b + e for b, e, _ in a)

    p0, h0, a0 = state()
    points = [{"label": "Before the round", "game": None, "q": 0, "p": round(p0 * 100, 1),
               "home": round(h0), "away": round(a0)}]
    for g in games:
        ids = [pid for pid in pids if club.get(pid) in (g.home_team, g.away_team)]
        if not ids:
            continue
        for q in (1, 2, 3, 4):
            for pid in ids:
                done[pid] = q / 4
            p, h, a = state()
            when = g.scheduled_start + timedelta(minutes=GAME_MINUTES * q / 4) if g.scheduled_start else None
            label = f"{ABBR.get(g.home_team, g.home_team)} v {ABBR.get(g.away_team, g.away_team)}, " + (
                "full time" if q == 4 else f"quarter {q}")
            points.append({"label": label, "game": f"{g.home_team} v {g.away_team}", "q": q, "p": round(p * 100, 1),
                           "home": round(h), "away": round(a), "at": when.isoformat() if when else None,
                           "ids": ids})
    # swing moments: each AFL game from its first bounce to full time, and
    # the player in it who beat his expected score by most for the side it helped
    swings = []
    start_p = points[0]["p"]
    for i, cur in enumerate(points[1:], 1):
        if cur["q"] != 4:
            continue
        before = points[i - 4]["p"] if i >= 4 else start_p
        d = cur["p"] - before
        if abs(d) < 4:
            continue
        side_ids = home if d > 0 else away
        movers = sorted(((final.get(pid, 0) - exp[pid], pid) for pid in cur.get("ids", []) if pid in side_ids), reverse=True)
        star = movers[0][1] if movers and movers[0][0] > 0 else None
        swings.append({"label": cur["game"], "game": cur["game"], "from": before, "to": cur["p"], "change": round(d, 1),
                       "player": names.get(star) if star else None,
                       "player_team": teams_of.get(star) if star else None,
                       "photo_url": photo_url(names[star]) if star else None,
                       "i": i,
                       "player_score": round(final.get(star, 0)) if star else None,
                       "player_expected": round(exp[star]) if star else None})
    swings.sort(key=lambda s: -abs(s["change"]))
    for pt in points:
        pt.pop("ids", None)
    out = {"mode": "replay", "fixture_id": f.id, "home_id": f.home_team_id, "away_id": f.away_team_id,
           "points": points, "swings": swings[:4], "final": {"home": round(f.home_score or 0), "away": round(f.away_score or 0)}}
    _memo[fixture_id] = out
    return out


def now(fixture_id):
    """This moment's chance for a live or upcoming matchup, from the live feed."""
    f = db.session.get(Fixture, fixture_id)
    if not f:
        return None
    home, away = _side(f, f.home_team_id), _side(f, f.away_team_id)
    pids = set(home) | set(away)
    exp = _expected(f.year, f.afl_round, pids)
    club = _clubs(f.year, pids)
    stat = {pid: (s or 0) for pid, s in db.session.query(PlayerStat.player_id, PlayerStat.supercoach_score).filter(
        PlayerStat.player_id.in_(list(pids) or [0]), PlayerStat.year == f.year, PlayerStat.round == f.afl_round).all()}
    games = {}
    for g in AflGame.query.filter_by(year=f.year, afl_round=f.afl_round).all():
        games[g.home_team] = games[g.away_team] = g
    t = datetime.utcnow()

    def frac_left(pid):
        g = games.get(club.get(pid))
        if not g:
            return 0.0                         # bye: nothing to come
        if g.status == "complete":
            return 0.0
        if g.status == "live" and g.scheduled_start:
            gone = (t - g.scheduled_start).total_seconds() / 60 / GAME_MINUTES
            return max(0.05, min(1.0, 1 - gone))
        return 1.0

    def team(ids):
        out = []
        for pid in ids:
            fl = frac_left(pid)
            out.append((stat.get(pid, 0), exp[pid] * fl, fl))
        return out

    h, a = team(home), team(away)
    p = _prob(h, a)
    return {"p": round(p * 100, 1), "home": round(sum(b + e for b, e, _ in h)), "away": round(sum(b + e for b, e, _ in a)),
            "home_now": round(sum(b for b, _, _ in h)), "away_now": round(sum(b for b, _, _ in a)),
            "scores": {str(pid): stat.get(pid, 0) for pid in pids}}


def snapshot_round(league_id, year, rnd):
    """Called by the live poll: store this moment for every unfinished matchup."""
    from models.database import WinProbSnapshot
    for f in Fixture.query.filter_by(league_id=league_id, year=year, afl_round=rnd).filter(
            Fixture.status != "completed").all():
        cur = now(f.id)
        if not cur:
            continue
        last = (WinProbSnapshot.query.filter_by(fixture_id=f.id).order_by(WinProbSnapshot.id.desc()).first())
        if last and abs(last.home_p - cur["p"]) < 0.5 and (datetime.utcnow() - last.taken_at).total_seconds() < 600:
            continue
        db.session.add(WinProbSnapshot(fixture_id=f.id, taken_at=datetime.utcnow(), home_p=cur["p"],
                                       home_proj=cur["home"], away_proj=cur["away"],
                                       home_now=cur["home_now"], away_now=cur["away_now"]))
    db.session.commit()


def live(fixture_id):
    from models.database import WinProbSnapshot
    f = db.session.get(Fixture, fixture_id)
    if not f:
        return None
    snaps = WinProbSnapshot.query.filter_by(fixture_id=fixture_id).order_by(WinProbSnapshot.taken_at).all()
    cur = now(fixture_id)
    points = [{"label": (s.taken_at + timedelta(hours=10)).strftime("%a %I:%M%p").replace(" 0", " "), "p": s.home_p,
               "home": round(s.home_proj), "away": round(s.away_proj), "at": s.taken_at.isoformat()} for s in snaps]
    if cur:
        points.append({"label": "Now", "p": cur["p"], "home": cur["home"], "away": cur["away"]})
    swings = []
    for prev, c in zip(points, points[1:]):
        d = c["p"] - prev["p"]
        if abs(d) >= 4:
            swings.append({"label": c["label"], "game": None, "from": prev["p"], "to": c["p"], "change": round(d, 1),
                           "player": None, "player_score": None, "player_expected": None})
    swings.sort(key=lambda s: -abs(s["change"]))
    return {"mode": "live", "fixture_id": f.id, "home_id": f.home_team_id, "away_id": f.away_team_id,
            "points": points, "swings": swings[:4], "final": None}


def for_fixture(fixture_id):
    from models.database import WinProbSnapshot
    f = db.session.get(Fixture, fixture_id)
    if not f:
        return None
    if f.status == "completed" and not WinProbSnapshot.query.filter_by(fixture_id=fixture_id).first():
        return replay(fixture_id)
    return live(fixture_id)
