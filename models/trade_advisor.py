"""Trade advisor (2026-12-01).

Lucas: "pitches good opportunities depending on where that team sits,
analysis of their strengths, weaknesses, are they built for the now or for
the future? ... produce a bunch of suggested trades ... and then as you click
no, yes, etc. it tunes the trades even more".

1. Projections. Every rostered player's score now and each of the next three
   seasons, from the site's dynasty model (models/dynasty_sim.py: true level,
   personal ceiling, age curve).
2. Club profile. For each club and season, the best 23 its list can field
   (Coach IQ's solver, today's positions). From that: its rank now and in
   three years, its window (built for now, for the future, or both), each
   line's strength against the league, and the age of its side.
3. Deals. A deal's worth to a club is the change in its best 23, season by
   season, weighted by that club's window (a contender values this year, a
   rebuilder the later ones). Swaps are found cheaply from each player's
   marginal worth to each club, then the best are re-checked exactly. Only
   deals that help BOTH clubs are pitched: that is what makes one acceptable.
4. Tuning. Every yes or no is saved. Replaying them through a small logistic
   model learns what this coach wants (players he will not move, positions he
   wants, now against later, clubs he will deal with), which re-ranks the
   next batch. A player he keeps refusing to move stops being offered.
"""

import json
import math
import time
from collections import defaultdict
from datetime import datetime, timezone
from itertools import combinations

import numpy as np
from scipy.optimize import linear_sum_assignment

from models.database import db, AflPlayer, FantasyRoster, FantasyTeam

YEARS = 4                                  # this season and the next three
WINDOW_WEIGHTS = {
    "now":    (0.45, 0.30, 0.15, 0.10),
    "future": (0.10, 0.20, 0.30, 0.40),
    "both":   (0.25, 0.25, 0.25, 0.25),
}
WINDOW_WORDS = {
    "now": "built for now",
    "future": "built for the future",
    "both": "built to win now and later",
}
LINES = ("DEF", "MID", "FWD", "RUC")
_cache = {}


# ── projections ──────────────────────────────────────────────────────

def _now_level(p):
    """This season's level, as the dynasty model takes it (offset 0)."""
    sc, prev, games = p.sc_avg or 0, p.sc_avg_prev or 0, p.games_played or 0
    if sc > 0 and prev > 0 and games >= 5:
        return sc
    if sc > 0 and prev > 0:
        w = min(games / 10, 0.7)
        return sc * w + prev * (1 - w)
    if sc > 0:
        return sc
    if prev > 0:
        return prev
    return float(p.rating or 55)


def _projections(players):
    from models import dynasty_sim as D
    from models.profile_tags import compute_profile_tags
    tags = compute_profile_tags(AflPlayer.query.all()) or {}
    D._true_level_cache.clear()
    D._ceiling_cache.clear()
    D._precompute_true_levels([p.id for p in players])
    out = {}
    for p in players:
        ys = [round(_now_level(p), 1)]
        for k in range(1, YEARS):
            ys.append(D._project_player_at_age(p, (p.age or 25) + k, tags.get(p.id, {}), {}))
        out[p.id] = ys
    return out


# ── the best 23 ──────────────────────────────────────────────────────

def _slots(league_id):
    from models.coach_iq import _slots as s
    return s(league_id)


def _solve(pids, k, proj, pos, slots):
    """(total, {pid: slot}) of the best side these players field in season k."""
    pids = list(pids)
    if not pids:
        return 0.0, {}
    neg = -1e6
    m = np.full((len(pids), len(slots)), neg)
    for i, pid in enumerate(pids):
        sc = proj[pid][k]
        have = pos.get(pid, set())
        for j, slot in enumerate(slots):
            if slot == "FLEX" or slot in have:
                m[i, j] = sc
    r, c = linear_sum_assignment(m, maximize=True)
    picked = {pids[a]: slots[b] for a, b in zip(r, c) if m[a, b] > neg / 2}
    return sum(proj[p][k] for p in picked), picked


def _strength(pids, proj, pos, slots):
    return [_solve(pids, k, proj, pos, slots)[0] for k in range(YEARS)]


# ── club profiles ────────────────────────────────────────────────────

