"""Coach IQ (2026-12-01): how close each coach's side came to the best side
he could have named, every round, backdated over every completed season.

Lucas: "points left on the bench ... needs to be backdated to see where
things are at the moment, maybe an overall score that adjusts each week".

For a club and a round:
  named list  = every player in the saved lineup (the 23, bench, emergencies)
  best side   = the highest-scoring 23 that list could have fielded under the
                league's slots (6 DEF, 9 MID, 6 FWD, 1 RUC, 1 FLEX), with the
                positions each player held THAT season (season_positions), plus
                the captain's double when the season scored captains
  banked      = the round score actually saved (emergency call-ups included)
  efficiency  = banked / best side
Rounds that are not a fair test are left out, as in the Season Review: a
round in which most clubs did not play (Opening Round) and, in a league with
no finals, the last round, when sides are loaded for the 7s.

Coach IQ is a rating that moves every round: each round's efficiency against
the league's average that round, built up from 100. See _rate().
"""

from collections import defaultdict

import numpy as np
from scipy.optimize import linear_sum_assignment

from models.database import (
    db, AflGame, AflPlayer, FantasyTeam, Fixture, LeaguePositionSlot, LineupSlot,
    PlayerStat, RoundScore, SeasonConfig, WeeklyLineup,
)

FIELD = ("DEF", "MID", "FWD", "RUC")
START = 100.0
STEP = 5.0          # a round's result: 5 IQ points per 1% above the round's average
PULL = 0.2          # each round moves the IQ a fifth of the way to that result
_memo = {}


def _slots(league_id):
    """['DEF', 'DEF', ..., 'FLEX'] for the league's 23."""
    out = []
    for s in LeaguePositionSlot.query.filter_by(league_id=league_id).all():
        code = (s.position_code or "").upper()
        if code in FIELD or code in ("FLEX", "UTIL"):
            out += ["FLEX" if code == "UTIL" else code] * (s.count or 0)
    return out or ["DEF"] * 6 + ["MID"] * 9 + ["FWD"] * 6 + ["RUC"] + ["FLEX"]


def best_side(squad, scores, positions, slots, captain=False):
    """(total, [player ids]) of the best side `squad` could field.
    scores: pid -> score (0 if he did not play); positions: pid -> set."""
    pids = list(squad)
    if not pids:
        return 0.0, []
    neg = -1e6
    m = np.full((len(pids), len(slots)), neg)
    for i, pid in enumerate(pids):
        pos = positions.get(pid) or set()
        sc = float(scores.get(pid, 0) or 0)
        for j, slot in enumerate(slots):
            if slot == "FLEX" or slot in pos:
                m[i, j] = sc
    rows, cols = linear_sum_assignment(m, maximize=True)
    chosen = [pids[r] for r, c in zip(rows, cols) if m[r, c] > neg / 2]
    total = sum(float(scores.get(p, 0) or 0) for p in chosen)
    if captain and chosen:
        total += max(float(scores.get(p, 0) or 0) for p in chosen)
    return total, chosen


def _counted_rounds(league_id, year, rounds):
    """The rounds that are a fair test (see module doc)."""
    games = dict(db.session.query(AflGame.afl_round, db.func.count(AflGame.id))
                 .filter(AflGame.year == year).group_by(AflGame.afl_round).all())
    peak = max(games.values()) if games else 0
    full = [r for r in rounds if games.get(r, 0) >= peak * 0.6] or list(rounds)
    cfg = SeasonConfig.query.filter_by(league_id=league_id, year=year).first()
    if not ((cfg.finals_teams if cfg else 0) or 0) and len(full) > 1:
        full = full[:-1]
    return full


def _season(league_id, year, teams, slots):
    from models.season_positions import for_season
    cfg = SeasonConfig.query.filter_by(league_id=league_id, year=year).first()
    captain = bool(cfg.captain_scoring_enabled) if cfg and cfg.captain_scoring_enabled is not None else True
    done = sorted({f.afl_round for f in Fixture.query.filter_by(
        league_id=league_id, year=year, status="completed").all()})
    if not done:
        return [], []
    counted = _counted_rounds(league_id, year, done)
    positions = for_season(year)
    sc = {(pid, rnd): (s or 0) for pid, rnd, s in db.session.query(
        PlayerStat.player_id, PlayerStat.round, PlayerStat.supercoach_score
    ).filter(PlayerStat.year == year, PlayerStat.round.in_(counted)).all()}
    banked = {(r.team_id, r.afl_round): float(r.total_score or 0) for r in RoundScore.query.filter(
        RoundScore.year == year, RoundScore.team_id.in_(list(teams)), RoundScore.afl_round.in_(counted)).all()}
    lineups = {(l.team_id, l.afl_round): l.id for l in WeeklyLineup.query.filter(
        WeeklyLineup.year == year, WeeklyLineup.team_id.in_(list(teams)),
        WeeklyLineup.afl_round.in_(counted)).all()}
    by_lineup = defaultdict(list)
    for s in LineupSlot.query.filter(LineupSlot.lineup_id.in_(list(lineups.values()) or [0])).all():
        by_lineup[s.lineup_id].append(s)

    rows = []
    for rnd in counted:
        scores = {pid: v for (pid, r), v in sc.items() if r == rnd}
        for tid in teams:
            lid = lineups.get((tid, rnd))
            if lid is None or (tid, rnd) not in banked:
                continue
            slots_here = by_lineup.get(lid, [])
            squad = {s.player_id for s in slots_here}
            named = {s.player_id for s in slots_here
                     if not s.is_emergency and (s.position_code or "").upper() in FIELD + ("FLEX",)}
            best, chosen = best_side(squad, scores, positions, slots, captain)
            got = banked[(tid, rnd)]
            if best <= 0:
                continue
            missed_in = sorted((p for p in chosen if p not in named), key=lambda p: -scores.get(p, 0))
            missed_out = sorted((p for p in named if p not in chosen), key=lambda p: scores.get(p, 0))
            rows.append({
                "year": year, "round": rnd, "team_id": tid,
                "banked": round(got, 1), "best": round(best, 1),
                "left": round(max(0.0, best - got), 1),
                "eff": min(1.0, got / best),
                "should_play": [(p, scores.get(p, 0)) for p in missed_in],
                "should_sit": [(p, scores.get(p, 0)) for p in missed_out],
            })
    return rows, counted


