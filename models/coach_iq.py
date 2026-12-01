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

v2 (2026-12-01, docs/COACH_IQ_V2.md). Lucas: "does coach IQ account for
deliberate manouvers where you put a 0 on field to get the highest scoring
sub ... no wrong data".
  - The calls compare the best side with the 23 that COUNTED (_counted_side
    replays the engine's emergency call-ups from round_score.breakdown), so a
    player named to bring an emergency on is never called a mistake.
  - A club's 7s players that round are left out of its best side (the 7s is
    its own competition); what they would have added is `best_with_7s`.
  - Scores are as banked: breakdown values override late stat rows, and where
    the saved lineup was edited after the round, the scored 23 wins.
  - Past seasons use the club a player was on THAT year (clubs_in).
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


def clubs_in(year, pids=None):
    """pid -> the AFL club he was on in `year`. afl_player.afl_team is only
    the club NOW: 40 players changed clubs in the 2026 trade period, so a
    past season reads the list history, falling back to the current club."""
    from models.database import AflListHistory
    out = {}
    q = AflListHistory.query.filter(AflListHistory.season == year, AflListHistory.player_id.isnot(None))
    for r in sorted(q.all(), key=lambda r: -(r.games or 0)):
        out.setdefault(r.player_id, r.club)
    for pid, club in db.session.query(AflPlayer.id, AflPlayer.afl_team).all():
        out.setdefault(pid, club)
    return out


def _counted_side(field, em_on, breakdown, positions):
    """The 23 that actually scored, from the saved breakdown.

    field: [(pid, slot)] named in the 23, in slot order; em_on: [(pid, score)]
    emergencies who came on. Every named player saved at 0 did not play. The
    scoring engine gave each of them, in slot order, the highest-scoring
    unused emergency who could play that slot (any emergency for the flex).
    Replayed here with the positions held that season, so we know which zero
    each emergency covered. Returns (counted [(pid, slot)], covered {zero: em},
    uncovered [zero pids])."""
    zeros = [(p, slot) for p, slot in field if float(breakdown.get(str(p), 0) or 0) == 0]
    pending = sorted(em_on, key=lambda e: -e[1])
    used, covered = set(), {}
    for p, slot in zeros:
        for e, _ in pending:
            if e in used:
                continue
            pos = positions.get(e) or set()
            if slot == "FLEX" or not pos or slot in pos:
                used.add(e)
                covered[p] = e
                break
    # anything the replay could not place still came on: give it a zero
    left_em = [e for e, _ in pending if e not in used]
    for p, _ in zeros:
        if not left_em:
            break
        if p not in covered:
            covered[p] = left_em.pop(0)
    slot_of = dict(field)
    counted = [(p, slot) for p, slot in field if p not in covered]
    counted += [(e, slot_of[z]) for z, e in covered.items()]
    uncovered = [p for p, _ in zeros if p not in covered]
    return counted, covered, uncovered


