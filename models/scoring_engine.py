"""Scoring engine: round scoring (SC or custom), captain bonus, standings calculation."""

from models.database import (
    db, RoundScore, SeasonStanding, Fixture, FantasyTeam, FantasyRoster,
    PlayerStat, CustomScoringRule, League, SeasonConfig,
    WeeklyLineup, LineupSlot,
)

FIELD_POSITIONS = {"DEF", "MID", "FWD", "RUC", "FLEX"}


def get_named_team_status(afl_round, year):
    """Confirmed AFL team-selection state for a round.

    Returns (named_teams, named_player_ids):
      - named_teams: set of afl_team names that have a published lineup this round.
      - named_player_ids: set of player_ids named in the actual side (position
        is not EMERG — a listed emergency is NOT counted as selected, matching
        the squad-page convention).

    A field player whose afl_team IS named but whose id is NOT in named_player_ids
    has been omitted / withdrawn — they're confirmed out and their fantasy
    emergency can come on immediately, before the AFL game starts.
    """
    from models.database import AflTeamSelection

    sels = AflTeamSelection.query.filter_by(year=year, afl_round=afl_round).all()
    named_teams = set()
    named_pids = set()
    for s in sels:
        named_teams.add(s.afl_team)
        if s.player_id is not None and (s.position or "").upper() != "EMERG":
            named_pids.add(s.player_id)
    return named_teams, named_pids


def _round_fully_locked(round_games):
    """True once every game in the round has started (live/complete).

    At that point no more lineup swaps are possible, so a bye player's slot is
    final and their emergency can be resolved (end of round). Until then a bye
    player is still swappable, so we must not bring an emergency on for them.
    """
    return bool(round_games) and all(
        g.status in ("live", "complete") for g in round_games
    )


def score_round(league_id, afl_round, year):
    """Score all teams for a given round. Uses SuperCoach or custom scoring based on league config.
    Returns dict of {team_id: total_score}.
    """
    league = db.session.get(League, league_id)
    if not league:
        return {}

    teams = FantasyTeam.query.filter_by(league_id=league_id).all()
    scores = {}

    for team in teams:
        score = score_team_round(team.id, league_id, afl_round, year, league.scoring_type, league.hybrid_base)
        scores[team.id] = score

    # Single commit for all teams scored in this round
    db.session.commit()
    return scores


