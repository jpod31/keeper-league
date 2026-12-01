"""APScheduler integration for background live-scoring jobs.

Jobs:
  1. _poll_live_scores  — cron: Thu-Sun at 11pm AEST, plus Sat at 5pm AEST
  2. _sync_round_schedule — daily at 6am UTC, populates AflGame with bounce times
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import datetime, timezone

from apscheduler.schedulers.background import BackgroundScheduler

logger = logging.getLogger(__name__)

scheduler = BackgroundScheduler()

# These are set by init_scheduler()
_app = None
_socketio = None
_broadcast_seq = 0  # monotonic sequence number for score_update events

# Job health tracking: {job_name: {"successes": int, "failures": int, "last_run": datetime, "last_error": str}}
_job_health = defaultdict(lambda: {"successes": 0, "failures": 0, "last_run": None, "last_error": None})


def get_scheduler_health():
    """Return scheduler health stats for monitoring."""
    return dict(_job_health)


def _track_success(job_name):
    _job_health[job_name]["successes"] += 1
    _job_health[job_name]["last_run"] = datetime.now(timezone.utc)


def _track_failure(job_name, error):
    _job_health[job_name]["failures"] += 1
    _job_health[job_name]["last_run"] = datetime.now(timezone.utc)
    _job_health[job_name]["last_error"] = str(error)
    if _job_health[job_name]["failures"] >= 3:
        logger.error("Job '%s' has failed %d consecutive times. Last error: %s",
                     job_name, _job_health[job_name]["failures"], error)


def init_scheduler(app, socketio):
    """Register jobs and start the scheduler. Called from app.py."""
    global _app, _socketio
    _app = app
    _socketio = socketio

    # Live score polling: every 60 seconds
    # _poll_live_scores() bails early if no live/complete games exist
    scheduler.add_job(
        _poll_live_scores,
        "interval",
        seconds=60,
        id="live_score_poll",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=30,
    )
    # Daily schedule sync at 06:00 UTC
    scheduler.add_job(
        _sync_round_schedule,
        "cron",
        hour=6,
        minute=0,
        id="daily_schedule_sync",
        replace_existing=True,
    )
    # Tuesday auto-finalize: 00:30 UTC (10:30am AEST) — safety net
    # Catches any rounds that completed over the weekend but weren't finalized
    # (e.g., server restart lost the 45-min timer, or Monday game was missed)
    scheduler.add_job(
        _tuesday_auto_finalize,
        "cron",
        day_of_week="tue",
        hour=0,
        minute=30,
        id="tuesday_auto_finalize",
        replace_existing=True,
        max_instances=1,
    )
    # Weekly position sync: Tuesday 04:00 UTC (after weekend rounds)
    scheduler.add_job(
        _sync_positions,
        "cron",
        day_of_week="tue",
        hour=4,
        minute=0,
        id="weekly_position_sync",
        replace_existing=True,
        max_instances=1,
    )
    # Weekly email digest: Monday 08:00 UTC (6pm AEST)
    scheduler.add_job(
        _send_weekly_digest,
        "cron",
        day_of_week="mon",
        hour=8,
        minute=0,
        id="weekly_email_digest",
        replace_existing=True,
        max_instances=1,
    )
    # Daily season auto-transition check: 05:00 UTC
    scheduler.add_job(
        _check_season_transitions,
        "cron",
        hour=5,
        minute=0,
        id="daily_season_transition",
        replace_existing=True,
        max_instances=1,
    )
    # Daily auto-close expired delist periods: 05:30 UTC (after transitions)
    scheduler.add_job(
        _auto_close_delist_periods,
        "cron",
        hour=5,
        minute=30,
        id="daily_delist_autoclose",
        replace_existing=True,
        max_instances=1,
    )
    # Daily injury list sync: 08:00 UTC (6pm AEST)
    scheduler.add_job(
        _sync_injuries,
        "cron",
        hour=8,
        minute=0,
        id="daily_injury_sync",
        replace_existing=True,
        max_instances=1,
    )
    # Also run injury sync on startup (30s delay to let app fully boot)
    from datetime import datetime, timedelta
    scheduler.add_job(
        _sync_injuries,
        "date",
        run_date=datetime.now() + timedelta(seconds=30),
        id="startup_injury_sync",
        replace_existing=True,
    )
    # Weekly KVI recompute: Tuesday 05:00 UTC (before injury sync)
    scheduler.add_job(
        _recompute_kvi,
        "cron",
        day_of_week="tue",
        hour=5,
        minute=0,
        id="weekly_kvi_recompute",
        replace_existing=True,
        max_instances=1,
    )
    # Team lineups sync: multiple times daily to catch announcements + late changes
    # Thu ~6pm AEST (07:00 UTC): initial extended bench
    # Thu ~10pm AEST (11:00 UTC): after late changes
    # Fri 8am AEST (21:00 UTC prev day): overnight updates
    # Fri 1pm AEST (02:00 UTC): final teams / late ins
    # Fri 5pm AEST (06:00 UTC): pre-game lockout window
    # Sat 10am AEST (23:00 UTC prev day): weekend game coverage
    scheduler.add_job(
        _sync_team_lineups,
        "cron",
        hour="2,6,7,11,21,23",
        minute=0,
        id="lineup_sync_daily",
        replace_existing=True,
        max_instances=1,
    )
    # Ratings XLSX sync: every 6 hours (picks up user edits to the spreadsheet)
    scheduler.add_job(
        _sync_ratings,
        "cron",
        hour="0,6,12,18",
        minute=15,
        id="ratings_sync_6h",
        replace_existing=True,
        max_instances=1,
    )
    # State league stats sync: Sunday 13:00 UTC (11pm AEST, after games)
    # and Monday 06:00 UTC (4pm AEST, catch any stragglers)
    scheduler.add_job(
        _sync_state_league_stats,
        "cron",
        day_of_week="sun,mon",
        hour="6,13",
        minute=0,
        id="state_league_sync",
        replace_existing=True,
        max_instances=1,
    )
    # Detailed AFL stats import via fitzRoy: Sunday 13:00 UTC (11pm AEST)
    # and Monday 06:00 UTC (4pm AEST)
    scheduler.add_job(
        _sync_fitzroy_stats,
        "cron",
        day_of_week="sun,mon",
        hour="6,13",
        minute=30,
        id="fitzroy_sync",
        replace_existing=True,
        max_instances=1,
    )
    # Weekly database vacuum: Sunday 03:00 UTC
    scheduler.add_job(
        _vacuum_database,
        "cron",
        day_of_week="sun",
        hour=3,
        minute=0,
        id="weekly_db_vacuum",
        replace_existing=True,
        max_instances=1,
    )
    # Precompute analytics for all teams: Monday 01:00 UTC (11am AEST)
    # Warms the cache so analytics page loads instantly
    scheduler.add_job(
        _precompute_all_analytics,
        "cron",
        day_of_week="mon",
        hour=1,
        minute=0,
        id="weekly_analytics_precompute",
        replace_existing=True,
        max_instances=1,
    )
    # AFL career games: daily from our own stats (cheap), and the draftguru
    # games history re-scraped once a year after the AFL season (1 Nov).
    # Scout's dossier news: weekly, the 40 stalest young players.
    scheduler.add_job(
        _refresh_scout_news,
        "cron",
        day_of_week="mon",
        hour=3,
        minute=30,
        id="scout_news_weekly",
        replace_existing=True,
        max_instances=1,
    )
    scheduler.add_job(
        _refresh_career_games,
        "cron",
        hour=5,
        minute=15,
        id="career_games_daily",
        replace_existing=True,
        max_instances=1,
    )
    scheduler.add_job(
        _sync_list_history_yearly,
        "cron",
        month=11,
        day=1,
        hour=4,
        minute=0,
        id="draftguru_history_yearly",
        replace_existing=True,
        max_instances=1,
    )
    scheduler.start()
    logger.info("Scheduler started with %d jobs", len(scheduler.get_jobs()))


def schedule_round_finalization(year: int, afl_round: int):
    """Schedule a one-time job to finalize a round 45 minutes from now.

    If the job already exists (timer already running), skip to avoid resetting it.
    """
    from datetime import datetime, timedelta, timezone

    job_id = f"auto_finalize_{year}_R{afl_round}"

    # Don't reset the timer if already scheduled
    if scheduler.get_job(job_id):
        logger.info("Auto-finalize already scheduled for %d R%d, skipping", year, afl_round)
        return

    run_at = datetime.now(timezone.utc) + timedelta(minutes=45)
    scheduler.add_job(
        _auto_finalize_round,
        "date",
        run_date=run_at,
        args=[year, afl_round],
        id=job_id,
        replace_existing=False,
        max_instances=1,
    )
    logger.info("Auto-finalize scheduled for %d R%d at %s", year, afl_round, run_at.isoformat())


def _auto_finalize_round(year: int, afl_round: int):
    """Delayed finalization: final score refresh then finalize all leagues."""
    if not _app:
        return

    with _app.app_context():
        try:
            from models.database import db, AflGame, Fixture, League
            from models.live_sync import sync_live_scores, reconcile_missing_scores
            from models.scoring_engine import finalize_round

            # Verify all AFL games are still complete
            all_games = AflGame.query.filter_by(year=year, afl_round=afl_round).all()
            if not all_games or not all(g.status == "complete" for g in all_games):
                logger.warning(
                    "Auto-finalize aborted for %d R%d: not all games complete", year, afl_round
                )
                return

            # Final score refresh
            logger.info("Auto-finalize: running final score sync for %d R%d", year, afl_round)
            sync_live_scores(year, afl_round)

            # Reconcile any missing PlayerStats from ScScore data
            backfilled, flagged = reconcile_missing_scores(year, afl_round)
            if backfilled or flagged:
                logger.info("Auto-finalize reconciliation: %d backfilled, %d flagged", backfilled, flagged)

            # Find all leagues with fixtures for this round (or round 0 when AFL R1)
            rounds_to_check = [afl_round]
            if afl_round == 1:
                rounds_to_check.append(0)
            league_ids = (
                db.session.query(Fixture.league_id)
                .filter(Fixture.year == year, Fixture.afl_round.in_(rounds_to_check))
                .distinct()
                .all()
            )

            for (league_id,) in league_ids:
                try:
                    # When AFL R1 completes, finalize round 0 (pre-season)
                    # instead of round 1 if round 0 is still active
                    fantasy_round = afl_round
                    if afl_round == 1:
                        r0_active = Fixture.query.filter_by(
                            league_id=league_id, year=year, afl_round=0, is_final=False
                        ).filter(Fixture.status != "completed").first()
                        if r0_active:
                            fantasy_round = 0

                    result = finalize_round(league_id, fantasy_round, year)
                    # Invalidate analytics cache so it recomputes with new data
                    try:
                        from models.team_ai_summary import invalidate_analytics_cache
                        invalidate_analytics_cache()
                    except Exception:
                        pass
                    logger.info("Auto-finalize: finalized league %d for %d R%d (fantasy R%d), scores=%s",
                                league_id, year, afl_round, fantasy_round, result)
                except Exception:
                    logger.exception("Auto-finalize failed for league %d, %d R%d", league_id, year, afl_round)

            # Broadcast completion via SocketIO
            if _socketio:
                from models.live_sync import get_game_statuses, get_locked_player_ids
                game_statuses = get_game_statuses(afl_round, year)
                locked_ids = list(get_locked_player_ids(afl_round, year))
                for (league_id,) in league_ids:
                    _broadcast_score_update(
                        league_id, afl_round,
                        {}, game_statuses, locked_ids
                    )

            _track_success("auto_finalize")
            logger.info("Auto-finalize complete for %d R%d", year, afl_round)

        except Exception as e:
            _track_failure("auto_finalize", e)
            logger.exception("Error in auto-finalize for %d R%d", year, afl_round)


def _tuesday_auto_finalize():
    """Tuesday safety-net: finalize any rounds that completed but weren't finalized.

    Runs at 00:30 UTC (10:30am AEST) on Tuesdays. Finds rounds where all AFL
    games are complete (by schedule or status) but league fixtures are still
    not marked "completed", then finalizes them.
    """
    if not _app:
        return

    with _app.app_context():
        try:
            from datetime import datetime, timedelta, timezone
            from models.database import db, AflGame, Fixture, League
            from models.scoring_engine import finalize_round
            from models.live_sync import sync_live_scores
            import config

            year = config.CURRENT_YEAR
            now_utc = datetime.now(timezone.utc)
            game_end_buffer = timedelta(hours=4)

            # Find rounds where all AFL games are done (status=complete OR
            # scheduled_start + 4hrs has passed) but fantasy fixtures aren't finalized
            rounds_with_games = (
                db.session.query(AflGame.afl_round)
                .filter_by(year=year)
                .distinct()
                .all()
            )

            for (afl_round,) in rounds_with_games:
                games = AflGame.query.filter_by(year=year, afl_round=afl_round).all()
                if not games:
                    continue

                # Check all AFL games in this round are finished
                all_finished = all(
                    g.status == "complete" or
                    (g.scheduled_start and g.scheduled_start + game_end_buffer < now_utc)
                    for g in games
                )
                if not all_finished:
                    continue

                # Check if any league has un-finalized fixtures for this round
                pending_fixtures = Fixture.query.filter(
                    Fixture.year == year,
                    Fixture.afl_round == afl_round,
                    Fixture.status != "completed",
                    Fixture.is_final == False,
                ).all()

                if not pending_fixtures:
                    continue  # Already finalized everywhere

                # Get distinct league IDs with pending fixtures
                pending_league_ids = set(f.league_id for f in pending_fixtures)

                logger.info(
                    "Tuesday auto-finalize: R%d has %d pending fixtures across %d leagues",
                    afl_round, len(pending_fixtures), len(pending_league_ids),
                )

                # Run a final score sync before finalizing
                try:
                    sync_live_scores(year, afl_round)
                except Exception:
                    logger.warning("Tuesday auto-finalize: score sync failed for R%d", afl_round, exc_info=True)

                # Reconcile missing scores from ScScore data
                try:
                    from models.live_sync import reconcile_missing_scores
                    reconcile_missing_scores(year, afl_round)
                except Exception:
                    logger.warning("Tuesday reconciliation failed for R%d", afl_round, exc_info=True)

                # Finalize each league
                for league_id in pending_league_ids:
                    try:
                        # Handle pre-season round 0 mapped to AFL R1
                        fantasy_round = afl_round
                        if afl_round == 1:
                            r0_active = Fixture.query.filter_by(
                                league_id=league_id, year=year, afl_round=0, is_final=False
                            ).filter(Fixture.status != "completed").first()
                            if r0_active:
                                fantasy_round = 0

                        finalize_round(league_id, fantasy_round, year)
                        logger.info(
                            "Tuesday auto-finalize: finalized league %d for %d R%d (fantasy R%d)",
                            league_id, year, afl_round, fantasy_round,
                        )
                    except Exception:
                        logger.exception(
                            "Tuesday auto-finalize failed for league %d, %d R%d",
                            league_id, year, afl_round,
                        )

        except Exception:
            logger.exception("Error in Tuesday auto-finalize")


def run_manual_score_sync():
    """Trigger a score sync on demand (called from the gameday manual sync route)."""
    _poll_live_scores()


def _poll_live_scores():
    """Poll for live AFL scores and push updates via SocketIO.

    Only runs between 12pm-midnight AEST (game hours).
    Retries up to 2 times on transient network failures before giving up.
    """
    if not _app or not _socketio:
        return

    from datetime import datetime, timedelta, timezone as tz
    now = datetime.now()  # server is AEST
    if now.hour < 12:
        return  # no games before midday
    # Skip Tue/Wed (never AFL games); allow Mon for public holiday rounds
    if now.weekday() in (1, 2):
        return  # no games Tue-Wed

    import time as _time

    max_retries = 2
    for attempt in range(max_retries + 1):
        with _app.app_context():
            try:
                from models.database import AflGame
                from models.live_sync import sync_live_scores, get_game_statuses, get_locked_player_ids
                from scrapers.squiggle import get_current_round
                import config

                year = config.CURRENT_YEAR

                # Determine active round
                active_round = _get_active_round(year)
                if active_round is None:
                    return

                # Snapshot lineups when first game of the round goes live
                from models.lineup_manager import snapshot_lineups_for_round
                live_or_done = AflGame.query.filter(
                    AflGame.year == year,
                    AflGame.afl_round == active_round,
                    AflGame.status.in_(["live", "complete"]),
                ).first()
                if live_or_done:
                    snapshot_lineups_for_round(active_round, year)

                # Sync scores (this updates game statuses from Squiggle first,
                # then scrapes scores if any games are active)
                changed_data = sync_live_scores(year, active_round)
                # Win probability: a snapshot per live matchup (models/win_prob.py).
                try:
                    from models.database import League
                    from models.win_prob import snapshot_round
                    for lg in League.query.all():
                        snapshot_round(lg.id, year, active_round)
                except Exception:
                    logger.warning("win probability snapshot failed", exc_info=True)

                # Broadcast via SocketIO
                if changed_data:
                    game_statuses = get_game_statuses(active_round, year)
                    locked_ids = list(get_locked_player_ids(active_round, year))

                    for league_id, fixtures_data in changed_data.items():
                        _broadcast_score_update(
                            league_id, active_round,
                            fixtures_data, game_statuses, locked_ids
                        )
                _track_success("poll_live_scores")
                return  # Success — exit retry loop

            except Exception as e:
                if attempt < max_retries:
                    logger.warning("Live score poll attempt %d failed, retrying in 10s...",
                                   attempt + 1, exc_info=True)
                    _time.sleep(10)
                else:
                    _track_failure("poll_live_scores", e)
                    logger.exception("Live score poll failed after %d attempts", max_retries + 1)


def _sync_round_schedule():
    """Daily job: sync AFL game schedule from Squiggle for current + next round."""
    if not _app:
        return

    with _app.app_context():
        try:
            from models.live_sync import sync_game_schedule
            from scrapers.squiggle import get_current_round
            import config

            year = config.CURRENT_YEAR
            current_round = get_current_round(year)
            if current_round is None:
                logger.info("Could not determine current AFL round from Squiggle")
                return

            # Sync current round and next round
            for rnd in [current_round, current_round + 1]:
                count = sync_game_schedule(year, rnd)
                logger.info("Daily schedule sync: %d R%d -> %d games", year, rnd, count)

        except Exception:
            logger.exception("Error in daily schedule sync")


def _sync_positions():
    """Weekly job: positions from the official AFL Fantasy list (players the
    article adds later, rookie and SSP signings, pick theirs up). Footywire
    is no longer the source, so it cannot overwrite the official list."""
    if not _app:
        return

    with _app.app_context():
        try:
            import config
            from models.fantasy_positions import sync
            p = sync(config.FANTASY_POSITIONS_URL)
            logger.info("Weekly position sync: %d changed, %d expected confirmed",
                        len(p.changes), len(p.confirmed))
        except Exception:
            logger.exception("Error in weekly position sync")


def _get_active_round(year: int) -> int | None:
    """Determine the currently active round from the DB or Squiggle.

    Prioritises: live games > recently completed (not yet finalized) > Squiggle.
    This ensures we keep polling for score adjustments after games end
    (SC scores can change for ~45 mins post-game).
    """
    from models.database import AflGame, Fixture

    # First check DB for any round with live games
    live_game = AflGame.query.filter_by(year=year, status="live").first()
    if live_game:
        return live_game.afl_round

    # Check for rounds with complete games but un-finalized fantasy fixtures
    # (keeps polling until the 45-min finalization runs)
    complete_game = AflGame.query.filter_by(year=year, status="complete").first()
    if complete_game:
        afl_round = complete_game.afl_round
        has_pending = Fixture.query.filter_by(
            year=year, afl_round=afl_round
        ).filter(Fixture.status != "completed").first()
        if has_pending:
            return afl_round

    # Check Squiggle
    from scrapers.squiggle import get_current_round
    return get_current_round(year)


def _broadcast_score_update(league_id, afl_round, fixtures_data, game_statuses, locked_ids):
    """Push score update to all clients in the live room for this league/round."""
    if not _socketio:
        return

    import config
    from models.live_sync import get_player_score_breakdown
    from models.database import Fixture

    # Build full payload with player breakdowns
    fixture_list = []
    for fixture_id, fdata in fixtures_data.items():
        home_players = get_player_score_breakdown(
            fdata["home_team_id"], afl_round, fdata.get("year", config.CURRENT_YEAR), league_id
        )
        away_players = get_player_score_breakdown(
            fdata["away_team_id"], afl_round, fdata.get("year", config.CURRENT_YEAR), league_id
        )

        fixture_list.append({
            "fixture_id": fixture_id,
            "home_score": fdata["home_score"],
            "away_score": fdata["away_score"],
            "home_captain_bonus": fdata.get("home_captain_bonus", 0),
            "away_captain_bonus": fdata.get("away_captain_bonus", 0),
            "home_players": home_players,
            "away_players": away_players,
        })

    global _broadcast_seq
    _broadcast_seq += 1

    payload = {
        "seq": _broadcast_seq,
        "fixtures": fixture_list,
        "game_statuses": game_statuses,
        "locked_player_ids": locked_ids,
    }

    room = f"live_{league_id}_{afl_round}"
    _socketio.emit("score_update", payload, room=room, namespace="/matchups")
    logger.debug("Broadcast score_update seq=%d to room %s (%d fixtures)", _broadcast_seq, room, len(fixture_list))


def _send_weekly_digest():
    """Weekly job: email a digest of the past week's activity to opted-in users."""
    if not _app:
        return

    with _app.app_context():
        try:
            from datetime import timedelta
            from models.database import User, Notification
            from flask_mail import Message as MailMessage
            from flask import render_template
            import config

            mail = _app.extensions.get("mail")
            if not mail or not config.MAIL_USERNAME:
                logger.debug("Email digest: mail not configured, skipping")
                return

            one_week_ago = datetime.now(timezone.utc) - timedelta(days=7)

            # Find users who opted in to email digests
            users = User.query.filter_by(email_digest_enabled=True).all()
            sent = 0
            for user in users:
                if not user.email:
                    continue
                # Get their notifications from the past week
                notifs = Notification.query.filter(
                    Notification.user_id == user.id,
                    Notification.created_at >= one_week_ago,
                ).order_by(Notification.created_at.desc()).limit(50).all()

                if not notifs:
                    continue

                try:
                    msg = MailMessage(
                        subject="Keeper League, Weekly Digest",
                        recipients=[user.email],
                        html=render_template("email/digest.html",
                                             user=user, notifications=notifs),
                    )
                    mail.send(msg)
                    sent += 1
                except Exception:
                    logger.debug("Digest email failed for user %s", user.id, exc_info=True)

            logger.info("Weekly digest: sent to %d users", sent)

        except Exception:
            logger.exception("Error in weekly email digest")


