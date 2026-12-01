"""Seed player_season_position for one season from a database snapshot taken
while that season's positions were live.

    python scripts/seed_season_positions.py --db data/backups/keeper_league.pre_fantasy_positions_20261128.db --season 2026
"""
import argparse
import os
import sqlite3
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--season", type=int, required=True)
    a = ap.parse_args()
    src = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    rows = src.execute("select id, position from afl_player where position is not null and position != ''").fetchall()
    from app import create_app
    from models.database import db, AflPlayer
    from models.season_positions import record

    class P:
        def __init__(self, pid, pos):
            self.id, self.position = pid, pos

    app = create_app()
    with app.app_context():
        known = {pid for (pid,) in db.session.query(AflPlayer.id).all()}
        players = [P(pid, pos) for pid, pos in rows if pid in known]
        n = record(a.season, players)
        db.session.commit()
        print(f"season {a.season}: {n} rows written from {len(players)} players")


if __name__ == "__main__":
    main()
