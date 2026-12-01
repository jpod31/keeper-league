"""Write the Monday column for completed rounds (models/columnist.py).

    python scripts/write_columns.py --league-id 3 --year 2026            # every completed round without one
    python scripts/write_columns.py --league-id 3 --year 2026 --round 18 --force
No notifications: a backfill should not ping every coach two dozen times.
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--league-id", type=int, required=True)
    ap.add_argument("--year", type=int, required=True)
    ap.add_argument("--round", type=int)
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    from app import create_app
    app = create_app()
    with app.app_context():
        from models.database import Fixture, LeagueColumn
        from models.columnist import publish
        rounds = sorted({f.afl_round for f in Fixture.query.filter_by(
            league_id=a.league_id, year=a.year, status="completed").all()})
        if a.round is not None:
            rounds = [a.round]
        for r in rounds:
            if not a.force and LeagueColumn.query.filter_by(league_id=a.league_id, year=a.year, afl_round=r).first():
                continue
            t = time.time()
            col = publish(a.league_id, a.year, r, notify=False)
            print(f"R{r}: {col['headline'] if col else 'FAILED'} ({time.time() - t:.0f}s)", flush=True)
