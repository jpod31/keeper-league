"""Positions by season (table player_season_position).

afl_player.position is overwritten every pre-season (the official AFL Fantasy
list, models/fantasy_positions.py), so the positions a coach could actually
use in a past season would be lost. Each season's are kept here: recorded when
the positions sync writes, merged when a player gains a position mid-season,
and read back by anything judged after the fact (Coach IQ).
"""

from models.database import db, AflPlayer, PlayerSeasonPosition

ORDER = ("DEF", "MID", "RUC", "FWD")


def _merge(*positions):
    have = set()
    for pos in positions:
        for code in (pos or "").upper().replace(" ", "").split("/"):
            if code in ORDER:
                have.add(code)
    return "/".join(c for c in ORDER if c in have)


def record(season, players=None):
    """Save each listed player's current position for `season`, merging with
    what is already held. Returns rows written. Does not commit."""
    players = players if players is not None else AflPlayer.query.filter(AflPlayer.listed()).all()
    have = {r.player_id: r for r in PlayerSeasonPosition.query.filter_by(season=season).all()}
    n = 0
    for p in players:
        pos = _merge(p.position)
        if not pos:
            continue
        row = have.get(p.id)
        if row is None:
            db.session.add(PlayerSeasonPosition(player_id=p.id, season=season, position=pos))
            n += 1
        else:
            merged = _merge(row.position, pos)
            if merged != row.position:
                row.position = merged
                n += 1
    return n


def for_season(season):
    """{player_id: set of codes} for `season`; players with no record fall back
    to their current position."""
    out = {r.player_id: set(r.position.split("/"))
           for r in PlayerSeasonPosition.query.filter_by(season=season).all()}
    for pid, pos in db.session.query(AflPlayer.id, AflPlayer.position).all():
        if pid not in out:
            out[pid] = set(_merge(pos).split("/")) - {""}
    return out