def _profile(tid, name, pids, proj, pos, slots, players):
    totals, sides = [], []
    for k in range(YEARS):
        t, side = _solve(pids, k, proj, pos, slots)
        totals.append(t)
        sides.append(side)
    lines = {}
    for k in (0, YEARS - 1):
        for line in LINES:
            got = [proj[p][k] for p, s in sides[k].items() if s == line]
            lines.setdefault(line, {})[k] = sum(got) / len(got) if got else 0
    ages = [players[p].age or 25 for p in sides[0]]
    return {"team_id": tid, "name": name, "totals": totals, "lines": lines,
            "side_now": sides[0], "age": sum(ages) / len(ages) if ages else 0}


def _rank(values, tid):
    order = sorted(values, key=lambda t: -values[t])
    return order.index(tid) + 1


def _classify(profiles):
    n = len(profiles)
    for k in range(YEARS):
        vals = {t: pr["totals"][k] for t, pr in profiles.items()}
        for t, pr in profiles.items():
            pr.setdefault("ranks", []).append(_rank(vals, t))
    for t, pr in profiles.items():
        now, later = pr["ranks"][0], pr["ranks"][-1]
        if now <= 2 and later <= 2:
            pr["window"] = "both"
        elif later < now:
            pr["window"] = "future"
        elif now < later:
            pr["window"] = "now"
        else:
            pr["window"] = "both" if now <= n / 2 else "future"
        pr["weights"] = WINDOW_WEIGHTS[pr["window"]]
    for line in LINES:
        for k in (0, YEARS - 1):
            vals = {t: pr["lines"][line][k] for t, pr in profiles.items()}
            for t, pr in profiles.items():
                pr.setdefault("line_ranks", {}).setdefault(line, {})[k] = _rank(vals, t)
    for t, pr in profiles.items():
        lr = pr["line_ranks"]
        pr["strengths"] = [l for l in LINES if lr[l][0] <= 2]
        pr["weaknesses"] = [l for l in LINES if lr[l][0] >= n - 1]
        pr["fading"] = [l for l in LINES if lr[l][YEARS - 1] - lr[l][0] >= 2]
        pr["rising"] = [l for l in LINES if lr[l][0] - lr[l][YEARS - 1] >= 2]
    return profiles


# ── the league state, cached ─────────────────────────────────────────

def _state(league_id):
    import config
    rows = (db.session.query(FantasyRoster.team_id, FantasyRoster.player_id)
            .join(FantasyTeam, FantasyTeam.id == FantasyRoster.team_id)
            .filter(FantasyTeam.league_id == league_id, FantasyRoster.is_active == True).all())   # noqa: E712
    sig = (league_id, config.CURRENT_YEAR, hash(tuple(sorted(rows))))
    hit = _cache.get(league_id)
    if hit and hit["sig"] == sig and time.time() - hit["ts"] < 1800:
        return hit
    teams = {t.id: t for t in FantasyTeam.query.filter_by(league_id=league_id).all()}
    lists = defaultdict(set)
    for tid, pid in rows:
        lists[tid].add(pid)
    players = {p.id: p for p in AflPlayer.query.filter(AflPlayer.id.in_([pid for _, pid in rows] or [0])).all()}
    proj = _projections(list(players.values()))
    pos = {pid: {c for c in (p.position or "MID").upper().split("/") if c in LINES} or {"MID"}
           for pid, p in players.items()}
    slots = _slots(league_id)
    profiles = _classify({tid: _profile(tid, t.name, lists[tid], proj, pos, slots, players)
                          for tid, t in teams.items()})
    st = {"sig": sig, "ts": time.time(), "teams": teams, "lists": lists, "players": players,
          "proj": proj, "pos": pos, "slots": slots, "profiles": profiles, "marg": {}}
    _cache[league_id] = st
    return st


def _margins(st, me):
    """Each player's worth to each club, season by season: what a club's best
    23 loses without one of its own (rem) and gains with someone else's (add)."""
    if me in st["marg"]:
        return st["marg"][me]
    lists, proj, pos, slots, prof = st["lists"], st["proj"], st["pos"], st["slots"], st["profiles"]
    base = {t: prof[t]["totals"] for t in lists}

    def rem(t, p):
        s = _strength(lists[t] - {p}, proj, pos, slots)
        return [base[t][k] - s[k] for k in range(YEARS)]

    def add(t, q):
        s = _strength(lists[t] | {q}, proj, pos, slots)
        return [s[k] - base[t][k] for k in range(YEARS)]

    others = [t for t in lists if t != me]
    out = {
        "rem_me": {p: rem(me, p) for p in lists[me]},
        "add_me": {q: add(me, q) for t in others for q in lists[t]},
        "rem": {t: {q: rem(t, q) for q in lists[t]} for t in others},
        "add": {t: {g: add(t, g) for g in lists[me]} for t in others},
    }
    st["marg"][me] = out
    return out