def score_team_round(team_id, league_id, afl_round, year, scoring_type, hybrid_base=None):
    """Score a single team for a round. Returns total score.

    NOTE: Does NOT commit — caller is responsible for db.session.commit().
    """
    # Check for a WeeklyLineup snapshot (rolling lockout).
    # Use it if it has slots — frozen for started games, live-updated for others.
    snapshot_lineup = WeeklyLineup.query.filter_by(
        team_id=team_id, afl_round=afl_round, year=year
    ).first()

    if snapshot_lineup:
        lineup_slots = LineupSlot.query.filter_by(lineup_id=snapshot_lineup.id).all()
        if lineup_slots:
            on_field = [s for s in lineup_slots
                        if not s.is_emergency and (s.position_code or "").upper() in FIELD_POSITIONS]
            emergencies = [s for s in lineup_slots if s.is_emergency]
            captain_entry = next((s for s in lineup_slots if s.is_captain), None)
            vc_entry = next((s for s in lineup_slots if s.is_vice_captain), None)
        else:
            snapshot_lineup = None  # fall through

    if not snapshot_lineup:
        # Fallback: no snapshot, use live FantasyRoster state
        roster_entries = FantasyRoster.query.filter_by(
            team_id=team_id, is_active=True
        ).all()

        on_field = [r for r in roster_entries if r.position_code in FIELD_POSITIONS and not r.is_emergency]
        emergencies = [r for r in roster_entries if r.is_emergency]
        captain_entry = next((r for r in roster_entries if r.is_captain), None)
        vc_entry = next((r for r in roster_entries if r.is_vice_captain), None)

    if not on_field:
        _save_round_score(team_id, afl_round, year, 0, 0, {})
        return 0

    total = 0.0
    captain_bonus = 0.0
    breakdown = {}

    # Pre-calculate emergency scores and sort by highest first
    em_scores = []
    for em in emergencies:
        em_score = _get_player_score(em.player_id, afl_round, year, league_id, scoring_type, hybrid_base)
        if em_score is not None:
            em_scores.append((em, em_score))
    em_scores.sort(key=lambda x: x[1], reverse=True)

    # Identify DNP field entries. A normal player is DNP once their game has
    # started with no score (or SC=0 = late out). A bye player is DNP only once
    # the round is fully locked — until then their slot is still swappable, so
    # the emergency must wait until end of round (no double-up if they swap).
    from models.database import AflGame, AflPlayer
    round_games = AflGame.query.filter_by(year=year, afl_round=afl_round).all()
    started_teams = {t for g in round_games if g.status in ("live", "complete")
                     for t in (g.home_team, g.away_team)}
    round_teams = {t for g in round_games for t in (g.home_team, g.away_team)}
    round_locked = _round_fully_locked(round_games)

    dnp_entries = []
    for entry in on_field:
        player_score = _get_player_score(entry.player_id, afl_round, year, league_id, scoring_type, hybrid_base)
        player = db.session.get(AflPlayer, entry.player_id)
        player_team = player.afl_team if player else ""

        if round_teams and player_team not in round_teams:
            # No game this round (bye): emergency comes on only at end of round
            if round_locked:
                dnp_entries.append(entry)
            else:
                breakdown[str(entry.player_id)] = 0
        elif player_score is None or (player_score == 0 and player_team in started_teams):
            # No score, or SC=0 from a started game (late out) = DNP
            if player_team in started_teams:
                dnp_entries.append(entry)
            else:
                # Game hasn't started yet — score 0 for now, not DNP
                breakdown[str(entry.player_id)] = 0
        else:
            total += player_score
            breakdown[str(entry.player_id)] = player_score

    # Assign highest-scoring emergencies to DNP slots
    used_emergencies = set()
    for entry in dnp_entries:
        replaced = False
        for em, em_score in em_scores:
            if em.player_id in used_emergencies:
                continue
            if not _positions_compatible(entry, em):
                continue
            used_emergencies.add(em.player_id)
            total += em_score
            breakdown[str(entry.player_id)] = 0
            breakdown[f"emergency_{em.player_id}"] = em_score
            replaced = True
            break
        if not replaced:
            breakdown[str(entry.player_id)] = 0

    # Captain bonus (check league toggle)
    sc = SeasonConfig.query.filter_by(league_id=league_id, year=year).first()
    captain_enabled = sc.captain_scoring_enabled if sc and sc.captain_scoring_enabled is not None else True

    if captain_enabled and captain_entry:
        cap_score = _get_player_score(captain_entry.player_id, afl_round, year, league_id, scoring_type, hybrid_base)
        if cap_score is not None and cap_score > 0:
            captain_bonus = cap_score  # doubled = original + bonus
        elif cap_score is None and vc_entry:
            # Captain DNP — use vice-captain
            vc_score = _get_player_score(vc_entry.player_id, afl_round, year, league_id, scoring_type, hybrid_base)
            if vc_score is not None and vc_score > 0:
                captain_bonus = vc_score

    total += captain_bonus
    _save_round_score(team_id, afl_round, year, total, captain_bonus, breakdown)
    return total


def _positions_compatible(field_entry, emergency_entry, players=None):
    """Check if an emergency can sub for a field player based on position.

    An emergency is compatible if they share at least one position with
    the field player. Falls back to True if position data is missing.

    Args:
        players: Optional dict {player_id: AflPlayer}. If provided, looks
                 up the emergency player there instead of via the ORM
                 relationship (useful when batch-loading for performance).
    """
    field_pos = (field_entry.position_code or "").upper()

    if players is not None:
        em_player = players.get(emergency_entry.player_id)
    else:
        em_player = emergency_entry.player

    if not field_pos or not em_player or not em_player.position:
        return True  # allow if data is missing

    em_positions = set(em_player.position.upper().split("/"))

    # BENCH/UTIL entries are flexible
    if field_pos in ("BENCH", "UTIL", "FLEX"):
        return True

    return field_pos in em_positions