def _season(league_id, year, teams, slots, all_rounds=False):
    """One row per club per round. By default only the counted rounds (Coach
    IQ's fair tests); all_rounds=True returns every completed league round,
    each with `counted` set, for the coach profiles."""
    from models.season_positions import for_season
    from models.database import AflGame, Reserve7sLineup
    cfg = SeasonConfig.query.filter_by(league_id=league_id, year=year).first()
    captain = bool(cfg.captain_scoring_enabled) if cfg and cfg.captain_scoring_enabled is not None else True
    done = sorted({f.afl_round for f in Fixture.query.filter_by(
        league_id=league_id, year=year, status="completed").all()})
    if not done:
        return [], []
    counted = _counted_rounds(league_id, year, done)
    rounds = done if all_rounds else counted
    positions = for_season(year)
    club = clubs_in(year)
    playing = defaultdict(set)
    for rnd, h, a in db.session.query(AflGame.afl_round, AflGame.home_team, AflGame.away_team).filter(
            AflGame.year == year).all():
        playing[rnd] |= {h, a}
    sc = defaultdict(dict)
    for pid, rnd, s in db.session.query(PlayerStat.player_id, PlayerStat.round, PlayerStat.supercoach_score
                                        ).filter(PlayerStat.year == year, PlayerStat.round.in_(rounds)).all():
        sc[rnd][pid] = s or 0
    saved = {(r.team_id, r.afl_round): r for r in RoundScore.query.filter(
        RoundScore.year == year, RoundScore.team_id.in_(list(teams)), RoundScore.afl_round.in_(rounds)).all()}
    lineups = {(l.team_id, l.afl_round): l.id for l in WeeklyLineup.query.filter(
        WeeklyLineup.year == year, WeeklyLineup.team_id.in_(list(teams)),
        WeeklyLineup.afl_round.in_(rounds)).all()}
    by_lineup = defaultdict(list)
    for s in LineupSlot.query.filter(LineupSlot.lineup_id.in_(list(lineups.values()) or [0])).all():
        by_lineup[s.lineup_id].append(s)
    sevens = defaultdict(set)
    for s in Reserve7sLineup.query.filter(Reserve7sLineup.league_id == league_id, Reserve7sLineup.year == year,
                                          Reserve7sLineup.afl_round.in_(rounds)).all():
        sevens[(s.team_id, s.afl_round)].add(s.player_id)

    rows = []
    for rnd in rounds:
        stats = sc.get(rnd, {})
        for tid in teams:
            lid = lineups.get((tid, rnd))
            rs = saved.get((tid, rnd))
            if lid is None or rs is None:
                continue
            slots_here = sorted(by_lineup.get(lid, []), key=lambda s: s.id)
            slot_of = {s.player_id: (s.position_code or "").upper() for s in slots_here}
            field = [(s.player_id, slot_of[s.player_id]) for s in slots_here
                     if not s.is_emergency and slot_of[s.player_id] in FIELD + ("FLEX",)]
            emergencies = [s.player_id for s in slots_here if s.is_emergency]
            bd = rs.breakdown if isinstance(rs.breakdown, dict) else {}
            em_on = [(int(k[10:]), float(v or 0)) for k, v in bd.items() if k.startswith("emergency_")]
            # The saved breakdown is what was scored. Where the saved lineup
            # was edited after the round (2026 Opening Round, four clubs), the
            # scored 23 wins; a slot the lineup no longer shows reads as flex.
            scored = [int(k) for k in bd if k.isdigit()]
            if scored and set(scored) != {p for p, _ in field}:
                field = [(p, slot_of.get(p) if slot_of.get(p) in FIELD + ("FLEX",) else "FLEX") for p in scored]
            # Scores as banked: a stat that arrived after the round was scored
            # (Connor MacDonald, 2026 R2, saved 0, stat 76) is not held against
            # the coach as a player he left out.
            scores = dict(stats)
            scores.update({int(k): float(v or 0) for k, v in bd.items() if k.isdigit()})
            scores.update(dict(em_on))
            side, covered, uncovered = _counted_side(field, em_on, bd, positions)
            # The 7s is its own competition: the coach's 7s players are not
            # second-guessed in the 23. What they would have added is kept apart.
            in7s = sevens.get((tid, rnd), set())
            squad = {s.player_id for s in slots_here}
            best, chosen = best_side(squad - in7s, scores, positions, slots, captain)
            best_all, _ = best_side(squad, scores, positions, slots, captain) if squad & in7s else (best, chosen)
            got = float(rs.total_score or 0)
            counted_ids = {p for p, _ in side}
            missed_in = sorted((p for p in chosen if p not in counted_ids), key=lambda p: -scores.get(p, 0))
            missed_out = sorted((p for p in counted_ids if p not in chosen), key=lambda p: scores.get(p, 0))
            def why(p):
                if club.get(p) not in playing.get(rnd, set()):
                    return "bye"
                return "unscored" if stats.get(p) else "out"
            rows.append({
                "year": year, "round": rnd, "team_id": tid, "counted": rnd in counted,
                "banked": round(got, 1), "best": round(best, 1), "best_with_7s": round(best_all, 1),
                "left": round(max(0.0, best - got), 1),
                "eff": min(1.0, got / best) if best > 0 else 1.0,
                "should_play": [(p, scores.get(p, 0)) for p in missed_in],
                "should_sit": [(p, scores.get(p, 0)) for p in missed_out],
                "emergency_ids": emergencies,
                "named": [p for p, _ in field],
                "side": side,
                "scores": {p: scores.get(p, 0) for p, _ in side},
                "covered": [(z, e, dict(em_on)[e], why(z)) for z, e in covered.items()],
                "zeros": [(z, why(z)) for z in uncovered],
                "captain_bonus": float(rs.captain_bonus or 0),
                "played": {p for p, _ in field if p in stats},
                "round_scores": stats,
            })
    return [r for r in rows if r["best"] > 0 or not r["counted"]], counted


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
    rows, counted, every = [], {}, {}
    for y in years:
        r, c = _season(league_id, y, teams, slots, all_rounds=True)
        every[y] = (r, c)
        rows += [x for x in r if x["counted"] and x["best"] > 0]
        counted[y] = c
    iq, history = _rate(rows, list(teams))

    pids = {p for r in rows for p, _ in r["should_play"] + r["should_sit"]}
    pids |= {p for r in rows for z, e, _, _ in r["covered"] for p in (z, e)}
    from models.player_photos import photo_url
    meta = {p.id: {"id": p.id, "name": p.name, "afl_team": p.afl_team, "photo_url": photo_url(p.name)}
            for p in AflPlayer.query.filter(AflPlayer.id.in_(list(pids) or [0])).all()}

    def calls(r):
        """What the best side had that the counted 23 did not, as two lists.
        Not paired: the best side often moves several players a line, so "X
        in for Y" would name a swap the coach could not have made."""
        came_on = {e for _, e, _, _ in r["covered"]}
        return {
            "in": [{**meta.get(p, {"id": p}), "score": s,
                    "was": "emergency" if p in r["emergency_ids"] else "bench"}
                   for p, s in r["should_play"]],
            "out": [{**meta.get(p, {"id": p}), "score": s,
                     "was": "came on" if p in came_on else ("did not play" if p not in r["played"] else "named")}
                    for p, s in r["should_sit"]],
            "came_on": [{"for": meta.get(z, {"id": z}), "em": {**meta.get(e, {"id": e}), "score": s}, "why": why}
                        for z, e, s, why in r["covered"]],
        }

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
            "sevens_cost": round(sum(r["best_with_7s"] - r["best"] for r in mine)),
            "history": h,
            "worst_rounds": [{"year": r["year"], "round": r["round"], "left": r["left"],
                              "banked": r["banked"], "best": r["best"], "calls": calls(r)}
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
                               "eff": round(r["eff"] * 100, 1), "calls": calls(r)})
    out = {
        "clubs": clubs,
        "latest": {"year": latest[0], "round": latest[1]} if latest else None,
        "latest_round": this_round,
        "rounds_counted": {str(y): c for y, c in counted.items()},
        "how": {"start": START, "step": STEP, "pull": PULL, "slots": slots},
    }
    from models.coach_style import build as styles
    out["styles"] = styles(league_id, teams, every)
    _memo.clear()
    _memo[sig] = out
    return out