def _util(gains, weights):
    return sum(g * w for g, w in zip(gains, weights))


# ── tuning from yes / no ─────────────────────────────────────────────

def _features(deal, players):
    x = defaultdict(float)
    for g in deal["give"]:
        x[f"give:{g}"] += 1
        for c in (players[g].position or "MID").split("/")[:1]:
            x[f"givepos:{c}"] += 1
    for r in deal["get"]:
        x[f"get:{r}"] += 1
        for c in (players[r].position or "MID").split("/")[:1]:
            x[f"getpos:{c}"] += 1
    x[f"partner:{deal['partner_id']}"] += 1
    mine = deal["mine"]
    x["tilt_now"] += max(-2.0, min(2.0, (mine[0] - mine[-1]) / 10))
    age_in = sum(players[r].age or 25 for r in deal["get"]) / len(deal["get"])
    age_out = sum(players[g].age or 25 for g in deal["give"]) / len(deal["give"])
    x["younger"] += max(-2.0, min(2.0, (age_out - age_in) / 4))
    x["consolidate"] += len(deal["give"]) - len(deal["get"])
    return dict(x)


def _weights(team_id):
    from models.database import TradeAdviceVote
    w = defaultdict(float)
    for v in TradeAdviceVote.query.filter_by(team_id=team_id).order_by(TradeAdviceVote.id).all():
        x = json.loads(v.features or "{}")
        z = sum(w[k] * val for k, val in x.items())
        p = 1 / (1 + math.exp(-z))
        y = 1.0 if v.verdict else 0.0
        for k, val in x.items():
            w[k] += 0.6 * (y - p) * val
    return w


# ── deals ────────────────────────────────────────────────────────────

def _key(give, get):
    return "g" + "-".join(map(str, sorted(give))) + "_r" + "-".join(map(str, sorted(get)))


def _exact(st, me, partner, give, get):
    lists, proj, pos, slots, prof = st["lists"], st["proj"], st["pos"], st["slots"], st["profiles"]
    a = _strength((lists[me] - set(give)) | set(get), proj, pos, slots)
    b = _strength((lists[partner] - set(get)) | set(give), proj, pos, slots)
    mine = [a[k] - prof[me]["totals"][k] for k in range(YEARS)]
    theirs = [b[k] - prof[partner]["totals"][k] for k in range(YEARS)]
    return mine, theirs


def _candidates(st, me, partner):
    m = _margins(st, me)
    wm, wp = st["profiles"][me]["weights"], st["profiles"][partner]["weights"]
    mine_list, their_list = st["lists"][me], st["lists"][partner]

    def approx(give, get):
        mine = [sum(m["add_me"][r][k] for r in get) - sum(m["rem_me"][g][k] for g in give) for k in range(YEARS)]
        theirs = [sum(m["add"][partner][g][k] for g in give) - sum(m["rem"][partner][r][k] for r in get)
                  for k in range(YEARS)]
        return mine, theirs

    found = []
    for g in mine_list:
        for r in their_list:
            mi, th = approx([g], [r])
            found.append(([g], [r], _util(mi, wm), _util(th, wp)))
    # two-for-one both ways, from each side's most movable players
    cheap_me = sorted(mine_list, key=lambda g: _util(m["rem_me"][g], wm) - _util(m["add"][partner][g], wp))[:9]
    cheap_them = sorted(their_list, key=lambda r: _util(m["rem"][partner][r], wp) - _util(m["add_me"][r], wm))[:9]
    for g1, g2 in combinations(cheap_me, 2):
        for r in their_list:
            mi, th = approx([g1, g2], [r])
            found.append(([g1, g2], [r], _util(mi, wm), _util(th, wp)))
    for r1, r2 in combinations(cheap_them, 2):
        for g in mine_list:
            mi, th = approx([g], [r1, r2])
            found.append(([g], [r1, r2], _util(mi, wm), _util(th, wp)))
    good = [f for f in found if f[2] > 0.5 and f[3] > -0.5]
    good.sort(key=lambda f: -(f[2] + 0.6 * min(f[3], f[2])))
    return good[:40]


