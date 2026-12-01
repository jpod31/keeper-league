"""Scout's dossier (2026-12-01): for a young player, how likely he is to
get games, from his club's depth at his role, plus the latest news on him.

Lucas, picking draftees: "think about positional depth of the clubs they play
for ... how likely they are to play seniors ... if their midfield is young,
set and has a long way to go (ie. Hawthorn or North) it makes it hard to pick
them". That reasoning, done by hand on draft eve, is what this computes.

Path to games:
  his group   = players at his club in his line, by role (midfielders,
                defenders, forwards, rucks)
  in the side = those who played 10 or more games last season
  openings    = sides members aged 30 or more (their spots open within about
                two seasons) plus any spots the club cannot fill now
  settled     = side members aged 24 or under (they hold spots for years)
  queue       = young players (23 or under) in his group who have already
                played, are not yet regulars, and whose potential is at least
                his less 8
  rivals      = other new players in his group with potential at least his
  score       = 50 + 10 x openings - 3 x settled - 8 x queue - 4 x rivals
                + 2 x (his potential - 82) [+ 15 if he is already playing]
                [- 10 for a ruck aged 20 or under: rucks take years]
  Clear 65+, Medium 40 to 64, Hard under 40.

News: models/scout_news.py (OpenAI web search, cached per player).
"""

from models.database import db, AflPlayer, PlayerStat

GROUPS = {
    "MID": ("General Midfielder", "Inside Midfielder", "Wingman"),
    "DEF": ("General Defender", "Rebound Defender", "Small Defender", "Key Defender", "Intercept Defender"),
    "FWD": ("General Forward", "Small Forward", "Key Forward", "Hybrid Forward"),
    "RUC": ("Ruckman", "Forward/Ruck"),
}
SIDE = {"MID": 8, "DEF": 7, "FWD": 7, "RUC": 2}
WORD = {"MID": "midfield", "DEF": "defence", "FWD": "forward line", "RUC": "ruck"}


def group_of(p):
    for g, roles in GROUPS.items():
        if (p.role_detail or "") in roles:
            return g
    pos = (p.position or "MID").split("/")[0].upper()
    return pos if pos in GROUPS else "MID"


def _games(pids, year):
    return dict(db.session.query(PlayerStat.player_id, db.func.count(PlayerStat.id))
                .filter(PlayerStat.player_id.in_(list(pids) or [0]), PlayerStat.year == year)
                .group_by(PlayerStat.player_id).all())


def path_to_games(player):
    from models.years import stats_year
    year = stats_year()
    g = group_of(player)
    mates = [p for p in AflPlayer.query.filter(AflPlayer.listed(), AflPlayer.afl_team == player.afl_team).all()
             if group_of(p) == g]
    games = _games([p.id for p in mates], year)
    pot = player.potential or player.rating or 70

    from models.player_photos import photo_url

    def row(p):
        return {"id": p.id, "name": p.name, "age": p.age, "games": games.get(p.id, 0),
                "afl_team": p.afl_team, "position": p.position, "photo_url": photo_url(p.name),
                "career": p.career_games or 0, "rating": p.rating, "potential": p.potential,
                "cba": round(p.cba_pct or 0) if g in ("MID", "RUC") else None, "role": p.role_detail,
                "me": p.id == player.id}

    side = sorted((p for p in mates if games.get(p.id, 0) >= 10 and p.id != player.id),
                  key=lambda p: (-(p.cba_pct or 0) if g in ("MID", "RUC") else 0, -games.get(p.id, 0)))
    old = [p for p in side if (p.age or 0) >= 30]
    short = max(0, SIDE[g] - len(side))
    openings = len(old) + short
    queue = [p for p in mates if p.id != player.id and (p.age or 99) <= 23 and (p.career_games or 0) > 0
             and p not in side and (p.potential or 0) >= pot - 8]
    young_in_side = [p for p in side if (p.age or 99) <= 24]
    rivals = [p for p in mates if p.id != player.id and (p.career_games or 0) == 0 and (p.potential or 0) >= pot]
    playing = games.get(player.id, 0) >= 5

    young_ruck = g == "RUC" and (player.age or 99) <= 20 and not playing
    score = (50 + 10 * openings - 3 * len(young_in_side) - 8 * len(queue) - 4 * len(rivals)
             + 2 * (pot - 82) + (15 if playing else 0) - (10 if young_ruck else 0))
    score = max(5, min(95, round(score)))
    label = "Clear" if score >= 65 else "Medium" if score >= 40 else "Hard"

    def names(ps, n=4):
        bits = [f"{p.name} ({p.age})" for p in ps[:n]]
        return ", ".join(bits) + (f" and {len(ps) - n} more" if len(ps) > n else "")

    reasons = []
    if playing:
        reasons.append(f"Already in the side: {games.get(player.id, 0)} games last season.")
    if old:
        reasons.append(f"{len(old)} of {player.afl_team}'s regular {WORD[g]} players {'is' if len(old) == 1 else 'are'} 30 or older: {names(old)}.")
    if short:
        reasons.append(f"Only {len(side)} played 10 or more games in the {WORD[g]} last season, so there {'is a spot' if short == 1 else f'are {short} spots'} to win now.")
    if young_in_side:
        reasons.append(f"Young players already settled there, holding spots for years: {names(young_in_side)}.")
    if queue:
        reasons.append(f"Already played and ahead of him in the queue: {names(queue)}.")
    if rivals:
        reasons.append(f"Other new {WORD[g]} players at the club with as much potential: {names(rivals)}.")
    if young_ruck:
        reasons.append("Young rucks usually take three or four seasons to be ready.")
    if not old and not short and not playing:
        reasons.append(f"No regular in {player.afl_team}'s {WORD[g]} is 30 or older, so nothing opens soon.")

    side_age = round(sum(p.age or 0 for p in side) / len(side), 1) if side else None
    return {
        "group": g, "group_word": WORD[g], "label": label, "score": score, "reasons": reasons,
        "openings": openings, "queue": len(queue), "rivals": len(rivals), "side_age": side_age,
        "depth": {
            "side": [row(p) for p in side],
            "waiting": [row(p) for p in sorted((p for p in mates if p not in side),
                                               key=lambda p: (-(p.potential or 0), p.age or 99))],
        },
        "season": year,
    }


def dossier(player_id):
    p = db.session.get(AflPlayer, player_id)
    if not p:
        return None
    from models.scout_news import cached
    return {"player_id": p.id, "name": p.name, "afl_team": p.afl_team,
            "path": path_to_games(p), "news": cached(p.id)}
