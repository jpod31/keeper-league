"""The league columnist (2026-12-01): a Monday column on every round.

Lucas asked for it "really in depth". Two parts:

1. facts(league_id, year, round): everything worth writing about, computed
   from the league's own tables and nothing else: every result and margin,
   the closest game and the thrashing, ladder movement, the round's best
   players and each club's best, points left on the bench (Coach IQ), streaks,
   season highs, the 7s, trades done that week, and next round's games.
2. write(): the site's OpenAI key turns the pack into an article. The model
   may only use the pack, so every number in the column can be traced.

Stored in league_column (one per league round), published to every coach's
notifications after a round is finalised (scoring_engine step 8), backfilled
for past rounds by scripts/write_columns.py.
"""

import json
import logging
import os
from collections import defaultdict
from datetime import datetime, timezone

import requests

from models.database import (
    db, AflPlayer, FantasyTeam, Fixture, RoundScore, Trade, TradeAsset,
)

log = logging.getLogger(__name__)
MODEL = "gpt-5.5"


def _ladder(league_id, year, upto):
    """[(team_id, wins, losses, draws, pts_for, pts_against, ladder_pts)] after round `upto`, sorted."""
    rows = defaultdict(lambda: [0, 0, 0, 0.0, 0.0])
    for f in Fixture.query.filter(Fixture.league_id == league_id, Fixture.year == year,
                                  Fixture.status == "completed", Fixture.afl_round <= upto,
                                  Fixture.is_final == False).all():   # noqa: E712
        h, a = float(f.home_score or 0), float(f.away_score or 0)
        for t, me, opp in ((f.home_team_id, h, a), (f.away_team_id, a, h)):
            r = rows[t]
            r[3] += me
            r[4] += opp
            if me > opp:
                r[0] += 1
            elif me < opp:
                r[1] += 1
            else:
                r[2] += 1
    table = [(t, w, l, d, pf, pa, w * 4 + d * 2) for t, (w, l, d, pf, pa) in rows.items()]
    table.sort(key=lambda x: (-x[6], -(x[4] and x[3] / x[4] or 0)))
    return table