def _sync_injuries():
    """Daily job: sync AFL injury list to database."""
    if not _app:
        return

    with _app.app_context():
        try:
            from scrapers.afl_injuries import sync_injuries_to_db
            count = sync_injuries_to_db()
            logger.info("Injury sync: %d injuries updated", count)
        except Exception:
            logger.exception("Error in injury sync")


def _check_season_transitions():
    """Daily job: check all leagues with auto-transition enabled."""
    if not _app:
        return

    with _app.app_context():
        try:
            from models.season_transitions import check_and_transition
            from models.database import SeasonConfig

            configs = SeasonConfig.query.filter_by(auto_transition_enabled=True).all()
            for cfg in configs:
                try:
                    check_and_transition(cfg.league_id)
                except Exception:
                    logger.exception("Auto-transition failed for league %d", cfg.league_id)

            if configs:
                logger.info("Season transition check: %d leagues checked", len(configs))
        except Exception:
            logger.exception("Error in season transition check")


def _auto_close_delist_periods():
    """Daily job: auto-close expired delist periods (deadline is absolute)."""
    if not _app:
        return

    with _app.app_context():
        try:
            from datetime import datetime, timezone
            from models.database import DelistPeriod
            from models.season_manager import close_delist_period

            now = datetime.now(timezone.utc)
            expired = DelistPeriod.query.filter(
                DelistPeriod.status == "open",
                DelistPeriod.closes_at <= now,
            ).all()

            for period in expired:
                _, error = close_delist_period(period.id)
                if error:
                    # Force-close anyway — the deadline is absolute
                    logger.warning(
                        "Force-closing delist period %d (league %d): %s",
                        period.id, period.league_id, error,
                    )
                    period.status = "closed"
                else:
                    logger.info("Auto-closed delist period %d (league %d)", period.id, period.league_id)

            if expired:
                from models.database import db
                db.session.commit()
                logger.info("Delist auto-close: %d periods processed", len(expired))

        except Exception:
            logger.exception("Error in delist auto-close")