def _get_player_score(player_id, afl_round, year, league_id, scoring_type, hybrid_base=None):
    """Get a player's score for a round.

    Supports 4 scoring types:
      supercoach  -> stat.supercoach_score
      afl_fantasy -> stat.afl_fantasy_score
      custom      -> sum(stat_value * points_per for each CustomScoringRule)
      hybrid      -> base_score(SC or AF) + sum(stat_value * points_per for bonus rules)

    Returns None if the player did not play (no stat record), or the numeric score.
    """
    stat = PlayerStat.query.filter_by(
        player_id=player_id, year=year, round=afl_round
    ).first()

    if stat is None:
        return None  # DNP — no stat record at all

    return _compute_score_from_stat(stat, league_id, scoring_type, hybrid_base)


def _compute_score_from_stat(stat, league_id, scoring_type, hybrid_base=None):
    """Compute score from a PlayerStat row for any scoring type."""
    if scoring_type == "supercoach":
        return stat.supercoach_score or 0

    if scoring_type == "afl_fantasy":
        return stat.afl_fantasy_score or 0

    if scoring_type == "hybrid":
        # Fetch league for weight/mode settings
        league = db.session.get(League, league_id)
        weight = league.hybrid_base_weight if league and league.hybrid_base_weight is not None else 1.0
        mode = league.hybrid_custom_mode if league and league.hybrid_custom_mode else "points"

        # Base score from official source
        base = (stat.afl_fantasy_score or 0) if hybrid_base == "afl_fantasy" else (stat.supercoach_score or 0)

        # Custom bonus from rules
        rules = CustomScoringRule.query.filter_by(league_id=league_id).all()
        custom_total = sum((getattr(stat, r.stat_column, 0) or 0) * r.points_per for r in rules)

        # Apply formula based on mode
        if mode == "percentage":
            return round(base * weight + custom_total * (1 - weight), 1)
        else:  # "points" — weighted base + flat custom bonus
            return round(base * weight + custom_total, 1)

    # Custom scoring (also used for ultimate_footy per-player contribution display)
    rules = CustomScoringRule.query.filter_by(league_id=league_id).all()
    total = 0.0
    for rule in rules:
        val = getattr(stat, rule.stat_column, 0) or 0
        total += val * rule.points_per
    return round(total, 1)


def _save_round_score(team_id, afl_round, year, total, captain_bonus, breakdown):
    """Save or update a team's round score.

    NOTE: Does NOT commit — caller is responsible for db.session.commit().
    """
    existing = RoundScore.query.filter_by(
        team_id=team_id, afl_round=afl_round, year=year
    ).first()
    if existing:
        existing.total_score = total
        existing.captain_bonus = captain_bonus
        existing.breakdown = breakdown
    else:
        rs = RoundScore(
            team_id=team_id,
            afl_round=afl_round,
            year=year,
            total_score=total,
            captain_bonus=captain_bonus,
            breakdown=breakdown,
        )
        db.session.add(rs)


