"""Coach achievements (2026-12-01): badges for coaches, not players,
earned from the league's whole history and so backdated from day one.

Each badge has three steps (bronze, silver, gold) on one number, the moments
it was earned, and the progress to the next step. "Shame" badges (the wooden
spoon, points left on the pine) are shown apart and never score.

Sources: completed fixtures and round scores (results), Coach IQ's round rows
(selection), accepted trades and future picks (trading), draft picks and SSP
signings (list building), the honours engine (flags, medals, club games),
player notes (involvement). Every badge reads history, never the current list
alone, except the ones about holding something now (picks, long stints).
"""

import time
from collections import defaultdict
from datetime import datetime

from models.database import (
    db, AflGame, DraftPick, DraftSession, FantasyRoster, FantasyTeam, Fixture,
    FutureDraftPick, League, PlayerNote, PlayerStat, RoundScore, Trade, TradeAsset,
)

TIERS = ("bronze", "silver", "gold")
TIER_POINTS = {"bronze": 1, "silver": 2, "gold": 4}

# key: (name, group, icon, steps, how it is earned, shame)
BADGES = {
    "flag":       ("Premiers", "Results", "bi-trophy-fill", (1, 2, 3), "Finish a season on top of the ladder.", False),
    "streak":     ("On A Heater", "Results", "bi-fire", (4, 6, 8), "Win this many matches in a row.", False),
    "smash":      ("Smashed Them", "Results", "bi-hammer", (400, 600, 800), "Win a match by this many points.", False),
    "heist":      ("Heist", "Results", "bi-safe2-fill", (1, 3, 5), "Win this many matches by 10 points or less.", False),
    "giant":      ("Giant Killer", "Results", "bi-lightning-charge-fill", (1, 3, 5), "Beat the club on top of the ladder this many times.", False),
    "bignight":   ("Big Night", "Results", "bi-stars", (2200, 2300, 2400), "Score this many in a round.", False),
    "sevens":     ("7s Premiers", "Results", "bi-7-square-fill", (1, 2, 3), "Finish a season on top of the 7s ladder.", False),
    "perfect":    ("Perfect Week", "Selection", "bi-bullseye", (1, 3, 5), "Bank the best side your list could have named, this many rounds.", False),
    "selector":   ("Sharpest Selector", "Selection", "bi-cpu-fill", (1, 2, 3), "Finish a season top of Coach IQ.", False),
    "fleeced":    ("Fleeced", "Trading", "bi-currency-exchange", (300, 600, 1000), "Win a trade by this many points: what came in outscored what went out, from the trade to the end of that season.", False),
    "dealer":     ("Deal Maker", "Trading", "bi-arrow-left-right", (1, 5, 10), "Complete this many trades.", False),
    "picks":      ("Pick Collector", "Trading", "bi-ticket-perforated-fill", (2, 4, 6), "Hold this many other clubs' draft picks at once.", False),
    "bloomer":    ("Late Bloomer", "List building", "bi-flower1", (1, 2, 3), "Draft a late pick (pick 100 or later in the first draft, any pick in a later one) who then blooms: 85 or more a game over 6 or more games, and 15 more than his last season before you drafted him (or his first AFL games).", False),
    "sspfind":    ("SSP Find", "List building", "bi-search-heart-fill", (1, 2, 3), "Sign a player in the SSP who averages 80 or more over 6 or more games that season.", False),
    "builttolast":("Built To Last", "List building", "bi-bricks", (50, 100, 150), "Have a player reach this many games for your club.", False),
    "loyal":      ("Mr Loyal", "List building", "bi-heart-fill", (3, 5, 8), "Keep one player on your list through this many seasons.", False),
    "medal":      ("Medal Maker", "List building", "bi-award-fill", (1, 2, 3), "Have the Keeper Medal winner on your list.", False),
    "scout":      ("Scout", "Involvement", "bi-journal-text", (10, 25, 50), "Write this many player notes.", False),
    "spoon":      ("Wooden Spoon", "Shame", "bi-emoji-frown-fill", (1, 2, 3), "Finish a season last.", True),
    "pine":       ("Left On The Pine", "Shame", "bi-hourglass-bottom", (1, 3, 5), "Leave 300 or more points on the bench in a round, this many times.", True),
}

