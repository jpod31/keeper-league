"""Coach profiles (2026-12-01): how each coach runs their side, read from what
was saved every round. Shown beside Coach IQ on League > Coaches.

Lucas: "where are the changes per week, total changes, like more coach data,
better more nuanced insights into the coaches based on what we do, how we
strategise ... no wrong data".

Everything here is a count or a sum of saved facts, never a guess at intent:
  changes      players named in the 23 who were not in it the round before.
               A change is "chosen" when the player taken out played that
               round, "forced" when he did not (injured, omitted, bye).
  emergencies  call-ups the scoring engine made (round_score.breakdown), and
               the zero each one covered (bye, or not in his club's side).
  zeros        named players who did not play and no emergency covered.
  lines, flex, where the points came from, spread: the 23 that counted.
Judged numbers use Coach IQ's counted rounds (Opening Round and the dead last
round out); changes count every round from Round 1.
"""

from collections import Counter, defaultdict
from datetime import datetime
from statistics import pstdev

from models.database import (
    db, AflGame, AflPlayer, DelistAction, DelistPeriod, DraftPick, DraftSession,
    FantasyRoster, Trade,
)

ORIGIN = (("draft", "First draft"), ("supplemental", "Later drafts"), ("trade", "Trades"),
          ("ssp", "SSP signings"), ("commissioner", "Added by the commissioner"))
LINES = ("DEF", "MID", "RUC", "FWD", "FLEX")


def _age_at(dob, when):
    try:
        d = datetime.strptime((dob or "").strip(), "%d %b %Y")
    except ValueError:
        return None
    return (when - d).days / 365.25


def _origins(team_ids):
    """(team, player) -> [(acquired_at, method)] oldest first."""
    out = defaultdict(list)
    for r in FantasyRoster.query.filter(FantasyRoster.team_id.in_(list(team_ids))).all():
        out[(r.team_id, r.player_id)].append((r.acquired_at or datetime.min, r.acquired_via or "draft"))
    for v in out.values():
        v.sort()
    return out


def _origin_at(stints, tid, pid, when):
    rows = stints.get((tid, pid))
    if not rows:
        return None
    held = [m for at, m in rows if when is None or at <= when]
    return held[-1] if held else rows[0][1]


def _list_moves(league_id, team_ids, year):
    """Trades, delistings, SSP signings and draft picks made in calendar `year`."""
    lo, hi = datetime(year, 1, 1), datetime(year + 1, 1, 1)
    moves = {tid: Counter() for tid in team_ids}
    for t in Trade.query.filter_by(league_id=league_id, status="accepted").all():
        when = t.responded_at or t.proposed_at
        if when and lo <= when < hi:
            for tid in (t.proposer_team_id, t.recipient_team_id):
                if tid in moves:
                    moves[tid]["trades"] += 1
    periods = [p.id for p in DelistPeriod.query.filter_by(league_id=league_id).all()]
    for a in DelistAction.query.filter(DelistAction.delist_period_id.in_(periods or [0])).all():
        if a.team_id in moves and a.delisted_at and lo <= a.delisted_at < hi:
            moves[a.team_id]["delisted"] += 1
    for r in FantasyRoster.query.filter(FantasyRoster.team_id.in_(list(team_ids)),
                                        FantasyRoster.acquired_via == "ssp").all():
        if r.acquired_at and lo <= r.acquired_at < hi:
            moves[r.team_id]["ssp"] += 1
    sessions = [s.id for s in DraftSession.query.filter_by(league_id=league_id, is_mock=False).all()]
    for p in DraftPick.query.filter(DraftPick.draft_session_id.in_(sessions or [0]),
                                    DraftPick.player_id.isnot(None)).all():
        if p.team_id in moves and p.picked_at and lo <= p.picked_at < hi:
            moves[p.team_id]["picks"] += 1
            if p.is_auto_pick:
                moves[p.team_id]["auto_picks"] += 1
    return moves