def _pitch(st, me, partner, deal):
    P, M = st["profiles"][partner], st["profiles"][me]
    players, proj = st["players"], st["proj"]
    y0 = datetime.now().year + (1 if datetime.now().month >= 10 else 0)
    later = y0 + YEARS - 1

    def who(pids):
        bits = []
        for p in pids:
            pl = players[p]
            a, b = proj[p][0], proj[p][-1]
            trend = f"{a:.0f} now, {b:.0f} by {later}" if abs(b - a) >= 4 else f"about {a:.0f} a game"
            bits.append(f"{pl.name} ({pl.age or '?'}, {trend})")
        return " and ".join(bits)

    them = f"{P['name']} are {WINDOW_WORDS[P['window']]}: {_ord(P['ranks'][0])} now, {_ord(P['ranks'][-1])} by {later}."
    need = ""
    if P["weaknesses"]:
        need = f" They are short in {_join([_line(l) for l in P['weaknesses']])}"
        need += f" and deep in {_join([_line(l) for l in P['strengths']])}." if P["strengths"] else "."
    elif P["fading"]:
        need = f" Their {_join([_line(l) for l in P['fading']])} {'fades' if len(P['fading']) == 1 else 'fade'} over the next three years."
    mine, theirs = deal["mine"], deal["theirs"]
    you = (f"Give {who(deal['give'])} for {who(deal['get'])}. "
           f"You {_gain(mine[0])} a round this season and {_gain(mine[-1])} by {later}; "
           f"they {_gain(theirs[0])} now and {_gain(theirs[-1])} by {later}.")
    fit = ""
    if M["window"] != P["window"]:
        fit = f" You are {WINDOW_WORDS[M['window']]}, they are not: each side gets the seasons it is playing for."
    return them + need + fit + " " + you


def _gain(v):
    v = round(v)
    return f"gain {v}" if v > 0 else f"lose {abs(v)}" if v < 0 else "break even"


def _ord(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def _line(l):
    return {"DEF": "defence", "MID": "midfield", "FWD": "attack", "RUC": "the ruck"}[l]


def _join(xs):
    xs = list(xs)
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]


def _player(st, pid):
    p = st["players"][pid]
    from models.player_photos import photo_url
    return {"id": pid, "name": p.name, "position": p.position, "afl_team": p.afl_team, "age": p.age,
            "photo_url": photo_url(p.name),
            "rating": p.rating, "potential": p.potential, "proj": [round(v, 1) for v in st["proj"][pid]]}


def _club_out(st, tid):
    pr = st["profiles"][tid]
    y0 = datetime.now().year + (1 if datetime.now().month >= 10 else 0)
    return {
        "team_id": tid, "name": pr["name"], "window": pr["window"], "window_words": WINDOW_WORDS[pr["window"]],
        "ranks": pr["ranks"], "totals": [round(t) for t in pr["totals"]],
        "seasons": [y0 + k for k in range(YEARS)], "age": round(pr["age"], 1),
        "strengths": pr["strengths"], "weaknesses": pr["weaknesses"],
        "fading": pr["fading"], "rising": pr["rising"],
        "lines": {l: {"now": round(pr["lines"][l][0], 1), "later": round(pr["lines"][l][YEARS - 1], 1),
                      "rank_now": pr["line_ranks"][l][0], "rank_later": pr["line_ranks"][l][YEARS - 1]}
                  for l in LINES},
    }