def _recompute_kvi():
    """Weekly job: recompute Keeper Value Index for all players."""
    if not _app:
        return

    with _app.app_context():
        try:
            from models.keeper_value import recompute_all_kvi
            from models.database import League
            # Use the most common season year across active leagues
            leagues = League.query.all()
            if leagues:
                year = max(l.season_year for l in leagues)
            else:
                from datetime import datetime
                year = datetime.now().year
            count = recompute_all_kvi(year)
            logger.info("KVI recompute: %d players updated", count)
        except Exception:
            logger.exception("Error in KVI recompute")


def _sync_team_lineups():
    """Wed/Thu job: sync AFL team lineups for the upcoming round."""
    if not _app:
        return

    with _app.app_context():
        try:
            from scrapers.team_lineups import sync_lineups_to_db
            from scrapers.squiggle import get_current_round
            import config

            year = config.CURRENT_YEAR
            current_round = get_current_round(year)
            if current_round is None:
                logger.info("Lineup sync: could not determine current round")
                return

            count = sync_lineups_to_db(year, current_round)
            logger.info("Lineup sync: %d selections for %d R%d", count, year, current_round)
        except Exception:
            logger.exception("Error in team lineup sync")


def _sync_ratings():
    """Periodic job: re-sync ratings from XLSX if the file has been updated."""
    if not _app:
        return

    with _app.app_context():
        try:
            from app import _sync_ratings_to_db
            _sync_ratings_to_db(_app)
        except Exception:
            logger.exception("Error in ratings sync")