def recalculate_standings(league_id, year):
    """Recalculate standings from all completed fixture results.
    4 pts per win, 2 pts per draw, sorted by ladder points then percentage then points for.

    For Ultimate Footy, percentage is calculated as total categories won / total
    categories played (since pf/pa are category counts, not points).
    """
    season_cfg = SeasonConfig.query.filter_by(league_id=league_id, year=year).first()
    pts_win = season_cfg.points_per_win if season_cfg else 4
    pts_draw = season_cfg.points_per_draw if season_cfg else 2

    league = db.session.get(League, league_id)
    is_uf = league and league.scoring_type == "ultimate_footy"

    teams = FantasyTeam.query.filter_by(league_id=league_id).all()
    team_stats = {t.id: {"wins": 0, "losses": 0, "draws": 0,
                          "pf": 0.0, "pa": 0.0} for t in teams}

    # Get all completed non-finals fixtures (exclude pre-season round 0)
    fixtures = Fixture.query.filter_by(
        league_id=league_id, year=year, status="completed", is_final=False
    ).filter(Fixture.afl_round > 0).all()

    for f in fixtures:
        hs = f.home_score or 0
        aws = f.away_score or 0

        team_stats[f.home_team_id]["pf"] += hs
        team_stats[f.home_team_id]["pa"] += aws
        team_stats[f.away_team_id]["pf"] += aws
        team_stats[f.away_team_id]["pa"] += hs

        if hs > aws:
            team_stats[f.home_team_id]["wins"] += 1
            team_stats[f.away_team_id]["losses"] += 1
        elif aws > hs:
            team_stats[f.away_team_id]["wins"] += 1
            team_stats[f.home_team_id]["losses"] += 1
        else:
            team_stats[f.home_team_id]["draws"] += 1
            team_stats[f.away_team_id]["draws"] += 1

    # For UF, determine total categories per fixture for proper percentage
    if is_uf:
        num_categories = CustomScoringRule.query.filter_by(league_id=league_id).count()
    else:
        num_categories = 0

    # Update standings
    for team_id, stats in team_stats.items():
        ladder_pts = stats["wins"] * pts_win + stats["draws"] * pts_draw

        if is_uf and num_categories > 0:
            # UF percentage: total categories won / total categories played
            games_played = stats["wins"] + stats["losses"] + stats["draws"]
            total_cats_played = games_played * num_categories
            percentage = (stats["pf"] / total_cats_played * 100) if total_cats_played > 0 else 0
        else:
            percentage = (stats["pf"] / stats["pa"] * 100) if stats["pa"] > 0 else 0

        standing = SeasonStanding.query.filter_by(
            league_id=league_id, team_id=team_id, year=year
        ).first()
        if not standing:
            standing = SeasonStanding(league_id=league_id, team_id=team_id, year=year)
            db.session.add(standing)

        standing.wins = stats["wins"]
        standing.losses = stats["losses"]
        standing.draws = stats["draws"]
        standing.points_for = round(stats["pf"], 1)
        standing.points_against = round(stats["pa"], 1)
        standing.percentage = round(percentage, 1)
        standing.ladder_points = ladder_pts

    db.session.commit()


def get_standings(league_id, year):
    """Get standings sorted by ladder points, then percentage, then points for."""
    return (
        SeasonStanding.query
        .filter_by(league_id=league_id, year=year)
        .order_by(
            SeasonStanding.ladder_points.desc(),
            SeasonStanding.percentage.desc(),
            SeasonStanding.points_for.desc(),
        )
        .all()
    )


def score_round_ultimate(league_id, afl_round, year):
    """Score all fixtures for an Ultimate Footy league.

    Instead of summing player points, teams compete head-to-head on stat
    categories.  For each category the team with the higher aggregate wins 1
    point.  Ties award 0 to both.

    Updates Fixture scores directly and saves RoundScore per team.
    Returns dict {team_id: categories_won}.
    """
    categories = [r.stat_column for r in CustomScoringRule.query.filter_by(league_id=league_id).all()]
    if not categories:
        return {}

    fixtures = Fixture.query.filter_by(
        league_id=league_id, afl_round=afl_round, year=year
    ).all()

    scores = {}
    for f in fixtures:
        breakdown = _compute_uf_fixture(f, league_id, afl_round, year, categories)
        home_wins = sum(1 for b in breakdown if b["winner"] == "home")
        away_wins = sum(1 for b in breakdown if b["winner"] == "away")

        f.home_score = home_wins
        f.away_score = away_wins

        # Save RoundScore for each team
        _save_round_score(f.home_team_id, afl_round, year, home_wins, 0,
                          {"stat_totals": {b["stat"]: b["home"] for b in breakdown},
                           "categories_won": home_wins})
        _save_round_score(f.away_team_id, afl_round, year, away_wins, 0,
                          {"stat_totals": {b["stat"]: b["away"] for b in breakdown},
                           "categories_won": away_wins})

        scores[f.home_team_id] = home_wins
        scores[f.away_team_id] = away_wins

    db.session.commit()
    return scores