_CACHE = {}


def _tier(value, steps):
    t = None
    for name, need in zip(TIERS, steps):
        if value >= need:
            t = name
    return t


def _next(value, steps):
    for name, need in zip(TIERS, steps):
        if value < need:
            return {"tier": name, "need": need, "to_go": need - value}
    return None


class _Ledger:
    """Values and moments per (team, badge)."""

    def __init__(self, teams):
        self.value = {tid: defaultdict(float) for tid in teams}
        self.events = {tid: defaultdict(list) for tid in teams}

    def count(self, tid, key, when, text):
        if tid in self.value:
            self.value[tid][key] += 1
            self.events[tid][key].append({"when": when, "text": text})

    def best(self, tid, key, value, when, text):
        if tid in self.value and value > self.value[tid][key]:
            self.value[tid][key] = value
            self.events[tid][key].append({"when": when, "text": text})


def _results(league_id, teams, L):
    fx = (Fixture.query.filter_by(league_id=league_id, status="completed")
          .order_by(Fixture.year, Fixture.afl_round, Fixture.id).all())
    by_year = defaultdict(list)
    for f in fx:
        by_year[f.year].append(f)
    streak = defaultdict(int)
    for year, fixtures in by_year.items():
        ladder = {tid: [0, 0.0, 0.0] for tid in teams}     # points, for, against
        rounds = sorted({f.afl_round for f in fixtures})
        for rnd in rounds:
            def key(t):
                p, a, b = ladder[t]
                return (p, a / b if b else 0)
            leader = max(ladder, key=key) if rnd != rounds[0] and any(v[0] for v in ladder.values()) else None
            for f in (x for x in fixtures if x.afl_round == rnd):
                hs, as_ = float(f.home_score or 0), float(f.away_score or 0)
                for me, opp, mine, theirs in ((f.home_team_id, f.away_team_id, hs, as_),
                                              (f.away_team_id, f.home_team_id, as_, hs)):
                    if me not in teams:
                        continue
                    when = {"year": year, "round": rnd}
                    on = f"R{rnd} {year}, v {teams[opp].name}" if opp in teams else f"R{rnd} {year}"
                    L.best(me, "bignight", mine, when, f"{mine:.0f} in {on}")
                    if mine > theirs:
                        streak[me] += 1
                        L.best(me, "streak", streak[me], when, f"{streak[me]} straight wins to {on}")
                        L.best(me, "smash", mine - theirs, when, f"Won by {mine - theirs:.0f}, {on}")
                        if mine - theirs <= 10:
                            L.count(me, "heist", when, f"Won by {mine - theirs:.0f}, {on}")
                        if leader is not None and opp == leader:
                            L.count(me, "giant", when, f"Beat the ladder leader, {on}")
                    elif mine < theirs:
                        streak[me] = 0
                    if me in ladder:
                        ladder[me][0] += 4 if mine > theirs else 2 if mine == theirs else 0
                        ladder[me][1] += mine
                        ladder[me][2] += theirs