def _vacuum_database():
    """Weekly job: vacuum SQLite to reclaim space from deleted rows."""
    if not _app:
        return
    with _app.app_context():
        try:
            from models.database import db
            db.session.execute(db.text("VACUUM"))
            _track_success("vacuum_database")
            logger.info("Database vacuum completed")
        except Exception as e:
            _track_failure("vacuum_database", e)
            logger.exception("Database vacuum failed")


def _sync_state_league_stats():
    """Weekly job: sync VFL/SANFL/WAFL/NAB state league stats.

    Pulls latest from wheeloratings (VFL/SANFL/WAFL) and DFS Australia
    (SANFL 2026 + NAB/Coates for all years).
    """
    if not _app:
        return

    with _app.app_context():
        try:
            import config
            year = config.CURRENT_YEAR

            # Wheeloratings: VFL/SANFL/WAFL current season
            from scrapers.state_league_scraper import sync_state_league_stats
            count = sync_state_league_stats(season=year)
            logger.info("Wheeloratings sync: %d rows for %d", count, year)

            # DFS Australia: SANFL + NAB current season (with game logs for richer stats)
            from scrapers.dfsaustralia_scraper import sync_dfsaustralia
            count2 = sync_dfsaustralia(league="SANFL", season=year, fetch_logs=True)
            logger.info("DFS Australia SANFL sync: %d rows", count2)
            count3 = sync_dfsaustralia(league="NAB", season=year, fetch_logs=True)
            logger.info("DFS Australia NAB sync: %d rows", count3)
            count4 = sync_dfsaustralia(league="SANFLU18", season=year, fetch_logs=True)
            logger.info("DFS Australia SANFL U18 sync: %d rows", count4)

            # Precompute scouting model predictions for all SL players
            from models.scouting_model import predict_afl_output
            from models.database import StateLeagueStat
            sl_rows = StateLeagueStat.query.filter_by(season=year).filter(
                StateLeagueStat.matches >= 2
            ).all()
            logger.info("Precomputing scouting predictions for %d SL players", len(sl_rows))
            for sl in sl_rows:
                try:
                    pred = predict_afl_output(sl_row=sl)
                    if pred:
                        sl.predicted_afl_sc = pred["predicted_afl"].get("afl_sc_avg")
                        sl.breakout_probability = pred["breakout_probability"]
                        sl.draft_probability = pred.get("draft_probability")
                        sl.scouting_tag = pred.get("tag")
                except Exception:
                    pass
            db.session.commit()
            logger.info("Scouting predictions precomputed")

            _track_success("state_league_sync")
        except Exception as e:
            _track_failure("state_league_sync", e)
            logger.exception("State league sync failed")