def advise(league_id, team_id, limit=12):
    from models.database import TradeAdviceVote
    st = _state(league_id)
    if team_id not in st["lists"]:
        return {"error": "No club"}
    voted = {v.key for v in TradeAdviceVote.query.filter_by(team_id=team_id).all()}
    w = _weights(team_id)
    keep = {int(k.split(":")[1]) for k, v in w.items() if k.startswith("give:") and v <= -1.2}
    wm = st["profiles"][team_id]["weights"]
    pool = []
    for partner in st["lists"]:
        if partner == team_id:
            continue
        for give, get, um, up in _candidates(st, team_id, partner):
            if _key(give, get) in voted or keep & set(give):
                continue
            pool.append((partner, give, get, um, up))
    # exact check, then rank with the coach's learned taste
    deals = []
    pool.sort(key=lambda d: -(d[3] + 0.6 * min(d[4], d[3])))
    for partner, give, get, _um, _up in pool[:90]:
        mine, theirs = _exact(st, team_id, partner, give, get)
        um, up = _util(mine, wm), _util(theirs, st["profiles"][partner]["weights"])
        if um <= 0.5 or up < 0:
            continue
        d = {"partner_id": partner, "give": give, "get": get, "mine": mine, "theirs": theirs}
        x = _features(d, st["players"])
        taste = sum(w.get(k, 0) * v for k, v in x.items())
        d.update(score=um + 0.6 * min(up, um) + 4.0 * taste, value_me=um, value_them=up,
                 taste=taste, features=x)
        deals.append(d)
    deals.sort(key=lambda d: -d["score"])
    # variety: no player in more than two suggestions, no more than four with one club
    out, used, per_club = [], defaultdict(int), defaultdict(int)
    for d in deals:
        ids = d["give"] + d["get"]
        if any(used[i] >= 2 for i in ids) or per_club[d["partner_id"]] >= 4:
            continue
        for i in ids:
            used[i] += 1
        per_club[d["partner_id"]] += 1
        out.append(d)
        if len(out) >= limit:
            break
    # A lesson shows once roughly three answers agree on it.
    learned = sorted(((k, v) for k, v in w.items() if abs(v) >= 0.7), key=lambda kv: -abs(kv[1]))[:8]
    return {
        "me": _club_out(st, team_id),
        "clubs": [_club_out(st, t) for t in st["lists"] if t != team_id],
        "deals": [{
            "key": _key(d["give"], d["get"]), "partner_id": d["partner_id"],
            "partner": st["profiles"][d["partner_id"]]["name"],
            "give": [_player(st, p) for p in d["give"]], "get": [_player(st, p) for p in d["get"]],
            "mine": [round(v, 1) for v in d["mine"]], "theirs": [round(v, 1) for v in d["theirs"]],
            "value_me": round(d["value_me"], 1), "value_them": round(d["value_them"], 1),
            "pitch": _pitch(st, team_id, d["partner_id"], d), "tuned": round(d["taste"], 2),
        } for d in out],
        "learned": [_learned_words(st, k, v) for k, v in learned],
        "votes": len(voted), "kept": [_player(st, p)["name"] for p in keep if p in st["players"]],
    }


def _learned_words(st, k, v):
    kind, _, val = k.partition(":")
    up = v > 0
    if kind == "give":
        name = st["players"][int(val)].name if int(val) in st["players"] else "a player"
        return f"Happy to move {name}" if up else f"Keeping {name}"
    if kind == "get":
        name = st["players"][int(val)].name if int(val) in st["players"] else "a player"
        return f"Interested in {name}" if up else f"Not after {name}"
    if kind == "getpos":
        return f"{'Wants' if up else 'Not after'} {_line(val)}"
    if kind == "givepos":
        return f"{'Will move' if up else 'Protecting'} {_line(val)}"
    if kind == "partner":
        t = st["teams"].get(int(val))
        return f"{'Likes' if up else 'Avoids'} dealing with {t.name if t else 'a club'}"
    if kind == "tilt_now":
        return "Wants help this season" if up else "Thinking of later seasons"
    if kind == "younger":
        return "Wants younger" if up else "Happy to go older"
    if kind == "consolidate":
        return "Likes two-for-one upgrades" if up else "Prefers to keep numbers"
    return k


def vote(league_id, team_id, user_id, key, verdict):
    """Save a yes or no on a suggestion. The deal is rebuilt from its key so
    its features are the ones the coach saw."""
    from models.database import TradeAdviceVote
    st = _state(league_id)
    try:
        g, r = key[1:].split("_r")
        give = [int(x) for x in g.split("-") if x]
        get = [int(x) for x in r.split("-") if x]
    except ValueError:
        return False, "Bad suggestion"
    partner = next((t for t, l in st["lists"].items() if set(get) <= l and t != team_id), None)
    if partner is None or not set(give) <= st["lists"].get(team_id, set()):
        return False, "Those players have moved since"
    mine, theirs = _exact(st, team_id, partner, give, get)
    x = _features({"partner_id": partner, "give": give, "get": get, "mine": mine, "theirs": theirs}, st["players"])
    old = TradeAdviceVote.query.filter_by(team_id=team_id, key=key).first()
    if old:
        old.verdict, old.features = bool(verdict), json.dumps(x)
    else:
        db.session.add(TradeAdviceVote(team_id=team_id, user_id=user_id, key=key, partner_id=partner,
                                       verdict=bool(verdict), features=json.dumps(x),
                                       created_at=datetime.now(timezone.utc)))
    db.session.commit()
    return True, None


def reset(team_id):
    from models.database import TradeAdviceVote
    TradeAdviceVote.query.filter_by(team_id=team_id).delete()
    db.session.commit()