def _compute_uf_fixture(fixture, league_id, afl_round, year, categories):
    """Compute per-category breakdown for a single UF fixture.

    Returns list of dicts: [{"stat": ..., "home": total, "away": total, "winner": "home"|"away"|"tie"}, ...]
    """
    home_roster = FantasyRoster.query.filter_by(team_id=fixture.home_team_id, is_active=True).all()
    away_roster = FantasyRoster.query.filter_by(team_id=fixture.away_team_id, is_active=True).all()

    home_ids = [r.player_id for r in home_roster if r.position_code in FIELD_POSITIONS and not r.is_emergency]
    away_ids = [r.player_id for r in away_roster if r.position_code in FIELD_POSITIONS and not r.is_emergency]

    home_stats = PlayerStat.query.filter(
        PlayerStat.player_id.in_(home_ids),
        PlayerStat.year == year,
        PlayerStat.round == afl_round,
    ).all() if home_ids else []

    away_stats = PlayerStat.query.filter(
        PlayerStat.player_id.in_(away_ids),
        PlayerStat.year == year,
        PlayerStat.round == afl_round,
    ).all() if away_ids else []

    breakdown = []
    for cat in categories:
        home_total = sum(getattr(s, cat, 0) or 0 for s in home_stats)
        away_total = sum(getattr(s, cat, 0) or 0 for s in away_stats)
        if home_total > away_total:
            winner = "home"
        elif away_total > home_total:
            winner = "away"
        else:
            winner = "tie"
        breakdown.append({"stat": cat, "home": home_total, "away": away_total, "winner": winner})

    return breakdown


def compute_uf_breakdown(fixture, league_id):
    """On-the-fly UF category breakdown for display (matchup detail page)."""
    categories = [r.stat_column for r in CustomScoringRule.query.filter_by(league_id=league_id).all()]
    if not categories:
        return []
    return _compute_uf_fixture(fixture, league_id, fixture.afl_round, fixture.year, categories)


