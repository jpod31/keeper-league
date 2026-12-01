"""AFL career games, kept current (2026-11-27).

afl_player.career_games was loaded once from a CSV and never moved, so after
the 2026 season every established player read a year short (Dan Houston 189,
which is his total to the end of 2025). Lucas: "these numbers need updating".

  career games = draftguru games for every past season (finals included)
               + this season: draftguru's figure or the games in our own
                 stats feed (player_stat), whichever is higher, so the
                 number moves every week in season without a re-scrape.

refresh() is cheap (database only) and runs daily; the draftguru history
itself is re-scraped once a year after the season (scheduler).
"""

import logging
from collections import defaultdict

from models.database import db, AflPlayer, AflListHistory, PlayerStat

logger = logging.getLogger(__name__)


def refresh(year=None):
    """Recompute career_games: draftguru history where we have it, our own
    stats feed for a listed player with none. Returns how many changed."""
    from models.years import stats_year
    year = year or stats_year()
    history = defaultdict(dict)                 # pid -> {season: games}
    for pid, season, g in db.session.query(AflListHistory.player_id, AflListHistory.season, AflListHistory.games).filter(
            AflListHistory.player_id.isnot(None)).all():
        history[pid][season] = history[pid].get(season, 0) + (g or 0)
    this_year = dict(db.session.query(PlayerStat.player_id, db.func.count(PlayerStat.id)).filter(
        PlayerStat.year == year).group_by(PlayerStat.player_id).all())
    # Our stats feed is matched by name, so for a name two players share it
    # can hold the other one's games (the two Max Kings): draftguru only.
    from collections import Counter
    from models.player_sync import norm
    twins = {k for k, n in Counter(norm(n) for (n,) in db.session.query(AflPlayer.name)).items() if n > 1}

    changed = 0
    for p in AflPlayer.query.filter(AflPlayer.id.in_(list(history) or [0])).all():
        h = history[p.id]
        now = h.get(year, 0) if norm(p.name) in twins else max(h.get(year, 0), this_year.get(p.id, 0))
        total = sum(g for s, g in h.items() if s < year) + now
        # A record that reaches this season is complete: trust it even when
        # it is lower (an old figure could carry a namesake's games: Will
        # Hayes read 23, his own is 12). Otherwise never go backwards on a
        # partial scrape.
        if total != (p.career_games or 0) and (year in h or total > (p.career_games or 0)):
            p.career_games = total
            changed += 1

    # No draftguru page matched: count the games in our own feed, which holds
    # every game from 2013, skipping shared names. 2026-12-01: these players
    # were never updated at all, so Mitchell Edwards read 0 games after 20.
    all_games = dict(db.session.query(PlayerStat.player_id, db.func.count(PlayerStat.id))
                     .group_by(PlayerStat.player_id).all())
    no_history = (AflPlayer.query.filter(AflPlayer.listed(), AflPlayer.id.notin_(list(history) or [0]))
                  .all())
    for p in no_history:
        if norm(p.name) in twins:
            continue
        total = all_games.get(p.id, 0)
        if total > (p.career_games or 0):
            p.career_games = total
            changed += 1
    db.session.commit()
    logger.info("career games: %d players updated", changed)
    return changed