def _honours(league_id, teams, L):
    from models.player_honours import league_honours
    data = league_honours(league_id)
    year_done = {}
    for (year,) in db.session.query(Fixture.year).filter_by(league_id=league_id).distinct():
        open_ = Fixture.query.filter(Fixture.league_id == league_id, Fixture.year == year,
                                     Fixture.status != "completed").count()
        year_done[year] = open_ == 0
    for year, s in (data.get("seasons") or {}).items():
        if not year_done.get(year):
            continue
        when = {"year": year, "round": 99}
        flag = s.get("flag") or {}
        if flag.get("team_id") in teams:
            L.count(flag["team_id"], "flag", when, f"{year} premiers")
        s7 = (s.get("sevens") or {}).get("flag") or {}
        if s7.get("team_id") in teams:
            L.count(s7["team_id"], "sevens", when, f"{year} 7s premiers")
    names = {}
    for pid, hs in (data.get("by_player") or {}).items():
        for h in hs:
            if h.get("kind") == "keepermedal" and h.get("team_id") in teams:
                if pid not in names:
                    from models.database import AflPlayer
                    p = db.session.get(AflPlayer, pid)
                    names[pid] = p.name if p else "A player"
                L.count(h["team_id"], "medal", {"year": h.get("year"), "round": 99},
                        f"{names[pid]}, {h.get('year')} Keeper Medal")
    for (tid, pid), games in (data.get("club_games") or {}).items():
        if tid in teams:
            from models.database import AflPlayer
            p = db.session.get(AflPlayer, pid)
            L.best(tid, "builttolast", games, None, f"{p.name if p else 'A player'}: {games} games for the club")


def _spoons(league_id, teams, L):
    from models.database import SeasonStanding
    for (year,) in db.session.query(Fixture.year).filter_by(league_id=league_id).distinct():
        if Fixture.query.filter(Fixture.league_id == league_id, Fixture.year == year,
                                Fixture.status != "completed").count():
            continue
        rows = SeasonStanding.query.filter_by(league_id=league_id, year=year).all()
        if len(rows) < 2:
            continue
        last = min(rows, key=lambda r: (r.ladder_points or 0, r.percentage or 0))
        L.count(last.team_id, "spoon", {"year": year, "round": 99}, f"{year} wooden spoon")


def _selection(league_id, teams, L):
    from models import coach_iq
    slots = coach_iq._slots(league_id)
    years = sorted({y for (y,) in db.session.query(Fixture.year).filter_by(
        league_id=league_id, status="completed").distinct()})
    rows = []
    for y in years:
        rows += coach_iq._season(league_id, y, teams, slots)[0]
    for r in rows:
        when = {"year": r["year"], "round": r["round"]}
        if r["left"] < 0.5:
            L.count(r["team_id"], "perfect", when, f"R{r['round']} {r['year']}: {r['banked']:.0f}, the best side possible")
        if r["left"] >= 300:
            L.count(r["team_id"], "pine", when, f"R{r['round']} {r['year']}: {r['left']:.0f} left on the bench")
    iq, history = coach_iq._rate(rows, list(teams))
    for y in years:
        if Fixture.query.filter(Fixture.league_id == league_id, Fixture.year == y,
                                Fixture.status != "completed").count():
            continue
        end = {}
        for tid, h in history.items():
            mine = [x for x in h if x["year"] == y]
            if mine:
                end[tid] = mine[-1]["iq"]
        if end:
            top = max(end, key=end.get)
            L.count(top, "selector", {"year": y, "round": 99}, f"{y}: Coach IQ {end[top]:.0f}, the league's best")


def _round_of(dt):
    """The first AFL round that starts after `dt` (a trade's effect begins
    there), as (year, round); None if no later round is on record."""
    if dt is None:
        return None
    g = (AflGame.query.filter(AflGame.scheduled_start > dt)
         .order_by(AflGame.scheduled_start).first())
    return (g.year, g.afl_round) if g else None