def _sync_fitzroy_stats():
    """Weekly job: fetch detailed AFL stats via fitzRoy R script and import.

    Runs the R script to get per-round detailed stats (disposals, marks, etc.)
    then imports the CSV into the PlayerStat table.
    """
    if not _app:
        return

    with _app.app_context():
        try:
            import subprocess
            import config
            import os

            year = config.CURRENT_YEAR
            base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            r_script = os.path.join(base_dir, "scripts", "fetch_stats.R")
            data_dir = os.path.join(base_dir, "data")

            # Run fitzRoy R script to fetch latest stats
            if os.path.exists(r_script):
                result = subprocess.run(
                    ["Rscript", r_script, str(year)],
                    capture_output=True, text=True, timeout=120, cwd=base_dir,
                )
                if result.returncode == 0:
                    logger.info("fitzRoy fetch completed for %d", year)
                else:
                    logger.warning("fitzRoy fetch failed: %s", result.stderr[:500])

            # Import the CSV into PlayerStat table
            import_script = os.path.join(base_dir, "scripts", "import_player_stats.py")
            csv_path = os.path.join(data_dir, f"player_stats_{year}.csv")
            if os.path.exists(csv_path) and os.path.exists(import_script):
                result2 = subprocess.run(
                    ["python3", import_script, str(year)],
                    capture_output=True, text=True, timeout=120, cwd=base_dir,
                )
                if result2.returncode == 0:
                    logger.info("Player stats import completed for %d", year)
                else:
                    logger.warning("Player stats import failed: %s", result2.stderr[:500])

                # Recompute SC averages
                from models.live_sync import recompute_sc_averages
                recompute_sc_averages(year)
                logger.info("Recomputed SC averages for %d", year)

            _track_success("fitzroy_sync")
        except Exception as e:
            _track_failure("fitzroy_sync", e)
            logger.exception("fitzRoy stats sync failed")