def finalize_round(league_id, afl_round, year):
    """End-of-round: score all teams, resolve fixtures, update standings.

    Called by the commissioner to close out a round.
    Also advances finals if the completed fixture is a finals match.
    Returns the scores dict {team_id: total_score}.
    """
    # Guard: don't re-score an already-finalized round
    fixtures = Fixture.query.filter_by(
        league_id=league_id, afl_round=afl_round, year=year
    ).all()
    if fixtures and all(f.status == "completed" for f in fixtures):
        # Return existing scores without re-calculating
        teams = FantasyTeam.query.filter_by(league_id=league_id).all()
        return {
            t.id: (RoundScore.query.filter_by(
                team_id=t.id, afl_round=afl_round, year=year
            ).first() or type('', (), {'total_score': 0})()).total_score
            for t in teams
        }

    league = db.session.get(League, league_id)

    if league and league.scoring_type == "ultimate_footy":
        # UF: score at fixture level (category wins)
        scores = score_round_ultimate(league_id, afl_round, year)
        # Fixtures already updated inside score_round_ultimate; mark completed
        fixtures = Fixture.query.filter_by(
            league_id=league_id, afl_round=afl_round, year=year
        ).all()
        for f in fixtures:
            f.status = "completed"
        db.session.commit()
    else:
        # Standard scoring path
        # 1. Score all teams (commits internally)
        scores = score_round(league_id, afl_round, year)

        # 2. Update fixture results
        fixtures = Fixture.query.filter_by(
            league_id=league_id, afl_round=afl_round, year=year
        ).all()
        for f in fixtures:
            f.home_score = scores.get(f.home_team_id, 0)
            f.away_score = scores.get(f.away_team_id, 0)
            f.status = "completed"

        db.session.commit()

    # 3. Recalculate standings (only from regular-season fixtures)
    recalculate_standings(league_id, year)

    # 4. Advance finals bracket if applicable
    has_finals = any(f.is_final for f in fixtures)
    if has_finals:
        from models.fixture_manager import advance_finals
        advance_finals(league_id, year)

    # 5. Auto-finalize Reserve 7s alongside main comp
    try:
        from models.reserve7s_engine import finalize_7s_round as _fin7s
        from models.database import Reserve7sFixture
        has_7s = Reserve7sFixture.query.filter_by(
            league_id=league_id, afl_round=afl_round, year=year,
        ).first() is not None
        if has_7s:
            _fin7s(league_id, afl_round, year)
    except Exception:
        import logging
        logging.getLogger(__name__).warning("7s finalize failed", exc_info=True)

    # 6. Recompute power rankings
    try:
        from models.power_rankings import compute_power_rankings
        compute_power_rankings(league_id, afl_round, year)
    except Exception:
        import logging
        logging.getLogger(__name__).warning("Power rankings failed", exc_info=True)

    # 7. Honours earned and records broken this round, grouped, to Activity
    #    and every coach (models/round_news.py)
    try:
        from models.round_news import post_round_news
        post_round_news(league_id, year, afl_round)
    except Exception:
        import logging
        logging.getLogger(__name__).warning("Round news failed", exc_info=True)

    # 8. The Monday column (models/columnist.py), written in the background:
    #    the model takes up to a minute and finalising must not wait on it.
    try:
        import threading
        from flask import current_app
        app = current_app._get_current_object()

        def _column():
            with app.app_context():
                try:
                    from models.columnist import publish
                    publish(league_id, year, afl_round)
                except Exception:
                    import logging
                    logging.getLogger(__name__).warning("Column failed", exc_info=True)
        threading.Thread(target=_column, daemon=True).start()
    except Exception:
        import logging
        logging.getLogger(__name__).warning("Column not started", exc_info=True)

    return scores


def get_live_scores(league_id, afl_round, year):
    """Get current round scores for all teams (for live display).

    Includes players_played / players_total counts so mini-cards can
    show progress (e.g. '5/18 played').
    """
    teams = FantasyTeam.query.filter_by(league_id=league_id).all()
    team_ids = [t.id for t in teams]

    # Batch: all active roster entries for all teams
    all_roster = FantasyRoster.query.filter(
        FantasyRoster.team_id.in_(team_ids),
        FantasyRoster.is_active == True,
    ).all()

    # Group on-field player IDs by team (field + bench starters, not emergency/reserve)
    # Also track captain / vice-captain player IDs per team
    team_field = {}
    team_captain = {}     # team_id -> player_id
    team_vc = {}          # team_id -> player_id
    for r in all_roster:
        if r.is_captain:
            team_captain[r.team_id] = r.player_id
        if r.is_vice_captain:
            team_vc[r.team_id] = r.player_id
        if not r.is_benched and not r.is_emergency:
            team_field.setdefault(r.team_id, []).append(r.player_id)

    # Batch: which of those players have stats this round (= their game has produced data)
    all_field_ids = [pid for pids in team_field.values() for pid in pids]
    # Also include captain/VC IDs so we can check if they've played
    cap_vc_ids = set(team_captain.values()) | set(team_vc.values())
    all_check_ids = list(set(all_field_ids) | cap_vc_ids)
    played_set = set()
    if all_check_ids:
        stats = PlayerStat.query.filter(
            PlayerStat.player_id.in_(all_check_ids),
            PlayerStat.year == year,
            PlayerStat.round == afl_round,
        ).with_entities(PlayerStat.player_id).all()
        played_set = {s[0] for s in stats}

    scores = {}
    for team in teams:
        rs = RoundScore.query.filter_by(
            team_id=team.id, afl_round=afl_round, year=year
        ).first()
        field_ids = team_field.get(team.id, [])
        cap_id = team_captain.get(team.id)
        vc_id = team_vc.get(team.id)
        scores[team.id] = {
            "team_name": team.name,
            "total_score": rs.total_score if rs else 0,
            "captain_bonus": rs.captain_bonus if rs else 0,
            "players_played": sum(1 for pid in field_ids if pid in played_set),
            "players_total": len(field_ids),
            "has_captain": cap_id is not None,
            "captain_played": cap_id in played_set if cap_id else False,
            "has_vc": vc_id is not None,
            "vc_played": vc_id in played_set if vc_id else False,
        }
    return scores


