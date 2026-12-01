"""Fetch the latest news for the scout's dossier (models/scout_news.py).

    python scripts/scout_news.py                 # young players with no or few games, stale or missing
    python scripts/scout_news.py --player "Dougie Cochrane"
    python scripts/scout_news.py --limit 20 --days 14

About ten seconds and one web search per player.
"""
import argparse
import os
import sys
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


def run(limit=None, days=7, player=None, max_games=5, max_age=23, log=print):
    from models.database import db, AflPlayer, ScoutNews
    from models.scout_news import fetch, save
    q = AflPlayer.query.filter(AflPlayer.listed())
    if player:
        q = q.filter(AflPlayer.name == player)
    else:
        q = q.filter(db.or_(AflPlayer.career_games.is_(None), AflPlayer.career_games <= max_games),
                     AflPlayer.age <= max_age)
    fresh = datetime.now(timezone.utc) - timedelta(days=days)
    have = {r.player_id: r.generated_at for r in ScoutNews.query.all()}
    todo = []
    for p in q.order_by(AflPlayer.potential.desc().nullslast()).all():
        at = have.get(p.id)
        if at is not None and at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        if player or at is None or at < fresh:
            todo.append(p)
    if limit:
        todo = todo[:limit]
    done = 0
    for i, p in enumerate(todo, 1):
        t = time.time()
        try:
            data = fetch(p)
        except Exception as e:  # noqa: BLE001
            log(f"{i}/{len(todo)} {p.name}: failed ({e})")
            continue
        if data:
            save(p.id, data)
            done += 1
            log(f"{i}/{len(todo)} {p.name}: {len(data.get('quotes', []))} quotes, {len(data.get('sources', []))} sources ({time.time() - t:.0f}s)")
        else:
            log(f"{i}/{len(todo)} {p.name}: nothing back")
    return done


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int)
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--player")
    a = ap.parse_args()
    from app import create_app
    app = create_app()
    with app.app_context():
        print("saved", run(limit=a.limit, days=a.days, player=a.player))