def _precompute_all_analytics():
    """Background job: precompute analytics for ALL teams so the cache is warm.

    Runs Monday morning after stats are updated. When a user opens their
    analytics page, everything loads from cache in <1 second.
    """
    if not _app:
        return

    with _app.app_context():
        try:
            import config
            from models.database import FantasyTeam, League, AflPlayer, FantasyRoster
            from models.profile_tags import compute_profile_tags
            from models.team_analytics import compute_deep_analytics
            from models.team_ai_summary import (
                generate_team_summary, get_cached_analytics, cache_analytics,
                invalidate_analytics_cache,
            )
            from models.war_room import (
                compute_trade_table, compute_squad_depth,
                compute_league_landscape, compute_state_league_intel,
            )
            from models.dynasty_sim import simulate_dynasty
            from models.narrative import build_narrative
            from models.team_analytics import compute_comparative_insights
            from collections import defaultdict

            year = config.CURRENT_YEAR
            all_players = AflPlayer.query.all()
            profile_tags = compute_profile_tags(all_players)

            for league in League.query.all():
                lid = league.id
                teams = FantasyTeam.query.filter_by(league_id=lid).all()
                if not teams:
                    continue

                logger.info("Precomputing analytics for league %d (%d teams)", lid, len(teams))

                # Dynasty sim is per-league (shared across all teams)
                invalidate_analytics_cache(0, year)
                dynasty = simulate_dynasty(lid, year, profile_tags, years_ahead=5)
                cache_analytics(0, year, "dynasty_sim", dynasty)

                landscape = compute_league_landscape(lid, year, profile_tags)

                # League-wide position averages
                lp = defaultdict(list)
                for lt in teams:
                    for r in FantasyRoster.query.filter_by(team_id=lt.id, is_active=True, is_benched=False).all():
                        p = db.session.get(AflPlayer, r.player_id)
                        if p and p.sc_avg:
                            lp[(p.position or "MID").split("/")[0]].append(p.sc_avg)
                league_pos_avgs = {pos: sum(v) / len(v) for pos, v in lp.items() if v}

                for team in teams:
                    tid = team.id
                    try:
                        invalidate_analytics_cache(tid, year)

                        analytics = compute_deep_analytics(tid, lid, year, profile_tags)
                        cache_analytics(tid, year, "deep", analytics)

                        trade_table = compute_trade_table(tid, lid, year, profile_tags)
                        cache_analytics(tid, year, "trade_table", trade_table)

                        roster = FantasyRoster.query.filter_by(team_id=tid, is_active=True).all()
                        field_p = [db.session.get(AflPlayer, r.player_id) for r in roster if not r.is_benched]
                        bench_p = [db.session.get(AflPlayer, r.player_id) for r in roster if r.is_benched]
                        field_p = [p for p in field_p if p]
                        bench_p = [p for p in bench_p if p]
                        squad_depth = compute_squad_depth(field_p, bench_p, profile_tags, league_pos_avgs)
                        cache_analytics(tid, year, "squad_depth", squad_depth)
                        cache_analytics(tid, year, "landscape", landscape)

                        sl_intel = compute_state_league_intel(tid, lid, year, trade_table)
                        cache_analytics(tid, year, "sl_intel", sl_intel)

                        narr = build_narrative(tid, lid, year, dynasty, analytics, trade_table, profile_tags)
                        comp = compute_comparative_insights(tid, lid, year, analytics, dynasty, trade_table, narr)

                        ai = generate_team_summary(
                            tid, team.name, year, analytics, {},
                            narrative=narr, comparative_insights=comp)
                        if ai:
                            cache_analytics(tid, year, "ai_summary", ai)

                        logger.info("  Precomputed analytics for team %d (%s)", tid, team.name)
                    except Exception:
                        logger.exception("  Failed to precompute for team %d", tid)

            _track_success("analytics_precompute")
            logger.info("Analytics precomputation complete")
        except Exception as e:
            _track_failure("analytics_precompute", e)
            logger.exception("Analytics precomputation failed")