def _trading(league_id, teams, L):
    trades = Trade.query.filter_by(league_id=league_id, status="accepted").all()
    for t in trades:
        when_dt = t.responded_at or t.proposed_at
        when = {"date": when_dt.isoformat() if when_dt else None}
        other = {t.proposer_team_id: t.recipient_team_id, t.recipient_team_id: t.proposer_team_id}
        for tid in (t.proposer_team_id, t.recipient_team_id):
            if tid in teams and other.get(tid) in teams:
                L.count(tid, "dealer", when, f"Traded with {teams[other[tid]].name}")
        start = _round_of(when_dt)
        if not start:
            continue
        year, rnd = start
        moved = defaultdict(lambda: [0.0, 0.0])          # team -> [in, out]
        for a in TradeAsset.query.filter_by(trade_id=t.id).all():
            if not a.player_id:
                continue
            pts = (db.session.query(db.func.coalesce(db.func.sum(PlayerStat.supercoach_score), 0))
                   .filter(PlayerStat.player_id == a.player_id, PlayerStat.year == year,
                           PlayerStat.round >= rnd).scalar() or 0)
            moved[a.to_team_id][0] += pts
            moved[a.from_team_id][1] += pts
        for tid, (got, gave) in moved.items():
            if tid in teams and got - gave > 0:
                L.best(tid, "fleeced", got - gave, when,
                       f"v {teams[other[tid]].name}: {got:.0f} in, {gave:.0f} out over the rest of {year}")
    held = defaultdict(int)
    for fp in FutureDraftPick.query.filter_by(league_id=league_id).all():
        if fp.current_owner_id != fp.original_team_id:
            held[fp.current_owner_id] += 1
    for tid, n in held.items():
        L.best(tid, "picks", n, None, f"{n} other clubs' picks held")


def _season_avg(pid, year):
    rows = [s for (s,) in db.session.query(PlayerStat.supercoach_score).filter(
        PlayerStat.player_id == pid, PlayerStat.year == year).all() if s is not None]
    return (sum(rows) / len(rows), len(rows)) if rows else (0.0, 0)


def _list_building(league_id, teams, L):
    from models.database import AflPlayer
    league = db.session.get(League, league_id)
    sessions = DraftSession.query.filter_by(league_id=league_id, is_mock=False).all()
    for s in sessions:
        dyear = (s.completed_at or s.started_at or datetime.now()).year
        for pk in DraftPick.query.filter(DraftPick.draft_session_id == s.id, DraftPick.player_id.isnot(None)).all():
            late = s.draft_round_type != "initial" or (pk.pick_number or 0) >= 100
            if not late or pk.team_id not in teams:
                continue
            # His level before: the last season he played before the draft
            # (a draft held mid-season counts the season it was held in).
            before = 0.0
            for y in range((dyear if s.draft_round_type == "initial" else dyear) - 1, dyear - 6, -1):
                avg0, g0 = _season_avg(pk.player_id, y)
                if g0:
                    before = avg0
                    break
            for year in range(dyear, (league.season_year if league else dyear) + 1):
                on_list = FantasyRoster.query.filter_by(team_id=pk.team_id, player_id=pk.player_id).first()
                avg, games = _season_avg(pk.player_id, year)
                if on_list and games >= 6 and avg >= 85 and avg - before >= 15:
                    p = db.session.get(AflPlayer, pk.player_id)
                    was = f"from {before:.0f}" if before else "in his first AFL games"
                    L.count(pk.team_id, "bloomer", {"year": year, "round": 99},
                            f"{p.name}: pick {pk.pick_number}, {avg:.0f} a game in {year} ({was})")
                    break
    for r in FantasyRoster.query.join(FantasyTeam, FantasyTeam.id == FantasyRoster.team_id).filter(
            FantasyTeam.league_id == league_id, FantasyRoster.acquired_via == "ssp").all():
        year = r.acquired_at.year if r.acquired_at else None
        if not year:
            continue
        avg, games = _season_avg(r.player_id, year)
        if games >= 6 and avg >= 80:
            p = db.session.get(AflPlayer, r.player_id)
            L.count(r.team_id, "sspfind", {"year": year, "round": 99}, f"{p.name}: {avg:.0f} a game in {year}")
    if league:
        for r in FantasyRoster.query.join(FantasyTeam, FantasyTeam.id == FantasyRoster.team_id).filter(
                FantasyTeam.league_id == league_id, FantasyRoster.is_active == True).all():   # noqa: E712
            if not r.acquired_at:
                continue
            seasons = league.season_year - r.acquired_at.year + 1
            if r.team_id in teams and seasons > 0:
                p = db.session.get(AflPlayer, r.player_id)
                L.best(r.team_id, "loyal", seasons, None,
                       f"{p.name}: on the list since {r.acquired_at.year}")