def facts(league_id, year, rnd):
    teams = {t.id: t.name for t in FantasyTeam.query.filter_by(league_id=league_id).all()}
    fx = Fixture.query.filter_by(league_id=league_id, year=year, afl_round=rnd, status="completed").all()
    if not fx:
        return None
    scores = {r.team_id: r for r in RoundScore.query.filter(
        RoundScore.year == year, RoundScore.afl_round == rnd, RoundScore.team_id.in_(list(teams))).all()}

    def contributors(tid):
        rs = scores.get(tid)
        out = []
        for k, v in ((rs.breakdown or {}) if rs else {}).items():
            k = str(k)
            pid = int(k.split("_")[-1])
            out.append((pid, float(v or 0), k.startswith("emergency_")))
        return out

    pids = {pid for tid in teams for pid, _, _ in contributors(tid)}
    pl = {p.id: p for p in AflPlayer.query.filter(AflPlayer.id.in_(list(pids) or [0])).all()}

    # The club he played for THAT season: afl_team is his club now, and 40
    # players changed clubs in the 2026 trade period (Lachie Neale was being
    # called "(Collingwood)" in 2026 columns).
    from models.coach_iq import clubs_in
    club = clubs_in(year)

    def pname(pid):
        p = pl.get(pid)
        if p is None:
            p = pl[pid] = db.session.get(AflPlayer, pid)
        return f"{p.name} ({club.get(p.id) or p.afl_team})" if p else "a player"

    results = []
    for f in fx:
        h, a = float(f.home_score or 0), float(f.away_score or 0)
        win, lose = (f.home_team_id, f.away_team_id) if h >= a else (f.away_team_id, f.home_team_id)
        ws, ls = max(h, a), min(h, a)
        best = {}
        for tid in (f.home_team_id, f.away_team_id):
            c = sorted(contributors(tid), key=lambda x: -x[1])[:3]
            best[teams[tid]] = [{"player": pname(p), "score": round(s), "emergency": e} for p, s, e in c]
        results.append({"winner": teams[win], "loser": teams[lose], "winner_score": round(ws),
                        "loser_score": round(ls), "margin": round(ws - ls), "draw": h == a,
                        "best_players": best})
    results.sort(key=lambda r: r["margin"])

    all_scores = sorted(((s, tid, pid, e) for tid in teams for pid, s, e in contributors(tid)), reverse=True)
    top_players = [{"player": pname(pid), "club": teams[tid], "score": round(s)} for s, tid, pid, e in all_scores[:6]]

    # season context for the round's numbers
    earlier = RoundScore.query.filter(RoundScore.year == year, RoundScore.afl_round < rnd,
                                      RoundScore.team_id.in_(list(teams))).all()
    team_scores = sorted(((round(r.total_score or 0), teams[r.team_id]) for r in scores.values()), reverse=True)
    prev_best_team = max((r.total_score or 0 for r in earlier), default=0)
    prev_best_player = 0.0
    for r in earlier:
        for v in (r.breakdown or {}).values():
            prev_best_player = max(prev_best_player, float(v or 0))
    season_highs = []
    if team_scores and team_scores[0][0] > prev_best_team and earlier:
        season_highs.append(f"{team_scores[0][1]}'s {team_scores[0][0]} is the highest club score of the season.")
    if all_scores and all_scores[0][0] > prev_best_player and earlier:
        season_highs.append(f"{pname(all_scores[0][2])} scored {round(all_scores[0][0])}, the best individual score of the season.")

    before = _ladder(league_id, year, rnd - 1)
    after = _ladder(league_id, year, rnd)
    pos_before = {t[0]: i + 1 for i, t in enumerate(before)}
    ladder = [{"pos": i + 1, "club": teams.get(t[0], "?"), "wins": t[1], "losses": t[2], "draws": t[3],
               "points": t[6], "percentage": round(t[4] and t[3] / t[4] * 100, 1),
               "moved": (pos_before.get(t[0], i + 1) - (i + 1)) if before else 0}
              for i, t in enumerate(after)]

    # streaks after this round
    streaks = []
    for tid, name in teams.items():
        run, kind = 0, None
        for f in (Fixture.query.filter(Fixture.league_id == league_id, Fixture.year == year,
                                       Fixture.status == "completed", Fixture.afl_round <= rnd)
                  .filter(db.or_(Fixture.home_team_id == tid, Fixture.away_team_id == tid))
                  .order_by(Fixture.afl_round.desc()).all()):
            me, opp = ((f.home_score, f.away_score) if f.home_team_id == tid else (f.away_score, f.home_score))
            k = "won" if (me or 0) > (opp or 0) else "lost" if (me or 0) < (opp or 0) else "drew"
            if kind is None:
                kind = k
            if k != kind:
                break
            run += 1
        if run >= 3:
            streaks.append(f"{name} have {kind} {run} in a row.")

    # bench calls this round
    bench = []
    try:
        from models import coach_iq
        rows, _ = coach_iq._season(league_id, year, teams, coach_iq._slots(league_id))
        for r in sorted((r for r in rows if r["round"] == rnd), key=lambda r: -r["left"]):
            pairs = list(zip(r["should_play"], r["should_sit"]))[:2]
            bench.append({"club": teams[r["team_id"]], "left_on_bench": round(r["left"]),
                          "costliest": [f"{pname(i)} scored {round(si)} on the bench while {pname(o)} scored {round(so)} in the side"
                                        for (i, si), (o, so) in pairs if si > so]})
    except Exception:
        log.warning("columnist: bench calls failed", exc_info=True)

    sevens = []
    try:
        from models.database import Reserve7sFixture
        for f in Reserve7sFixture.query.filter_by(league_id=league_id, year=year, afl_round=rnd, status="completed").all():
            h, a = float(f.home_score or 0), float(f.away_score or 0)
            w, l = (f.home_team_id, f.away_team_id) if h >= a else (f.away_team_id, f.home_team_id)
            sevens.append(f"{teams.get(w)} beat {teams.get(l)} {round(max(h, a))} to {round(min(h, a))} in the 7s.")
    except Exception:
        pass

    trades = []
    nxt = Fixture.query.filter_by(league_id=league_id, year=year, afl_round=rnd + 1).all()
    for t in Trade.query.filter_by(league_id=league_id, status="accepted").all():
        when = t.responded_at
        if not when:
            continue
        # trades completed in the week leading into this round's results
        if _round_of_date(year, when) == rnd:
            got = defaultdict(list)
            for a in TradeAsset.query.filter_by(trade_id=t.id).all():
                if a.player_id:
                    p = db.session.get(AflPlayer, a.player_id)
                    got[a.to_team_id].append(p.name if p else "a player")
            trades.append({teams.get(k, "?"): v for k, v in got.items()})

    pos_after = {l["club"]: l["pos"] for l in ladder}
    next_games = [f"{teams.get(f.home_team_id)} ({_ordinal(pos_after.get(teams.get(f.home_team_id), 0))}) v "
                  f"{teams.get(f.away_team_id)} ({_ordinal(pos_after.get(teams.get(f.away_team_id), 0))})" for f in nxt]

    return {
        "league_round": rnd, "year": year, "results": results, "closest": results[0] if results else None,
        "biggest": results[-1] if results else None, "club_scores": [{"club": n, "score": s} for s, n in team_scores],
        "top_players": top_players, "season_highs": season_highs, "ladder": ladder, "streaks": streaks,
        "bench": bench[:3], "sevens": sevens, "trades": trades, "next_round": next_games,
        "opening_round": rnd == 0,
    }