def _refresh_scout_news():
    """Weekly: latest news for the scout's dossier (scripts/scout_news.py)."""
    if not _app:
        return
    with _app.app_context():
        try:
            import importlib.util, os
            spec = importlib.util.spec_from_file_location(
                "scout_news_script", os.path.join(os.path.dirname(__file__), "..", "scripts", "scout_news.py"))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            mod.run(limit=40, days=14, log=logger.info)
        except Exception:
            logger.warning("scout news refresh failed", exc_info=True)


def _refresh_career_games():
    """Daily: AFL career games from the draftguru history plus this season's
    games in player_stat (models/career_games.py)."""
    if not _app:
        return
    with _app.app_context():
        try:
            from models.career_games import refresh
            refresh()
        except Exception:
            logger.warning("career games refresh failed", exc_info=True)


def _sync_list_history_yearly():
    """1 November: re-scrape every player's games by season from draftguru
    (finals included), then recompute career games."""
    if not _app:
        return
    with _app.app_context():
        try:
            from scrapers.draftguru_scraper import sync_draftguru_list_history, sync_draft_history
            from models.career_games import refresh
            sync_draftguru_list_history()
            refresh()
            sync_draft_history()
        except Exception:
            logger.warning("yearly draftguru history sync failed", exc_info=True)