def get_team_round_scores(team_id, year):
    """Get all round scores for a team across the season."""
    return (
        RoundScore.query
        .filter_by(team_id=team_id, year=year)
        .order_by(RoundScore.afl_round)
        .all()
    )


def compute_custom_breakdown(fixture, league_id):
    """Per-stat breakdown for custom/hybrid scoring leagues.

    Returns list of dicts:
        [{"stat": col, "points_per": multiplier,
          "home_raw": raw_total, "away_raw": raw_total,
          "home_pts": points, "away_pts": points,
          "winner": "home"|"away"|"tie"}, ...]
    """
    rules = CustomScoringRule.query.filter_by(league_id=league_id).all()
    if not rules:
        return []

    home_roster = FantasyRoster.query.filter_by(
        team_id=fixture.home_team_id, is_active=True
    ).all()
    away_roster = FantasyRoster.query.filter_by(
        team_id=fixture.away_team_id, is_active=True
    ).all()

    home_ids = [r.player_id for r in home_roster if r.position_code in FIELD_POSITIONS and not r.is_emergency]
    away_ids = [r.player_id for r in away_roster if r.position_code in FIELD_POSITIONS and not r.is_emergency]

    home_stats = PlayerStat.query.filter(
        PlayerStat.player_id.in_(home_ids),
        PlayerStat.year == fixture.year,
        PlayerStat.round == fixture.afl_round,
    ).all() if home_ids else []

    away_stats = PlayerStat.query.filter(
        PlayerStat.player_id.in_(away_ids),
        PlayerStat.year == fixture.year,
        PlayerStat.round == fixture.afl_round,
    ).all() if away_ids else []

    breakdown = []
    for rule in rules:
        home_raw = sum(getattr(s, rule.stat_column, 0) or 0 for s in home_stats)
        away_raw = sum(getattr(s, rule.stat_column, 0) or 0 for s in away_stats)
        home_pts = round(home_raw * rule.points_per, 1)
        away_pts = round(away_raw * rule.points_per, 1)

        if home_pts > away_pts:
            winner = "home"
        elif away_pts > home_pts:
            winner = "away"
        else:
            winner = "tie"

        breakdown.append({
            "stat": rule.stat_column,
            "points_per": rule.points_per,
            "home_raw": home_raw,
            "away_raw": away_raw,
            "home_pts": home_pts,
            "away_pts": away_pts,
            "winner": winner,
        })

    return breakdown