def _involvement(league_id, teams, L):
    for tid, t in teams.items():
        n = PlayerNote.query.filter_by(user_id=t.owner_id).count()
        if n:
            L.value[tid]["scout"] = n


def _sig(league_id):
    return (
        db.session.query(db.func.count(Fixture.id), db.func.sum(Fixture.home_score)).filter(
            Fixture.league_id == league_id, Fixture.status == "completed").one(),
        Trade.query.filter_by(league_id=league_id, status="accepted").count(),
        db.session.query(db.func.count(PlayerNote.id)).scalar(),
        db.session.query(db.func.count(FantasyRoster.id)).scalar(),
    )


def build(league_id):
    sig = _sig(league_id)
    hit = _CACHE.get(league_id)
    if hit and hit[0] == sig and time.time() - hit[1] < 3600:
        return hit[2]

    teams = {t.id: t for t in FantasyTeam.query.filter_by(league_id=league_id).all()}
    L = _Ledger(teams)
    for step in (_results, _honours, _spoons, _selection, _trading, _list_building, _involvement):
        step(league_id, teams, L)

    catalogue = []
    for key, (name, group, icon, steps, how, shame) in BADGES.items():
        holders = []
        for tid in teams:
            v = L.value[tid].get(key, 0)
            t = _tier(v, steps)
            if t:
                holders.append({"team_id": tid, "tier": t, "value": round(v, 1)})
        holders.sort(key=lambda h: (-TIERS.index(h["tier"]), -h["value"]))
        catalogue.append({"key": key, "name": name, "group": group, "icon": icon, "steps": list(steps),
                          "how": how, "shame": shame, "holders": holders})

    coaches, recent = [], []
    for tid, t in teams.items():
        badges, points = [], 0
        for key, (name, group, icon, steps, how, shame) in BADGES.items():
            v = L.value[tid].get(key, 0)
            tier = _tier(v, steps)
            ev = sorted(L.events[tid].get(key, []), key=_when_key, reverse=True)
            if tier and not shame:
                points += TIER_POINTS[tier]
            badges.append({"key": key, "tier": tier, "value": round(v, 1),
                           "next": _next(v, steps), "moments": ev[:5]})
            if tier and ev:
                recent.append({"team_id": tid, "team": t.name, "key": key, "name": name, "tier": tier,
                               "shame": shame, "when": ev[0]["when"], "text": ev[0]["text"]})
        earned = [b for b in badges if b["tier"] and not BADGES[b["key"]][5]]
        coaches.append({
            "team_id": tid, "name": t.name, "logo": t.logo_url, "points": points,
            "counts": {x: sum(1 for b in earned if b["tier"] == x) for x in TIERS},
            "shame": sum(1 for b in badges if b["tier"] and BADGES[b["key"]][5]),
            "badges": badges,
        })
    coaches.sort(key=lambda c: (-c["points"], c["name"]))
    recent.sort(key=lambda r: _when_key(r), reverse=True)
    out = {"coaches": coaches, "catalogue": catalogue, "recent": recent[:12],
           "tiers": list(TIERS), "points": TIER_POINTS}
    _CACHE[league_id] = (sig, time.time(), out)
    return out


def _when_key(e):
    w = e.get("when") or {}
    if w.get("date"):
        try:
            d = datetime.fromisoformat(w["date"])
            return (d.year, 50, d.isoformat())
        except ValueError:
            return (0, 0, "")
    return (w.get("year") or 0, w.get("round") if w.get("round") is not None else 0, "")