def _rate(rows, team_ids):
    """Coach IQ, round by round. A round's result is 100 plus STEP points for
    every 1% his efficiency beat (or fell short of) the league's average that
    round. The IQ moves PULL of the way from where it was to that result, so
    it changes every week, recent rounds count most and one bad week does not
    sink a season. Everyone starts on 100; no lineup, no move."""
    by_round = defaultdict(dict)
    for r in rows:
        by_round[(r["year"], r["round"])][r["team_id"]] = r["eff"]
    iq = {tid: START for tid in team_ids}
    history = defaultdict(list)
    for key in sorted(by_round):
        effs = by_round[key]
        mean = sum(effs.values()) / len(effs)
        for tid in team_ids:
            if tid in effs:
                result = START + STEP * (effs[tid] - mean) * 100
                iq[tid] += PULL * (result - iq[tid])
            history[tid].append({"year": key[0], "round": key[1], "iq": round(iq[tid], 1),
                                 "eff": round(effs[tid] * 100, 1) if tid in effs else None,
                                 "league_eff": round(mean * 100, 1)})
    return iq, history


def build(league_id):
    sig = (league_id,) + tuple(db.session.query(db.func.count(RoundScore.id), db.func.max(RoundScore.id))
                               .join(FantasyTeam, FantasyTeam.id == RoundScore.team_id)
                               .filter(FantasyTeam.league_id == league_id).one())
    if sig in _memo:
        return _memo[sig]

    teams = {t.id: t for t in FantasyTeam.query.filter_by(league_id=league_id).all()}
    slots = _slots(league_id)
    years = sorted({y for (y,) in db.session.query(Fixture.year).filter_by(
        league_id=league_id, status="completed").distinct()})
    rows, counted = [], {}
    for y in years:
        r, c = _season(league_id, y, teams, slots)
        rows += r
        counted[y] = c
    iq, history = _rate(rows, list(teams))

    pids = {p for r in rows for p, _ in r["should_play"] + r["should_sit"]}
    from models.player_photos import photo_url
    meta = {p.id: {"id": p.id, "name": p.name, "afl_team": p.afl_team, "photo_url": photo_url(p.name)}
            for p in AflPlayer.query.filter(AflPlayer.id.in_(list(pids) or [0])).all()}

    def calls(r):
        """The swaps that cost the round: each player who should have played,
        paired with the named player he should have replaced."""
        out = []
        for (pin, sin), (pout, sout) in zip(r["should_play"], r["should_sit"]):
            if sin - sout <= 0:
                continue
            out.append({"in": {**meta.get(pin, {"id": pin}), "score": sin},
                        "out": {**meta.get(pout, {"id": pout}), "score": sout},
                        "cost": round(sin - sout, 1)})
        return out

    clubs = []
    for tid, t in teams.items():
        mine = [r for r in rows if r["team_id"] == tid]
        if not mine:
            continue
        banked = sum(r["banked"] for r in mine)
        best = sum(r["best"] for r in mine)
        h = history[tid]
        last = [x for x in h if x["eff"] is not None]
        prev = last[-2]["iq"] if len(last) > 1 else START
        worst = sorted(mine, key=lambda r: -r["left"])[:5]
        perfect = sum(1 for r in mine if r["left"] < 0.5)
        clubs.append({
            "team_id": tid, "name": t.name, "logo": t.logo_url,
            "iq": round(iq[tid], 1), "change": round(iq[tid] - prev, 1),
            "efficiency": round(banked / best * 100, 1) if best else 0.0,
            "left": round(sum(r["left"] for r in mine)),
            "left_per_round": round(sum(r["left"] for r in mine) / len(mine), 1),
            "rounds": len(mine), "perfect_rounds": perfect,
            "history": h,
            "worst_rounds": [{"year": r["year"], "round": r["round"], "left": r["left"],
                              "banked": r["banked"], "best": r["best"], "calls": calls(r)[:4]}
                             for r in worst],
        })
    clubs.sort(key=lambda c: -c["iq"])
    for i, c in enumerate(clubs, 1):
        c["rank"] = i

    latest = max(((r["year"], r["round"]) for r in rows), default=None)
    this_round = []
    if latest:
        for r in sorted((r for r in rows if (r["year"], r["round"]) == latest), key=lambda r: r["left"]):
            this_round.append({"team_id": r["team_id"], "name": teams[r["team_id"]].name,
                               "banked": r["banked"], "best": r["best"], "left": r["left"],
                               "eff": round(r["eff"] * 100, 1), "calls": calls(r)[:3]})
    out = {
        "clubs": clubs,
        "latest": {"year": latest[0], "round": latest[1]} if latest else None,
        "latest_round": this_round,
        "rounds_counted": {str(y): c for y, c in counted.items()},
        "how": {"start": START, "step": STEP, "pull": PULL, "slots": slots},
    }
    _memo.clear()
    _memo[sig] = out
    return out