def compute_player_breakdown(fixture, league_id):
    """Per-player score breakdown for completed fixtures.

    Returns dict:
        {"home": [{"name": str, "score": float, "is_emergency": bool}, ...],
         "away": [...],
         "home_total": float, "away_total": float,
         "home_captain_bonus": float, "away_captain_bonus": float}
    """
    from models.database import AflPlayer

    home_rs = RoundScore.query.filter_by(
        team_id=fixture.home_team_id,
        afl_round=fixture.afl_round,
        year=fixture.year,
    ).first()
    away_rs = RoundScore.query.filter_by(
        team_id=fixture.away_team_id,
        afl_round=fixture.afl_round,
        year=fixture.year,
    ).first()

    def parse_breakdown(rs):
        if not rs or not rs.breakdown:
            return []
        # UF breakdown has different format — skip player parsing for it
        if "stat_totals" in rs.breakdown:
            return []

        # Build emergency→field mapping from breakdown keys
        emg_pids = set()
        field_dnp_pids = set()  # field players with score 0 who were replaced
        for pid_str in rs.breakdown:
            if pid_str.startswith("emergency_"):
                emg_pids.add(int(pid_str.replace("emergency_", "")))

        # Field players with score 0 who have a corresponding emergency = DNP + replaced
        # Field players with score 0 who have NO emergency = DNP + not replaced
        for pid_str, score in rs.breakdown.items():
            if not pid_str.startswith("emergency_") and score == 0:
                field_dnp_pids.add(int(pid_str))

        # Map: which emergency replaced which DNP (by matching breakdown order)
        emg_replaces = {}
        for emg_pid in emg_pids:
            # The emergency's score is stored; find the field DNP it replaced
            # (the field entry with score 0 that appeared before this emergency)
            for pid_str in rs.breakdown:
                if pid_str.startswith("emergency_"):
                    continue
                try:
                    fid = int(pid_str)
                except (ValueError, TypeError):
                    continue
                if rs.breakdown[pid_str] == 0 and fid not in emg_replaces.values():
                    emg_replaces[emg_pid] = fid
                    break

        players = []
        for pid_str, score in rs.breakdown.items():
            if pid_str.startswith("emergency_"):
                pid = int(pid_str.replace("emergency_", ""))
                player = db.session.get(AflPlayer, pid)
                replaced_pid = emg_replaces.get(pid)
                replaced_player = db.session.get(AflPlayer, replaced_pid) if replaced_pid else None
                players.append({
                    "name": player.name if player else f"Player {pid}",
                    "score": score,
                    "is_emergency": True,
                    "subbed_on": True,
                    "is_dnp": False,
                    "replaces": replaced_player.name if replaced_player else "",
                })
            else:
                try:
                    pid = int(pid_str)
                except (ValueError, TypeError):
                    continue
                player = db.session.get(AflPlayer, pid)
                is_dnp = pid in field_dnp_pids
                players.append({
                    "name": player.name if player else f"Player {pid}",
                    "score": score,
                    "is_emergency": False,
                    "subbed_on": False,
                    "is_dnp": is_dnp,
                    "replaces": "",
                })
        return sorted(players, key=lambda p: (-1 if p["is_dnp"] else 0, -p["score"]))

    return {
        "home": parse_breakdown(home_rs),
        "away": parse_breakdown(away_rs),
        "home_total": home_rs.total_score if home_rs else 0,
        "away_total": away_rs.total_score if away_rs else 0,
        "home_captain_bonus": home_rs.captain_bonus if home_rs else 0,
        "away_captain_bonus": away_rs.captain_bonus if away_rs else 0,
    }


def get_scoring_context(league):
    """Build a scoring context dict for template rendering.

    Returns dict with scoring type info, labels, and score terminology
    that templates can use to adapt their display.
    """
    scoring_type = league.scoring_type or "supercoach"
    is_uf = scoring_type == "ultimate_footy"
    is_custom = scoring_type == "custom"
    is_hybrid = scoring_type == "hybrid"

    from models.database import CustomScoringRule
    has_custom_rules = CustomScoringRule.query.filter_by(league_id=league.id).count() > 0

    labels = {
        "supercoach": "SuperCoach",
        "afl_fantasy": "AFL Fantasy",
        "custom": "Custom",
        "hybrid": "Hybrid",
        "ultimate_footy": "Ultimate Footy",
    }

    return {
        "type": scoring_type,
        "label": labels.get(scoring_type, scoring_type),
        "is_uf": is_uf,
        "is_custom": is_custom,
        "is_hybrid": is_hybrid,
        "has_custom_rules": has_custom_rules,
        "score_label": "Categories" if is_uf else "Points",
        "for_label": "Cat W" if is_uf else "For",
        "against_label": "Cat L" if is_uf else "Agst",
        "pct_label": "Win %" if is_uf else "%",
    }