def _round_of_date(year, dt):
    from models.database import AflGame
    g = (AflGame.query.filter(AflGame.year == year, AflGame.scheduled_start > dt)
         .order_by(AflGame.scheduled_start).first())
    return g.afl_round if g else None


def _ordinal(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}" if n else "?"


SCHEMA = {"type": "object", "additionalProperties": False, "required": ["headline", "standfirst", "sections", "pull_quote"],
          "properties": {
              "headline": {"type": "string"}, "standfirst": {"type": "string"}, "pull_quote": {"type": "string"},
              "sections": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                           "required": ["heading", "body"],
                           "properties": {"heading": {"type": "string"}, "body": {"type": "string"}}}}}}

BRIEF = (
    "You write the Monday column for a fantasy AFL keeper league played by six mates. Write about round {rnd} of {year} "
    "like a sharp Australian footy columnist: confident, funny where the facts allow, specific, never generic. "
    "Use ONLY the facts in the JSON below: every score, margin, name and ladder position must come from it, and do "
    "not add anything about real AFL matches or people beyond what it says. Clubs are the coaches' fantasy clubs; "
    "call them by their names. Australian English. No em dashes and no emojis. Short paragraphs.\n"
    "Shape: a headline (punchy, under 12 words), a standfirst (one sentence), then 4 to 6 sections with short "
    "headings: the match of the round (the closest), every other result with its story, the best players, the "
    "selection calls that cost (bench), the ladder and what it means, and a look at next round. Mention the 7s, "
    "streaks, season highs and trades when the facts have them. 600 to 900 words in all. pull_quote: one line from "
    "your own column worth putting in big type.\nFACTS:\n{facts}"
)


def write(pack):
    key = os.environ.get("OPENAI_API_KEY")
    if not key or not pack:
        return None
    r = requests.post("https://api.openai.com/v1/responses", timeout=240,
                      headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                      json={"model": MODEL, "input": BRIEF.format(rnd=pack["league_round"], year=pack["year"],
                                                                  facts=json.dumps(pack, ensure_ascii=False)),
                            "text": {"format": {"type": "json_schema", "name": "column", "schema": SCHEMA, "strict": True}}})
    if r.status_code != 200:
        log.warning("columnist: %s %s", r.status_code, r.text[:300])
        return None
    d = r.json()
    txt = next((c.get("text") for o in d.get("output", []) if o.get("type") == "message"
                for c in o.get("content", []) if c.get("type") == "output_text"), None)
    try:
        col = json.loads(txt or "")
    except ValueError:
        return None
    for k in ("headline", "standfirst", "pull_quote"):
        col[k] = col[k].replace("—", ",").replace("–", "-")
    for s in col["sections"]:
        s["body"] = s["body"].replace("—", ",").replace("–", "-")
    return col


def save(league_id, year, rnd, col, pack):
    from models.database import LeagueColumn
    row = LeagueColumn.query.filter_by(league_id=league_id, year=year, afl_round=rnd).first() \
        or LeagueColumn(league_id=league_id, year=year, afl_round=rnd)
    row.data = json.dumps(col)
    row.facts = json.dumps(pack)
    row.model = MODEL
    row.generated_at = datetime.now(timezone.utc)
    db.session.add(row)
    db.session.commit()
    return row


def publish(league_id, year, rnd, notify=True):
    """Write and save the column for a finalised round; tell every coach."""
    pack = facts(league_id, year, rnd)
    col = write(pack)
    if not col:
        return None
    save(league_id, year, rnd, col, pack)
    if notify:
        from models.notification_manager import create_notification
        for t in FantasyTeam.query.filter_by(league_id=league_id).all():
            create_notification(user_id=t.owner_id, league_id=league_id, notif_type="column",
                                title=col["headline"], body=col["standfirst"],
                                link=f"/leagues/{league_id}/column/{year}/{rnd}")
    return col


def columns(league_id):
    from models.database import LeagueColumn
    rows = LeagueColumn.query.filter_by(league_id=league_id).order_by(
        LeagueColumn.year.desc(), LeagueColumn.afl_round.desc()).all()
    out = []
    for r in rows:
        d = json.loads(r.data)
        out.append({"year": r.year, "round": r.afl_round, "headline": d.get("headline"),
                    "standfirst": d.get("standfirst")})
    return out


def column(league_id, year, rnd):
    from models.database import LeagueColumn
    r = LeagueColumn.query.filter_by(league_id=league_id, year=year, afl_round=rnd).first()
    if not r:
        return None
    d = json.loads(r.data)
    f = json.loads(r.facts or "{}")
    top = (f.get("club_scores") or [{}])[0]
    return {"year": r.year, "round": r.afl_round, **d,
            "results": f.get("results", []), "ladder": f.get("ladder", []),
            "top_club": top.get("club"), "top_score": top.get("score"),
            "top_players": f.get("top_players", [])[:3],
            "written": r.generated_at.isoformat() if r.generated_at else None}