def _season(league_id, year, teams, rows, counted, stints, names):
    from models.season_positions import for_season
    if not rows:
        return None
    positions = for_season(year)
    starts = dict(db.session.query(AflGame.afl_round, db.func.min(AflGame.scheduled_start))
                  .filter(AflGame.year == year).group_by(AflGame.afl_round).all())
    dobs = dict(db.session.query(AflPlayer.id, AflPlayer.dob).all())
    season_start = datetime(year, 3, 1)
    moves = _list_moves(league_id, list(teams), year)

    clubs = {}
    for tid in teams:
        mine = sorted((r for r in rows if r["team_id"] == tid), key=lambda r: r["round"])
        if not mine:
            continue
        judged = [r for r in mine if r["counted"]]
        weeks, prev = [], None
        ch_total = ch_chosen = ch_forced = 0
        for r in mine:
            named = set(r["named"])
            sc = r["round_scores"]
            w = {"round": r["round"], "counted": r["counted"], "banked": r["banked"],
                 "left": r["left"] if r["counted"] else None,
                 "emergencies": len(r["covered"]), "emergency_points": round(sum(s for _, _, s, _ in r["covered"])),
                 "zeros": len(r["zeros"]), "changes": None, "chosen": None, "forced": None,
                 "ins": [], "outs": [],
                 "came_on": [{"for": names.get(z), "em": names.get(e), "score": round(sc_), "why": why}
                             for z, e, sc_, why in r["covered"]],
                 "zero_players": [{"name": names.get(z), "why": why} for z, why in r["zeros"]]}
            if prev is not None:
                ins, outs = named - prev, prev - named
                chosen = [p for p in outs if p in sc]
                w.update(changes=len(ins), chosen=len(chosen), forced=len(outs) - len(chosen),
                         ins=[{"id": p, "name": names.get(p), "score": sc.get(p)} for p in sorted(ins, key=lambda p: -(sc.get(p) or 0))],
                         outs=[{"id": p, "name": names.get(p), "score": sc.get(p)} for p in sorted(outs, key=lambda p: -(sc.get(p) or 0))])
                ch_total += len(ins)
                ch_chosen += len(chosen)
                ch_forced += len(outs) - len(chosen)
            prev = named
            weeks.append(w)
        with_prev = [w for w in weeks if w["changes"] is not None]

        # the 23 that counted, over the judged rounds
        by_line, by_origin, games = Counter(), Counter(), Counter()
        flex = Counter()
        age_sum = age_n = 0
        for r in judged:
            when = starts.get(r["round"])
            for pid, slot in r["side"]:
                s = r["scores"].get(pid, 0) or 0
                by_line[slot] += s
                o = _origin_at(stints, tid, pid, when)
                if o:
                    by_origin[o] += s
                games[pid] += 1
                if slot == "FLEX":
                    flex["/".join(c for c in ("DEF", "MID", "RUC", "FWD") if c in (positions.get(pid) or set())) or "?"] += 1
                a = _age_at(dobs.get(pid), season_start)
                if a is not None:
                    age_sum += a
                    age_n += 1
        slots_filled = sum(len(r["side"]) for r in judged)
        line_total = sum(by_line.values()) or 1
        origin_total = sum(by_origin.values()) or 1
        banked = [r["banked"] for r in judged]
        top_flex = flex.most_common(1)[0] if flex else None
        most = games.most_common(1)[0] if games else None
        covered = [c for r in judged for c in r["covered"]]
        zeros = [z for r in judged for z in r["zeros"]]
        clubs[tid] = {
            "team_id": tid, "name": teams[tid].name,
            "rounds": len(mine), "judged_rounds": len(judged),
            "changes": {
                "total": ch_total,
                "per_round": round(ch_total / len(with_prev), 1) if with_prev else 0,
                "chosen": ch_chosen, "forced": ch_forced,
                "busiest": max(with_prev, key=lambda w: w["changes"])["round"] if with_prev else None,
                "busiest_n": max((w["changes"] for w in with_prev), default=0),
                "unchanged": sum(1 for w in with_prev if w["changes"] == 0),
            },
            "emergencies": {
                "calls": len(covered),
                "points": round(sum(s for _, _, s, _ in covered)),
                "for_out": sum(1 for c in covered if c[3] == "out"),
                "for_bye": sum(1 for c in covered if c[3] == "bye"),
            },
            "zeros": {"total": len(zeros), "bye": sum(1 for z in zeros if z[1] == "bye"),
                      "out": sum(1 for z in zeros if z[1] == "out"),
                      "unscored": sum(1 for z in zeros if z[1] == "unscored")},
            "lines": {k: round(by_line.get(k, 0) / line_total * 100, 1) for k in LINES},
            "flex": {"line": top_flex[0], "rounds": top_flex[1], "of": len(judged)} if top_flex else None,
            "origin": [{"key": k, "label": label, "pct": round(by_origin.get(k, 0) / origin_total * 100, 1),
                        "points": round(by_origin.get(k, 0))} for k, label in ORIGIN if by_origin.get(k)],
            "players_used": len(games),
            "most_used": {"id": most[0], "name": names.get(most[0]), "games": most[1]} if most else None,
            # an average age only when nearly every game has a date of birth behind it
            "age": round(age_sum / age_n, 1) if slots_filled and age_n / slots_filled >= 0.95 else None,
            "spread": round(pstdev(banked)) if len(banked) > 1 else 0,
            "best_round": max(judged, key=lambda r: r["banked"])["round"] if judged else None,
            "best_score": round(max(banked)) if banked else None,
            "worst_round": min(judged, key=lambda r: r["banked"])["round"] if judged else None,
            "worst_score": round(min(banked)) if banked else None,
            "moves": dict(moves.get(tid, {})),
            "weeks": weeks,
        }
    return {"year": year, "counted_rounds": counted, "clubs": list(clubs.values())}


def build(league_id, teams, seasons):
    """The latest season's profiles. seasons: {year: (rows, counted)} from
    coach_iq._season(all_rounds=True), so the rounds are read once."""
    if not seasons:
        return None
    year = max(seasons)
    rows, counted = seasons[year]
    names = dict(db.session.query(AflPlayer.id, AflPlayer.name).all())
    return _season(league_id, year, teams, rows, counted, _origins(teams), names)
