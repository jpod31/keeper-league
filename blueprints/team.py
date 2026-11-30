"""Fantasy team management blueprint: lineup, squad, stats."""

import os
import logging
from models.player_photos import photo_url as player_photo_url
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, send_from_directory, current_app
from flask_login import login_required, current_user

from sqlalchemy import func as sa_func

from models.database import (
    db, League, FantasyTeam, FantasyRoster, AflPlayer, AflGame,
    LeaguePositionSlot, WeeklyLineup, LineupSlot,
    PlayerStat, RoundScore, UserDraftWeights, LeagueDraftWeights,
    LongTermInjury, SeasonConfig, DelistPeriod, DelistAction,
    AflTeamSelection,
)
from blueprints import check_league_access
from models.lineup_manager import (
    get_or_create_lineup, get_lineup_with_slots, set_lineup,
    auto_fill_lineup, lock_lineup, get_bye_players, optimise_roster,
    snapshot_lineups_for_round,
)
from models.field_layout import calc_zone_rows, is_rookie


def _refresh_snapshot_if_live(league):
    """Refresh the weekly lineup snapshot if a round is currently live."""
    from scrapers.squiggle import get_current_round
    try:
        afl_round = get_current_round(league.season_year)
        if afl_round:
            snapshot_lineups_for_round(afl_round, league.season_year)
            db.session.commit()
    except Exception:
        logger.warning("Lineup snapshot refresh failed for league %s", league.id, exc_info=True)
        db.session.rollback()
import config
from config import TEAM_LOGOS

team_bp = Blueprint("team", __name__, url_prefix="/leagues",
                    template_folder="../templates")


@team_bp.route("/<int:league_id>/team/<int:team_id>")
@login_required
def squad(league_id, team_id):
    league = db.session.get(League, league_id)
    team = db.session.get(FantasyTeam, team_id)
    if not league or not team or team.league_id != league_id:
        flash("Team not found.", "warning")
        return redirect(url_for("leagues.dashboard", league_id=league_id))

    roster = (
        FantasyRoster.query
        .filter_by(team_id=team_id, is_active=True)
        .all()
    )
    players = [r.player for r in roster]
    players.sort(key=lambda p: p.sc_avg or 0, reverse=True)

    is_owner = team.owner_id == current_user.id
    view = request.args.get("view", "field")

    # ── Delist period info for list view ──
    delist_is_open = False
    delist_period = None
    team_delist_count = 0
    min_delists = 0
    delist_remaining = 0
    delist_target_size = None
    delisted_player_ids = set()
    next_delist_info = None
    if is_owner:
        from models.window_state import get_open_delist_period
        # Date-checked: a stale status="open" whose closes_at has passed is NOT
        # open (that was leaving the delist bubble on every card after the
        # period ended).
        delist_period = get_open_delist_period(league_id, league.season_year)
        if delist_period:
            from models.season_manager import delist_requirement
            delist_is_open = True
            _req = delist_requirement(delist_period, team_id, league)
            team_delist_count = _req["done"]
            # In the off-season this is derived from the size you must finish
            # at, not a flat cut count — see delist_requirement.
            min_delists = _req["required"]
            delist_remaining = _req["remaining"]
            delist_target_size = _req["target_size"]
            delisted_actions = DelistAction.query.filter_by(
                delist_period_id=delist_period.id, team_id=team_id
            ).all()
            delisted_player_ids = {a.player_id for a in delisted_actions}
        else:
            # Compute next delist period info for countdown
            season_cfg = SeasonConfig.query.filter_by(
                league_id=league_id, year=league.season_year
            ).first()
            if season_cfg:
                phase = season_cfg.season_phase or "regular"
                if phase == "regular" and season_cfg.mid_season_draft_enabled and season_cfg.mid_season_draft_after_round:
                    next_delist_info = f"After Round {season_cfg.mid_season_draft_after_round} (Midseason)"
                elif phase in ("regular", "midseason") and season_cfg.offseason_start_date:
                    next_delist_info = season_cfg.offseason_start_date.strftime("Opens %d %b %Y (Offseason)")
                # If offseason and delist already closed, no upcoming

    # Build selected_player_ids for ALL views (status dots)
    selected_player_ids = set()
    try:
        _round_game = (
            AflGame.query
            .filter(AflGame.year == league.season_year,
                    AflGame.status.in_(["live", "scheduled"]))
            .order_by(AflGame.scheduled_start.asc())
            .first()
        )
        _sel_round = _round_game.afl_round if _round_game else None
        if _sel_round is not None:
            sel_rows = AflTeamSelection.query.filter_by(
                year=league.season_year, afl_round=_sel_round
            ).filter(
                AflTeamSelection.player_id.isnot(None),
                AflTeamSelection.position != "EMERG",
            ).all()
            selected_player_ids = {s.player_id for s in sel_rows}
    except Exception:
        pass

    # ── Emergency / 7s / injury data for ALL views (mobile badges) ──
    roster_map_all = {r.player_id: r for r in roster}
    emergency_ids_all = [r.player_id for r in roster if r.is_emergency and r.is_benched]
    sevens_ids_all = []
    try:
        from models.database import Reserve7sLineup
        from blueprints.reserve7s import get_7s_target
        _7s_year, _7s_round, _ = get_7s_target(league_id, league.season_year)
        _7s_entries = Reserve7sLineup.query.filter_by(
            league_id=league_id, team_id=team_id,
            afl_round=_7s_round, year=_7s_year,
        ).all()
        sevens_ids_all = [e.player_id for e in _7s_entries]
    except Exception:
        pass

    # For field view, build structured position data server-side
    field_data = None
    if view == "field":
        position_slots = LeaguePositionSlot.query.filter_by(league_id=league_id).all()

        # ── Slot counts from league config (or defaults) ──
        slot_counts = {}
        flex_count = 0
        for ps in position_slots:
            if ps.is_bench and ps.position_code == "FLEX":
                flex_count = ps.count
            elif not ps.is_bench:
                slot_counts[ps.position_code] = ps.count

        if not slot_counts:
            slot_counts = config.POSITIONS.copy()
        if not flex_count:
            flex_count = 1

        # ── Always read captain / VC from roster ──
        cap_id = None
        vc_id = None
        roster_map = {r.player_id: r for r in roster}
        for r in roster:
            if r.is_captain:
                cap_id = r.player_id
            if r.is_vice_captain:
                vc_id = r.player_id

        zones = {}   # pos_code -> [player_or_None, ...]
        flex_data = [{"player": None} for _ in range(flex_count)]
        used_ids = set()

        # ── Step 1: Read already-positioned players from DB ──
        flex_players = []
        for r in roster:
            p = r.player
            if not r.is_benched and r.position_code in ("DEF", "MID", "FWD", "RUC"):
                zones.setdefault(r.position_code, []).append(p)
                used_ids.add(p.id)
            elif not r.is_benched and r.position_code == "FLEX":
                flex_players.append(p)
                used_ids.add(p.id)

        # Place already-positioned FLEX players into flex_data slots
        for i, p in enumerate(flex_players[:flex_count]):
            flex_data[i]["player"] = p

        # ── Step 2: Auto-fill empty on-field slots with unpositioned players ──
        unpositioned = sorted(
            [p for p in players if p.id not in used_ids],
            key=lambda p: p.sc_avg or 0, reverse=True,
        )
        fill_order = sorted(slot_counts.keys(), key=lambda pos: slot_counts[pos])
        for pos in fill_order:
            current = zones.get(pos, [])
            needed = slot_counts[pos] - len(current)
            if needed <= 0:
                continue
            for p in list(unpositioned):
                if needed <= 0:
                    break
                p_positions = (p.position or "MID").split("/")
                primary = p_positions[0] if p_positions[0] in ("DEF", "MID", "FWD", "RUC") else "MID"
                if pos in p_positions or (pos == primary):
                    zones.setdefault(pos, []).append(p)
                    used_ids.add(p.id)
                    unpositioned.remove(p)
                    needed -= 1

        # Pad each zone with None to reach full slot count. Players beyond
        # a zone's cap are illegal on-field overflow (e.g. left over after a
        # slot-count reduction). They get truncated out of the displayed
        # field and fall into reserves — but unless we also demote them in
        # the DB they keep is_benched=0/position_code='FWD', which makes a
        # bench-to-bench swap wrongly fail the on-field check ("can't play FWD").
        overflow_players = []
        for code, count in slot_counts.items():
            current = zones.get(code, [])
            if len(current) > count:
                overflow_players.extend(p for p in current[count:] if p is not None)
            while len(current) < count:
                current.append(None)
            zones[code] = current[:count]

        if overflow_players:
            for p in overflow_players:
                entry = roster_map.get(p.id)
                if entry:
                    entry.is_benched = True
                    entry.position_code = None
                    entry.is_captain = False
                    entry.is_vice_captain = False
            db.session.commit()

        # Rebuild used_ids from truncated zones
        used_ids = set()
        for plist in zones.values():
            for p in plist:
                if p is not None:
                    used_ids.add(p.id)
        for fd in flex_data:
            if fd["player"] is not None:
                used_ids.add(fd["player"].id)

        # ── Step 3: Auto-fill empty FLEX slots ──
        for i, slot in enumerate(flex_data):
            if slot["player"] is not None:
                continue
            remaining = sorted(
                [p for p in players if p.id not in used_ids],
                key=lambda p: p.sc_avg or 0, reverse=True,
            )
            if remaining:
                flex_data[i]["player"] = remaining[0]
                used_ids.add(remaining[0].id)

        flex_filled = sum(1 for fd in flex_data if fd["player"] is not None)

        # LTIL entries — exclude from reserves (approved only)
        ltil_entries = LongTermInjury.query.filter_by(
            team_id=team_id, removed_at=None, year=league.season_year, status="approved"
        ).all()
        # Pending LTIL entries — show in sidebar with different styling
        pending_ltil = LongTermInjury.query.filter_by(
            team_id=team_id, removed_at=None, year=league.season_year, status="pending"
        ).all()
        ltil_player_ids = {lt.player_id for lt in ltil_entries}

        # Reserves: all roster players not on-field, not in FLEX, not on LTIL
        # Grouped by highest-priority position (FWD > DEF > RUC > MID),
        # sorted within each group by SC avg (fallback to rating)
        # Emergency and 7s players are separated into their own lists for dedicated UI sections.
        _all_reserve_players = [p for p in players if p.id not in used_ids and p.id not in ltil_player_ids]
        _emg_set = set(eid for r in roster if r.is_emergency and r.is_benched for eid in [r.player_id])
        emergency_players = [p for p in _all_reserve_players if p.id in _emg_set]
        # 7s players separated (computed later after sevens_ids is built)
        _reserve_players = [p for p in _all_reserve_players if p.id not in _emg_set]
        _sort_key = lambda p: (p.sc_avg or 0, p.rating or 0)
        _pos_priority = {"FWD": 0, "DEF": 1, "RUC": 2, "MID": 3}
        _pos_order = ["DEF", "MID", "RUC", "FWD"]
        reserves_by_pos = {}
        for p in _reserve_players:
            positions = (p.position or "MID").split("/")
            # Pick highest-priority position for grouping
            best = min(positions, key=lambda x: _pos_priority.get(x, 99))
            if best not in _pos_priority:
                best = "MID"
            reserves_by_pos.setdefault(best, []).append(p)
        for pos in reserves_by_pos:
            reserves_by_pos[pos].sort(key=_sort_key, reverse=True)
        # Flat list for backward compat
        reserves = []
        for pos in _pos_order:
            reserves.extend(reserves_by_pos.get(pos, []))

        # ── Step 4: Persist to DB so swap/captain/VC operations work ──
        needs_persist = is_owner and any(
            roster_map.get(p.id) and (
                roster_map[p.id].position_code is None or roster_map[p.id].is_benched
            )
            for plist in zones.values() for p in plist
            if p is not None and p.id in roster_map
        )
        if needs_persist:
            for code, plist in zones.items():
                for p in plist:
                    if p is not None:
                        entry = roster_map.get(p.id)
                        if entry and (entry.position_code != code or entry.is_benched):
                            entry.position_code = code
                            entry.is_benched = False
            for fd in flex_data:
                p = fd["player"]
                if p is not None:
                    entry = roster_map.get(p.id)
                    if entry and (entry.position_code != "FLEX" or entry.is_benched):
                        entry.position_code = "FLEX"
                        entry.is_benched = False
            db.session.commit()

        # Counts for the header badges
        zone_filled = {code: sum(1 for p in plist if p is not None)
                       for code, plist in zones.items()}

        # Dynamic row layouts for each zone (adapts field view to any count)
        zone_layouts = {}
        for code, count in slot_counts.items():
            zone_layouts[code] = calc_zone_rows(count)

        # Emergency IDs — only reserves (is_benched=True) can be emergency.
        # Also fix any stale is_emergency flags on non-reserve players.
        emergency_ids = []
        fixed_stale = False
        for r in roster:
            if r.is_emergency:
                if r.is_benched:
                    emergency_ids.append(r.player_id)
                else:
                    # Stale flag — player is on field but still marked emergency
                    r.is_emergency = False
                    fixed_stale = True
        if fixed_stale:
            db.session.commit()

        # Next lockout time — earliest scheduled game start for players on team
        next_lockout_time = None
        teams_playing = set()
        locked_teams = set()
        current_afl_round = None
        try:
            team_afl_teams = set(p.afl_team for p in players if p and p.afl_team)
            # Once the league's own season is done there is no round being
            # selected for, so nobody is "on a bye" and nothing is locked —
            # the AFL calendar rolling into finals must not paint every
            # non-finalist BYE.
            from models.season_manager import league_season_over
            season_done = league_season_over(league_id, league.season_year)
            # Find the current/next round: first check live games, then scheduled
            current_round_game = None if season_done else (
                AflGame.query
                .filter(AflGame.year == league.season_year,
                        AflGame.status.in_(["live", "scheduled"]))
                .order_by(AflGame.scheduled_start.asc())
                .first()
            )
            if current_round_game:
                current_afl_round = current_round_game.afl_round
                round_games = AflGame.query.filter_by(
                    year=league.season_year, afl_round=current_afl_round
                ).all()
                for g in round_games:
                    teams_playing.add(g.home_team)
                    teams_playing.add(g.away_team)
                # A lockout only exists to protect a match that counts. Through
                # September the AFL keeps playing while most teams have no
                # fixture left -- knocked out, or never in the finals at all --
                # and freezing their side would be freezing it for nothing.
                from models.season_manager import team_round_is_consequential
                lockout_in_force = team_round_is_consequential(
                    team_id, current_afl_round, league.season_year
                )
                # Build set of teams whose game has started (locked)
                # Check both status AND scheduled_start time as fallback
                locked_teams = set()
                now = datetime.now()
                if lockout_in_force:
                    for g in round_games:
                        if g.status in ("live", "complete") or (g.scheduled_start and g.scheduled_start <= now):
                            locked_teams.add(g.home_team)
                            locked_teams.add(g.away_team)
                    # Find earliest not-yet-started game for lockout countdown
                    for g in sorted(round_games, key=lambda x: x.scheduled_start or datetime.max):
                        if g.scheduled_start and g.scheduled_start > now and g.status == "scheduled":
                            if g.home_team in team_afl_teams or g.away_team in team_afl_teams:
                                next_lockout_time = g.scheduled_start.isoformat()
                                break
        except Exception:
            pass

        # Build set of player IDs selected in AFL team lineups this round
        # Excludes emergencies — they are NOT playing
        selected_player_ids = set()
        if current_afl_round is not None:
            sel_rows = AflTeamSelection.query.filter_by(
                year=league.season_year, afl_round=current_afl_round
            ).filter(
                AflTeamSelection.player_id.isnot(None),
                AflTeamSelection.position != "EMERG",
            ).all()
            selected_player_ids = {s.player_id for s in sel_rows}

        # LTIL / SSP config
        season_cfg = SeasonConfig.query.filter_by(
            league_id=league_id, year=league.season_year
        ).first()
        ssp_slots = season_cfg.ssp_slots if season_cfg and season_cfg.ssp_slots else 1
        ssp_enabled = season_cfg.ssp_enabled if season_cfg else True
        now = datetime.now(timezone.utc)
        ssp_window_active = False
        if season_cfg and season_cfg.ssp_window_open and season_cfg.ssp_window_close:
            ssp_window_active = season_cfg.ssp_window_open <= now <= season_cfg.ssp_window_close
        # LTIL can be re-activated during off-season OR while a trade
        # window is open (mid-season too) — the trade_manager already
        # permits this, but the FieldView hid the X button without
        # the flag.
        can_remove_ltil = (
            league.status in ("offseason", "setup")
            or bool(league.trade_window_open)
        )

        # Reserve 7s lineup IDs for the upcoming round
        from models.database import Reserve7sLineup, Reserve7sFixture
        from blueprints.reserve7s import get_7s_target, _ensure_7s_lineup, AGE_CUTOFF
        sevens_year, sevens_round, sevens_is_plan = get_7s_target(
            league_id, league.season_year)
        sevens_entries = _ensure_7s_lineup(
            league_id, team_id, sevens_round, sevens_year,
        )
        sevens_ids = [e.player_id for e in sevens_entries]
        sevens_captain_id = next((e.player_id for e in sevens_entries if e.is_captain), None)
        # Check if 7s fixture exists (so we know to show the bubbles)
        # Planning next year's side counts as a reason to show the section,
        # even before that season's fixtures exist.
        has_7s_fixture = sevens_is_plan or Reserve7sFixture.query.filter_by(
            league_id=league_id, year=league.season_year, is_final=False,
        ).first() is not None

        # Separate 7s players from reserves into dedicated section
        _sevens_set = set(sevens_ids)
        sevens_players = [p for p in reserves if p.id in _sevens_set]
        if _sevens_set:
            reserves = [p for p in reserves if p.id not in _sevens_set]
            reserves_by_pos = {}
            for p in reserves:
                positions = (p.position or "MID").split("/")
                best = min(positions, key=lambda x: _pos_priority.get(x, 99))
                if best not in _pos_priority:
                    best = "MID"
                reserves_by_pos.setdefault(best, []).append(p)

        # Injury list: injured reserves not in field/emergency/7s, sorted by severity
        _severity_order = {"test": 0, "short": 1, "medium": 2, "long": 3, "season": 4}
        injury_list = [p for p in reserves if p.injury_severity]
        injury_list.sort(key=lambda p: _severity_order.get(p.injury_severity, 99))
        if injury_list:
            _injury_ids = {p.id for p in injury_list}
            reserves = [p for p in reserves if p.id not in _injury_ids]
            reserves_by_pos = {}
            for p in reserves:
                positions = (p.position or "MID").split("/")
                best = min(positions, key=lambda x: _pos_priority.get(x, 99))
                if best not in _pos_priority:
                    best = "MID"
                reserves_by_pos.setdefault(best, []).append(p)

        # Rookies: bench players who are young (<22) AND low-rated (<70 in the
        # AFL ratings doc). Field / flex / 7s / emergency / injury already
        # pulled their players out of `reserves` above, so this only catches
        # genuine bench sitters — those take precedence as required.
        rookies = [p for p in reserves if is_rookie(p.age, p.rating)]
        if rookies:
            _rookie_ids = {p.id for p in rookies}
            reserves = [p for p in reserves if p.id not in _rookie_ids]
            reserves_by_pos = {}
            for p in reserves:
                positions = (p.position or "MID").split("/")
                best = min(positions, key=lambda x: _pos_priority.get(x, 99))
                if best not in _pos_priority:
                    best = "MID"
                reserves_by_pos.setdefault(best, []).append(p)

        # Form arrows (up/down/flat) for field view
        from models.form_utils import compute_player_form
        all_pids = [p.id for p in players if p]
        player_form = compute_player_form(all_pids, league.season_year)

        # Determine which roles are locked in (player's game already started)
        _player_by_id = {p.id: p for p in players if p}
        def _is_pid_locked(pid):
            pl = _player_by_id.get(pid)
            return bool(pl and pl.afl_team and locked_teams and pl.afl_team in locked_teams)

        cap_locked = _is_pid_locked(cap_id) if cap_id else False
        vc_locked = _is_pid_locked(vc_id) if vc_id else False
        locked_emg_count = sum(1 for eid in emergency_ids if _is_pid_locked(eid))
        locked_7s_count = sum(1 for sid in sevens_ids if _is_pid_locked(sid))

        field_data = {
            "zones": zones,
            "flex_data": flex_data,
            "flex_filled": flex_filled,
            "flex_count": flex_count,
            "reserves": reserves,
            "reserves_by_pos": reserves_by_pos,
            "rookies": rookies,
            "cap_id": cap_id,
            "vc_id": vc_id,
            "slot_counts": slot_counts,
            "zone_layouts": zone_layouts,
            "zone_filled": zone_filled,
            "emergency_ids": emergency_ids,
            "emergency_players": emergency_players,
            "sevens_players": sevens_players,
            "injury_list": injury_list,
            "next_lockout_time": next_lockout_time,
            "ltil_entries": ltil_entries,
            "pending_ltil": pending_ltil,
            "ssp_slots": ssp_slots,
            "ssp_enabled": ssp_enabled,
            "ssp_window_active": ssp_window_active,
            "teams_playing": teams_playing,
            "locked_teams": locked_teams,
            "can_remove_ltil": can_remove_ltil,
            "sevens_ids": sevens_ids,
            "sevens_captain_id": sevens_captain_id,
            "sevens_round": sevens_round,
            "sevens_year": sevens_year,
            "sevens_is_plan": sevens_is_plan,
            "has_7s_fixture": has_7s_fixture,
            "sevens_captain_enabled": season_cfg.sevens_captain_enabled if season_cfg else False,
            "age_cutoff": AGE_CUTOFF,
            "player_form": player_form,
            "selected_player_ids": selected_player_ids,
            "cap_locked": cap_locked,
            "vc_locked": vc_locked,
            "locked_emg_count": locked_emg_count,
            "locked_7s_count": locked_7s_count,
        }

    # ── All-time stats for table view ──
    alltime_stats = {}
    if view == "table":
        player_ids = [p.id for p in players]
        if player_ids:
            rows = db.session.query(
                PlayerStat.player_id,
                sa_func.count(PlayerStat.id).label("games"),
                sa_func.sum(PlayerStat.goals).label("goals"),
                sa_func.sum(PlayerStat.disposals).label("disposals"),
                sa_func.sum(PlayerStat.marks).label("marks"),
                sa_func.sum(PlayerStat.tackles).label("tackles"),
                sa_func.avg(PlayerStat.supercoach_score).label("sc_avg"),
            ).filter(
                PlayerStat.player_id.in_(player_ids)
            ).group_by(PlayerStat.player_id).all()
            for r in rows:
                alltime_stats[r.player_id] = {
                    "games": r.games,
                    "goals": int(r.goals or 0),
                    "disposals": int(r.disposals or 0),
                    "marks": int(r.marks or 0),
                    "tackles": int(r.tackles or 0),
                    "sc_avg": round(float(r.sc_avg or 0), 1),
                }

    # ── Trade / draft alerts (owner only) ──
    pending_incoming = 0
    trade_is_open = False
    trade_close_date = None
    next_window_open_at = None
    next_window_label = None
    has_active_draft = False
    active_draft_round = None
    draft_status = None
    draft_scheduled_at = None
    is_commissioner = bool(getattr(current_user, "id", None) and league.commissioner_id == current_user.id)
    if is_owner:
        from models.database import Trade, DraftSession as DS2
        pending_incoming = Trade.query.filter_by(
            league_id=league_id, recipient_team_id=team.id, status="pending"
        ).count()

        season_cfg = SeasonConfig.query.filter_by(
            league_id=league_id, year=league.season_year
        ).first()
        if season_cfg:
            now_utc = datetime.now(timezone.utc)
            # SQLite + SQLAlchemy DateTime without timezone=True returns
            # naive datetimes on read even if we wrote tz-aware. Coerce
            # before comparing against aware `now_utc`.
            def _aware(dt):
                if dt is None:
                    return None
                return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
            mid_close = _aware(season_cfg.mid_trade_window_close)
            mid_open = _aware(season_cfg.mid_trade_window_open)
            off_close = _aware(season_cfg.off_trade_window_close)
            off_open = _aware(season_cfg.off_trade_window_open)
            # A window is OPEN only while now is between its open and close.
            if mid_open and mid_close and mid_open <= now_utc < mid_close:
                trade_is_open = True
                trade_close_date = mid_close
            elif off_open and off_close and off_open <= now_utc < off_close:
                trade_is_open = True
                trade_close_date = off_close
            # When nothing's open, find the soonest FUTURE window to open so the
            # page can show a compact "opens on" badge instead of the full
            # trade-period centre.
            if not trade_is_open:
                upcoming = []
                if mid_open and now_utc < mid_open:
                    upcoming.append((mid_open, "Mid-season"))
                if off_open and now_utc < off_open:
                    upcoming.append((off_open, "Off-season"))
                if upcoming:
                    upcoming.sort(key=lambda x: x[0])
                    next_window_open_at, next_window_label = upcoming[0]

        draft_live = DS2.query.filter_by(
            league_id=league_id, is_mock=False
        ).filter(DS2.status.in_(["in_progress", "paused", "scheduled"])).first()
        if draft_live:
            has_active_draft = True
            active_draft_round = draft_live.current_round
            draft_status = draft_live.status
            draft_scheduled_at = (
                draft_live.scheduled_start.isoformat()
                if draft_live.scheduled_start else None
            )

    # ── Wishlist data (owner only, wishlist view) ──
    wishlist_players = []
    if view == "wishlist" and is_owner:
        from models.database import PlayerWishlist, ScScore
        import os, pandas as pd

        wl_rows = PlayerWishlist.query.filter_by(
            user_id=current_user.id, league_id=league_id
        ).all()
        wl_player_ids = [w.player_id for w in wl_rows]
        wl_player_map = {w.player_id: w for w in wl_rows}

        if wl_player_ids:
            wl_players_db = AflPlayer.query.filter(AflPlayer.id.in_(wl_player_ids)).all()

            # Build rostered map for status
            all_rostered = (
                db.session.query(FantasyRoster.player_id, FantasyTeam.name)
                .join(FantasyTeam, FantasyTeam.id == FantasyRoster.team_id)
                .filter(FantasyTeam.league_id == league_id, FantasyRoster.is_active == True)
                .all()
            )
            rostered_map = {r[0]: r[1] for r in all_rostered}

            # Rolling averages for trend
            from blueprints.leagues import _compute_rolling_averages
            rolling = _compute_rolling_averages()

            for p in wl_players_db:
                sc_display = p.sc_avg or p.sc_avg_prev
                pr = rolling.get(p.name, {})
                l3 = pr.get("l3")
                trend_val = round(sc_display - l3, 1) if l3 and sc_display else 0
                wishlist_players.append({
                    "player": p,
                    "sc_avg": round(sc_display, 1) if sc_display else None,
                    "l3": l3,
                    "trend": trend_val,
                    "games": p.games_played or p.career_games or 0,
                    "owner": rostered_map.get(p.id),
                    "added_at": wl_player_map[p.id].added_at,
                })
            wishlist_players.sort(key=lambda x: x["sc_avg"] or 0, reverse=True)

    # ── JSON API mode for React SPA ──
    if request.args.get("format") == "json":
        def _serialize_player(p):
            return {
                "id": p.id, "name": p.name, "position": p.position or "",
                "afl_team": p.afl_team or "", "age": p.age or 0,
                "sc_avg": p.sc_avg or 0, "games_played": p.games_played or 0,
                "career_games": p.career_games or 0, "rating": p.rating,
                "injury_type": p.injury_type, "injury_return": p.injury_return,
                "injury_severity": p.injury_severity,
                # Off the AFL lists but still on this one: he cannot score.
                "is_former": p.is_former,
                "position_expected": bool(p.position_expected),
            }

        def _serialize_roster(r):
            return {
                "player_id": r.player_id, "is_captain": r.is_captain,
                "is_vice_captain": r.is_vice_captain, "is_emergency": r.is_emergency,
                "is_benched": r.is_benched, "position_code": r.position_code,
                "acquired_via": r.acquired_via,
            }

        def _serialize_field_data(fd):
            if not fd:
                return None
            zones_json = {}
            for code, plist in fd.get("zones", {}).items():
                zones_json[code] = [_serialize_player(p) if p else None for p in plist]
            flex_json = []
            for slot in fd.get("flex_data", []):
                p = slot.get("player")
                flex_json.append({"player": _serialize_player(p) if p else None})
            return {
                "zones": zones_json,
                "flex_data": flex_json,
                "flex_count": fd.get("flex_count", 0),
                "cap_id": fd.get("cap_id"),
                "vc_id": fd.get("vc_id"),
                "reserves": [_serialize_player(p) for p in fd.get("reserves", [])],
                "reserves_by_pos": {pos: [_serialize_player(p) for p in plist] for pos, plist in fd.get("reserves_by_pos", {}).items()},
                "rookies": [_serialize_player(p) for p in fd.get("rookies", [])],
                "emergency_players": [_serialize_player(p) for p in fd.get("emergency_players", [])],
                "emergency_ids": list(fd.get("emergency_ids", [])),
                "sevens_players": [_serialize_player(p) for p in fd.get("sevens_players", [])],
                "sevens_round": fd.get("sevens_round"),
                "sevens_year": fd.get("sevens_year"),
                "sevens_is_plan": bool(fd.get("sevens_is_plan")),
                "sevens_ids": list(fd.get("sevens_ids", [])),
                "sevens_captain_id": fd.get("sevens_captain_id"),
                "sevens_captain_enabled": fd.get("sevens_captain_enabled", False),
                "has_7s_fixture": fd.get("has_7s_fixture", False),
                "injury_list": [_serialize_player(p) for p in fd.get("injury_list", [])],
                "ltil_entries": [{"player_id": lt.player_id, "player_name": lt.player.name if lt.player else "?"} for lt in fd.get("ltil_entries", [])],
                "pending_ltil_count": len(fd.get("pending_ltil", [])),
                "ssp_slots": fd.get("ssp_slots", 1),
                "ssp_enabled": fd.get("ssp_enabled", True),
                "locked_teams": list(fd.get("locked_teams", set())),
                "teams_playing": list(fd.get("teams_playing", set())),
                "selected_player_ids": list(fd.get("selected_player_ids", set())),
                "next_lockout_time": fd.get("next_lockout_time"),
                "slot_counts": fd.get("slot_counts", {}),
                "zone_layouts": fd.get("zone_layouts", {}),
                "player_form": fd.get("player_form", {}),
                "cap_locked": fd.get("cap_locked", False),
                "vc_locked": fd.get("vc_locked", False),
                "pending_ltil": [{
                    "player_id": lt.player_id,
                    "player_name": lt.player.name if lt.player else "?",
                    "player": _serialize_player(lt.player) if lt.player else None,
                } for lt in fd.get("pending_ltil", [])],
                "ssp_window_active": fd.get("ssp_window_active", False),
                "can_remove_ltil": fd.get("can_remove_ltil", False),
                "ltil_full": [{
                    "id": lt.id,
                    "player_id": lt.player_id,
                    "player_name": lt.player.name if lt.player else "?",
                    "player_position": lt.player.position if lt.player else "",
                    "player_sc_avg": lt.player.sc_avg if lt.player else 0,
                    # Full player so the sidebar can render a real card, not a stub.
                    "player": _serialize_player(lt.player) if lt.player else None,
                    "replacement_name": lt.replacement_player.name if lt.replacement_player else None,
                } for lt in fd.get("ltil_entries", [])],
            }

        # Roster-size accounting for the "too many players" indicator.
        # Approved LTIL players don't count against squad size — they
        # free up a slot for an SSP replacement. Pending LTIL still
        # count (commissioner hasn't approved). This is the canonical
        # rule used by trade_manager + delist enforcement.
        approved_ltil_ids = {
            lt.player_id for lt in LongTermInjury.query.filter_by(
                team_id=team_id, removed_at=None, year=league.season_year, status="approved"
            ).all()
        }
        squad_size = league.squad_size or 0
        # Unique active player ids (FantasyRoster has is_active filter
        # in the query upstream; players list mirrors that).
        active_player_ids = {p.id for p in players if p and p.id not in approved_ltil_ids}
        active_count = len(active_player_ids)
        over_squad = squad_size > 0 and active_count > squad_size
        squad_excess = max(0, active_count - squad_size)
        under_squad = squad_size > 0 and active_count < squad_size
        squad_shortfall = max(0, squad_size - active_count)

        # ── Positional eligibility check ──
        # A roster is "ineligible" if it cannot field the on-field
        # lineup required by the league's position config. Greedy
        # bipartite assignment: single-position players claim their
        # one slot first, then dual-position players fill remaining
        # gaps. Any unfilled on-field slot ⇒ ineligible. FLEX is
        # NOT required (it's a bench slot), so it doesn't gate.
        position_slots = LeaguePositionSlot.query.filter_by(league_id=league_id).all()
        required_by_pos = {ps.position_code: ps.count for ps in position_slots if not ps.is_bench}
        if not required_by_pos:
            required_by_pos = config.POSITIONS.copy()

        # Build (player, [positions]) for every active (non-LTIL) player.
        elig_players = []
        for p in players:
            if not p or p.id in approved_ltil_ids:
                continue
            parts = [pp for pp in (p.position or "MID").split("/") if pp in required_by_pos]
            if not parts:
                continue
            elig_players.append((p.id, parts))

        # Single-position players first, then dual+ (most-flexible last).
        elig_players.sort(key=lambda t: len(t[1]))
        remaining = dict(required_by_pos)  # pos → unfilled count
        for _pid, parts in elig_players:
            # Pick the scarcest position this player can fill that
            # still has capacity. Scarcity = remaining/required ratio
            # — lower = scarcer.
            best = None
            best_score = None
            for pos in parts:
                if remaining.get(pos, 0) > 0:
                    score = remaining[pos] / max(required_by_pos[pos], 1)
                    if best is None or score < best_score:
                        best = pos
                        best_score = score
            if best is not None:
                remaining[best] -= 1

        eligibility_shortages = [
            {"pos": pos, "short_by": short}
            for pos, short in remaining.items() if short > 0
        ]
        ineligible_roster = len(eligibility_shortages) > 0

        return jsonify({
            "league": {"id": league.id, "name": league.name, "season_year": league.season_year},
            "team": {"id": team.id, "name": team.name, "logo_url": team.logo_url,
                     "owner": team.owner.display_name if team.owner else "?"},
            "players": [_serialize_player(p) for p in players],
            "roster": [_serialize_roster(r) for r in roster],
            "is_owner": is_owner,
            "view": view,
            "captain_scoring_enabled": (
                season_cfg.captain_scoring_enabled
                if season_cfg and season_cfg.captain_scoring_enabled is not None else True
            ),
            "field_data": _serialize_field_data(field_data) if field_data else None,
            "alltime_stats": {str(k): v for k, v in alltime_stats.items()},
            "team_logos": TEAM_LOGOS,
            "squad_size": squad_size,
            "active_count": active_count,
            "approved_ltil_count": len(approved_ltil_ids),
            "over_squad": over_squad,
            "squad_excess": squad_excess,
            "under_squad": under_squad,
            "squad_shortfall": squad_shortfall,
            "ineligible_roster": ineligible_roster,
            "eligibility_shortages": eligibility_shortages,
            "delist_is_open": delist_is_open,
            "delist_period": {"closes_at": delist_period.closes_at.isoformat() if delist_period and delist_period.closes_at else None} if delist_period else None,
            "team_delist_count": team_delist_count,
            "min_delists": min_delists,
            "delist_remaining": delist_remaining,
            "delist_target_size": delist_target_size,
            "max_delists": (delist_period.max_delists if delist_period and delist_period.max_delists is not None else None),
            "delisted_player_ids": list(delisted_player_ids),
            "pending_incoming": pending_incoming,
            "trade_is_open": trade_is_open,
            "trade_close_date": trade_close_date.isoformat() if trade_close_date else None,
            "next_window_open_at": next_window_open_at.isoformat() if next_window_open_at else None,
            "next_window_label": next_window_label,
            "has_active_draft": has_active_draft,
            "active_draft_round": active_draft_round,
            "draft_status": draft_status,
            "draft_scheduled_at": draft_scheduled_at,
            "is_commissioner": is_commissioner,
            "next_delist_info": next_delist_info,
            "selected_player_ids": list(selected_player_ids),
            "emergency_ids_all": emergency_ids_all,
            "sevens_ids_all": sevens_ids_all,
            "wishlist_players": [
                {
                    "player": {
                        "id": wp["player"].id,
                        "name": wp["player"].name,
                        "position": wp["player"].position or "",
                        "afl_team": wp["player"].afl_team or "",
                        "age": wp["player"].age or 0,
                    },
                    "sc_avg": wp["sc_avg"] or 0,
                    "trend": wp["trend"],
                    "games": wp["games"],
                    "owner": wp["owner"],
                }
                for wp in wishlist_players
            ] if view == "wishlist" else [],
        })

    return render_template("team/squad.html",
                           league=league,
                           team=team,
                           players=players,
                           roster=roster,
                           is_owner=is_owner,
                           view=view,
                           field_data=field_data,
                           alltime_stats=alltime_stats,
                           TEAM_LOGOS=TEAM_LOGOS,
                           delist_is_open=delist_is_open,
                           delist_period=delist_period,
                           team_delist_count=team_delist_count,
                           min_delists=min_delists,
                           delisted_player_ids=delisted_player_ids,
                           pending_incoming=pending_incoming,
                           trade_is_open=trade_is_open,
                           trade_close_date=trade_close_date,
                           has_active_draft=has_active_draft,
                           active_draft_round=active_draft_round,
                           next_delist_info=next_delist_info,
                           wishlist_players=wishlist_players,
                           selected_player_ids=selected_player_ids,
                           emergency_ids_all=emergency_ids_all,
                           sevens_ids_all=sevens_ids_all)


@team_bp.route("/<int:league_id>/team/<int:team_id>/lineup/<int:afl_round>", methods=["GET", "POST"])
@login_required
def lineup(league_id, team_id, afl_round):
    league = db.session.get(League, league_id)
    team = db.session.get(FantasyTeam, team_id)
    if not league or not team or team.league_id != league_id:
        flash("Team not found.", "warning")
        return redirect(url_for("leagues.dashboard", league_id=league_id))

    is_owner = team.owner_id == current_user.id
    year = league.season_year

    if request.method == "POST" and is_owner:
        action = request.form.get("action")

        if action == "auto_fill":
            _, error = auto_fill_lineup(team_id, afl_round, year, league_id)
            if error:
                flash(error, "danger")
            else:
                flash("Lineup auto-filled!", "success")
            return redirect(url_for("team.lineup", league_id=league_id,
                                    team_id=team_id, afl_round=afl_round))

        elif action == "save":
            # Parse slot data from form
            player_ids = request.form.getlist("player_id")
            position_codes = request.form.getlist("position_code")
            captain_id = request.form.get("captain_id", type=int)
            vc_id = request.form.get("vc_id", type=int)
            emergency_ids = request.form.getlist("emergency_id")

            slot_data = []
            for pid, pos in zip(player_ids, position_codes):
                pid = int(pid)
                slot_data.append({
                    "player_id": pid,
                    "position_code": pos,
                    "is_captain": pid == captain_id,
                    "is_vice_captain": pid == vc_id,
                    "is_emergency": str(pid) in emergency_ids,
                })

            _, error = set_lineup(team_id, afl_round, year, slot_data, league_id)
            if error:
                flash(error, "danger")
            else:
                flash("Lineup saved!", "success")
            return redirect(url_for("team.lineup", league_id=league_id,
                                    team_id=team_id, afl_round=afl_round))

        elif action == "lock":
            lock_lineup(team_id, afl_round, year)
            flash("Lineup locked.", "info")
            return redirect(url_for("team.lineup", league_id=league_id,
                                    team_id=team_id, afl_round=afl_round))

    lineup_data = get_lineup_with_slots(team_id, afl_round, year)
    bye_players = get_bye_players(team_id, afl_round, year)

    # Get full roster for bench options
    roster = FantasyRoster.query.filter_by(team_id=team_id, is_active=True).all()
    all_players = [r.player for r in roster]

    # Get position slots config
    from models.database import LeaguePositionSlot, AflGame
    position_slots = LeaguePositionSlot.query.filter_by(league_id=league_id).all()

    # Get locked player IDs for rolling lockout display. Only a round this team
    # is actually playing for can lock anything -- see team_round_is_consequential.
    from models.live_sync import get_locked_player_ids, get_game_statuses
    from models.season_manager import team_round_is_consequential
    lockout_in_force = team_round_is_consequential(team_id, afl_round, year)
    locked_player_ids = get_locked_player_ids(afl_round, year) if lockout_in_force else set()
    afl_games = get_game_statuses(afl_round, year)

    # Build player→game start time lookup for "Locks at X" display
    player_lock_times = {}
    games_by_team = {}
    for g in afl_games:
        games_by_team[g["home_team"]] = g
        games_by_team[g["away_team"]] = g
    if lockout_in_force:
        for p in all_players:
            game = games_by_team.get(p.afl_team)
            if game:
                if game["status"] in ("live", "complete"):
                    player_lock_times[p.id] = "Locked"
                elif game.get("scheduled_start"):
                    player_lock_times[p.id] = f"Locks at {game['scheduled_start'][11:16]}"

    # ── JSON API mode for React SPA ──
    if request.args.get("format") == "json":
        def _get(obj, key, default=None):
            if isinstance(obj, dict):
                return obj.get(key, default)
            return getattr(obj, key, default)

        def _ser_slot(s):
            pid = _get(s, "player_id")
            return {
                "player_id": pid,
                "player_name": _get(s, "player_name") or (_get(s, "player").name if _get(s, "player") else None),
                "position_code": _get(s, "position_code"),
                "is_captain": bool(_get(s, "is_captain", False)),
                "is_vice_captain": bool(_get(s, "is_vice_captain", False)),
            }

        def _ser_player(p):
            return {
                "id": p.id,
                "name": p.name,
                "position": p.position or "",
                "sc_avg": p.sc_avg or 0,
                "afl_team": p.afl_team or "",
            }

        return jsonify({
            "team": {"id": team.id, "name": team.name, "logo_url": team.logo_url},
            "afl_round": afl_round,
            "max_round": config.SC_ROUNDS,
            "is_owner": is_owner,
            "lineup": {
                "is_locked": bool(_get(lineup_data, "is_locked", False)),
                "slots": [_ser_slot(s) for s in (_get(lineup_data, "slots", []) or [])],
            },
            "bye_players": [{"name": p.name, "afl_team": p.afl_team or ""} for p in (bye_players or [])],
            "all_players": [_ser_player(p) for p in all_players],
            "position_slots": [{"position_code": ps.position_code, "count": ps.count, "is_bench": bool(getattr(ps, "is_bench", False))} for ps in position_slots],
            "locked_player_ids": list(locked_player_ids),
            "player_lock_times": {str(k): v for k, v in player_lock_times.items()},
        })

    return render_template("team/lineup.html",
                           league=league,
                           team=team,
                           afl_round=afl_round,
                           lineup=lineup_data,
                           bye_players=bye_players,
                           all_players=all_players,
                           position_slots=position_slots,
                           is_owner=is_owner,
                           locked_player_ids=locked_player_ids,
                           player_lock_times=player_lock_times,
                           max_round=config.SC_ROUNDS)


@team_bp.route("/<int:league_id>/team/<int:team_id>/stats")
@login_required
def team_stats(league_id, team_id):
    league = db.session.get(League, league_id)
    team = db.session.get(FantasyTeam, team_id)
    if not league or not team or team.league_id != league_id:
        flash("Team not found.", "warning")
        return redirect(url_for("leagues.dashboard", league_id=league_id))

    roster = FantasyRoster.query.filter_by(team_id=team_id, is_active=True).all()
    players = [r.player for r in roster]
    players.sort(key=lambda p: p.sc_avg or 0, reverse=True)

    # Basic stats
    total_sc = sum(p.sc_avg or 0 for p in players)
    avg_age = sum(p.age or 0 for p in players) / max(len(players), 1)
    position_counts = {}
    for p in players:
        for pos in (p.position or "MID").split("/"):
            position_counts[pos] = position_counts.get(pos, 0) + 1

    if request.args.get("format") == "json":
        return jsonify({
            "league": {"id": league.id, "name": league.name},
            "team": {"id": team.id, "name": team.name, "logo_url": team.logo_url},
            "players": [
                {
                    "id": p.id,
                    "name": p.name,
                    "position": p.position or "",
                    "afl_team": p.afl_team or "",
                    "age": p.age or None,
                    "sc_avg": p.sc_avg or 0,
                    "sc_avg_prev": p.sc_avg_prev or None,
                    "career_games": p.career_games or 0,
                    "games_played": p.games_played or 0,
                    "draft_score": getattr(p, "draft_score", None),
                    "rating": p.rating,
                    "potential": p.potential,
                    "keeper_value": p.keeper_value,
                    "height_cm": p.height_cm,
                    "cba_pct": p.cba_pct,
                    "cba_trend": p.cba_trend,
                    "kick_in_pct": p.kick_in_pct,
                    "injury_severity": p.injury_severity,
                }
                for p in players
            ],
            "total_sc": round(total_sc, 1),
            "avg_age": round(avg_age, 1),
            "position_counts": position_counts,
        })

    return render_template("team/stats.html",
                           league=league,
                           team=team,
                           players=players,
                           total_sc=round(total_sc, 1),
                           avg_age=round(avg_age, 1),
                           position_counts=position_counts)


@team_bp.route("/<int:league_id>/team/<int:team_id>/player/<int:player_id>/usage")
@login_required
def player_team_usage(league_id, team_id, player_id):
    """How this team has deployed a player this season (JSON only)."""
    league = db.session.get(League, league_id)
    team = db.session.get(FantasyTeam, team_id)
    if not league or not team or team.league_id != league_id:
        return jsonify({"error": "Team not found"}), 404
    from models.player_usage import compute_player_team_usage, compute_career_history
    data = compute_player_team_usage(league_id, team_id, player_id, league.season_year)
    data["career"] = compute_career_history(player_id).get("history", [])
    return jsonify(data)


@team_bp.route("/<int:league_id>/team/<int:team_id>/player/<int:player_id>/similar")
@login_required
def player_similar(league_id, team_id, player_id):
    """'Plays like' nearest players (JSON only)."""
    from models.player_usage import compute_similar_players
    return jsonify(compute_similar_players(player_id))


@team_bp.route("/<int:league_id>/team/<int:team_id>/player/<int:player_id>/scoring")
@login_required
def player_scoring(league_id, team_id, player_id):
    """Per-game SuperCoach distribution + derived scoring metrics (JSON only)."""
    player = db.session.get(AflPlayer, player_id)
    if not player:
        return jsonify({"error": "Player not found"}), 404
    from scrapers.stats_loader import compute_scoring_profile, compute_stat_fingerprint
    out = compute_scoring_profile(player.name)
    if out.get("has_data"):
        out["fingerprint"] = compute_stat_fingerprint(player.name)
    return jsonify(out)


@team_bp.route("/<int:league_id>/team/<int:team_id>/player/<int:player_id>/projection")
@login_required
def player_projection(league_id, team_id, player_id):
    """Next-round + next-season SC projections (JSON only)."""
    player = db.session.get(AflPlayer, player_id)
    if not player:
        return jsonify({"error": "Player not found"}), 404
    from scrapers.stats_loader import compute_player_projection
    return jsonify(compute_player_projection(player.name, player.age))


@team_bp.route("/<int:league_id>/team/<int:team_id>/player/<int:player_id>/splits")
@login_required
def player_splits(league_id, team_id, player_id):
    """SC by opponent & venue (best/worst matchups & stadiums) — JSON only."""
    player = db.session.get(AflPlayer, player_id)
    if not player:
        return jsonify({"error": "Player not found"}), 404
    from scrapers.stats_loader import compute_player_splits
    return jsonify(compute_player_splits(player.name))


@team_bp.route("/<int:league_id>/team/<int:team_id>/player/<int:player_id>/benchmarks")
@login_required
def player_benchmarks(league_id, team_id, player_id):
    """Percentile rank vs position cohort (JSON only)."""
    from models.player_usage import compute_player_benchmarks
    return jsonify(compute_player_benchmarks(player_id))


@team_bp.route("/<int:league_id>/team/<int:team_id>/compare")
@login_required
def player_compare(league_id, team_id):
    """Side-by-side comparison bundle for up to 4 players (?ids=1,2,3)."""
    league = db.session.get(League, league_id)
    if not league:
        return jsonify({"error": "League not found"}), 404
    pids = [int(x) for x in request.args.get("ids", "").split(",") if x.strip().isdigit()][:4]
    from models.player_usage import compute_player_compare
    out = [compute_player_compare(league_id, team_id, pid, league.season_year) for pid in pids]
    return jsonify({"players": [o for o in out if o]})


@team_bp.route("/<int:league_id>/team/<int:team_id>/squad-intel")
@login_required
def squad_intel(league_id, team_id):
    """Batched Squad Intelligence payload (cached). JSON only."""
    league = db.session.get(League, league_id)
    team = db.session.get(FantasyTeam, team_id)
    if not league or not team or team.league_id != league_id:
        return jsonify({"error": "Team not found"}), 404
    year = league.season_year
    from models.team_ai_summary import get_cached_analytics, cache_analytics
    if request.args.get("rebuild") != "1":
        cached = get_cached_analytics(team_id, year, "squad_intel")
        if cached:
            return jsonify(cached)
    from models.squad_intel import compute_squad_intel
    data = compute_squad_intel(league_id, team_id, year)
    try:
        cache_analytics(team_id, year, "squad_intel", data)
    except Exception:
        pass
    return jsonify(data)


@team_bp.route("/<int:league_id>/team/<int:team_id>/dynasty")
@login_required
def dynasty(league_id, team_id):
    """Dynasty window: projected squad output over coming seasons (JSON only)."""
    league = db.session.get(League, league_id)
    if not league:
        return jsonify({"error": "League not found"}), 404
    from models.squad_intel import compute_dynasty_window, compute_keeper_board, compute_squad_intel
    year = league.season_year
    data = compute_dynasty_window(league_id, team_id, year)
    # Attach the keep/trade board from cached squad-intel (no recompute when warm)
    try:
        from models.team_ai_summary import get_cached_analytics
        intel = get_cached_analytics(team_id, year, "squad_intel") or compute_squad_intel(league_id, team_id, year)
        if intel.get("has_data"):
            data["keeper_board"] = compute_keeper_board(intel["players"])
    except Exception:
        pass
    return jsonify(data)


@team_bp.route("/<int:league_id>/team/<int:team_id>/deck")
@login_required
def deck(league_id, team_id):
    """Command Deck feed: style universe + season outlook + squad DNA (JSON only)."""
    league = db.session.get(League, league_id)
    if not league:
        return jsonify({"error": "League not found"}), 404
    from models.deep_intel import compute_deck
    return jsonify(compute_deck(league_id, team_id, league.season_year))


@team_bp.route("/<int:league_id>/team/<int:team_id>/this-round")
@login_required
def this_round(league_id, team_id):
    """This-round matchup read: opponent, projected score + win prob, per-starter
    projection / risk flags / matchup split (JSON only)."""
    league = db.session.get(League, league_id)
    if not league:
        return jsonify({"error": "League not found"}), 404
    from models.squad_intel import compute_this_round
    return jsonify(compute_this_round(league_id, team_id, league.season_year))


@team_bp.route("/<int:league_id>/team/<int:team_id>/predictions")
@login_required
def predictions(league_id, team_id):
    """Monte-Carlo round projection + win probability (JSON only). ?opp=<team_id>."""
    league = db.session.get(League, league_id)
    if not league:
        return jsonify({"error": "League not found"}), 404
    opp = request.args.get("opp")
    opp_id = int(opp) if opp and opp.isdigit() else None
    from models.squad_intel import compute_predictions
    return jsonify(compute_predictions(league_id, team_id, opp_id, league.season_year))


@team_bp.route("/<int:league_id>/team/<int:team_id>/records")
@login_required
def team_records(league_id, team_id):
    """Team + player records (JSON only)."""
    league = db.session.get(League, league_id)
    if not league:
        return jsonify({"error": "League not found"}), 404
    from models.squad_intel import compute_team_records
    return jsonify(compute_team_records(league_id, team_id, league.season_year))


@team_bp.route("/<int:league_id>/team/<int:team_id>/league-compare")
@login_required
def league_compare(league_id, team_id):
    """How every team in the league stacks up (JSON only)."""
    league = db.session.get(League, league_id)
    if not league:
        return jsonify({"error": "League not found"}), 404
    from models.squad_intel import compute_league_comparison
    return jsonify(compute_league_comparison(league_id, team_id))


@team_bp.route("/<int:league_id>/team/<int:team_id>/draft-roi")
@login_required
def draft_roi(league_id, team_id):
    """Draft-value ROI scatter data (JSON only)."""
    from models.player_usage import compute_draft_roi
    return jsonify(compute_draft_roi(league_id, team_id))


@team_bp.route("/<int:league_id>/squad-health")
@login_required
def squad_health(league_id):
    """Squad Health composite + league rank for every team (JSON only)."""
    league = db.session.get(League, league_id)
    if not league:
        return jsonify({"error": "League not found"}), 404
    from models.team_analytics import compute_league_squad_health
    return jsonify(compute_league_squad_health(league_id))


@team_bp.route("/<int:league_id>/draft-weights", methods=["GET", "POST"])
@login_required
def draft_weights(league_id):
    league = db.session.get(League, league_id)
    if not league:
        flash("League not found.", "warning")
        return redirect(url_for("leagues.league_list"))

    team = FantasyTeam.query.filter_by(league_id=league_id, owner_id=current_user.id).first()
    if not team:
        flash("You don't have a team in this league.", "warning")
        return redirect(url_for("leagues.dashboard", league_id=league_id))

    weight_keys = ["sc_average", "age_factor", "positional_scarcity", "trajectory", "durability", "rating_potential"]

    if request.method == "POST":
        weights = {}
        for k in weight_keys:
            val = request.form.get(f"weight_{k}", type=float)
            if val is not None:
                weights[k] = val
        if weights:
            total = sum(weights.values())
            if total > 0 and abs(total - 1.0) > 0.01:
                for k in weights:
                    weights[k] = round(weights[k] / total, 4)
                flash("Weights normalised to sum to 1.0.", "info")

            uw = UserDraftWeights.query.filter_by(user_id=current_user.id, league_id=league_id).first()
            if not uw:
                uw = UserDraftWeights(user_id=current_user.id, league_id=league_id)
                db.session.add(uw)
            for k, v in weights.items():
                setattr(uw, k, v)
            db.session.commit()
            flash("Draft ranking weights saved.", "success")
        return redirect(url_for("team.draft_weights", league_id=league_id))

    # Load current weights: UserDraftWeights → LeagueDraftWeights → config.DRAFT_WEIGHTS
    uw = UserDraftWeights.query.filter_by(user_id=current_user.id, league_id=league_id).first()
    if uw:
        current_weights = uw.to_dict()
    else:
        lw = LeagueDraftWeights.query.filter_by(league_id=league_id).first()
        current_weights = lw.to_dict() if lw else dict(config.DRAFT_WEIGHTS)

    return render_template("team/draft_weights.html",
                           league=league,
                           team=team,
                           weights=current_weights,
                           weight_keys=weight_keys)


def _injury_return_display(player):
    """Build a friendly round-based injury return string for the modal."""
    if not player.injury_severity:
        return None
    from scrapers.afl_injuries import friendly_return_text
    from scrapers.squiggle import get_current_round
    current_round = get_current_round(config.CURRENT_YEAR)
    return friendly_return_text(player.injury_return, current_round)


# ── Lineup AJAX helpers ──────────────────────────────────────────────


def _active_afl_round(year):
    """The AFL round the rolling lockout is currently being judged against."""
    from scrapers.squiggle import get_current_round

    active_round = get_current_round(year)
    if active_round is not None:
        return active_round

    # Fallback: check DB for any round with live/complete games
    latest_game = (
        AflGame.query
        .filter_by(year=year)
        .filter(AflGame.status.in_(["live", "complete"]))
        .order_by(AflGame.afl_round.desc())
        .first()
    )
    return latest_game.afl_round if latest_game else None


def _check_player_locked(player_id, year, team, comp="main"):
    """Return True if the player's AFL game has started (rolling lockout).

    Only a match that counts can lock anything. If `team` has no fixture left
    in the round -- out of the finals, on a bye, or the league season already
    done -- an AFL bounce decides nothing for them and their side stays open,
    even through September while the AFL plays on. `comp` picks which
    competition asks the question: the main side or the Reserve 7s, each of
    which runs its own ladder and finals.

    Uses both DB game status AND scheduled_start time as fallback,
    so lockout works even if game status hasn't been synced yet.
    """
    from datetime import datetime
    from models.season_manager import (
        team_round_is_consequential, team_7s_round_is_consequential,
    )

    player = db.session.get(AflPlayer, player_id)
    if not player or not player.afl_team:
        return False

    active_round = _active_afl_round(year)
    if active_round is None:
        return False

    consequential = (
        team_7s_round_is_consequential if comp == "7s"
        else team_round_is_consequential
    )
    if not consequential(team.id if team else None, active_round, year):
        return False

    # Check if player's team has a game this round that has started
    game = AflGame.query.filter(
        AflGame.year == year,
        AflGame.afl_round == active_round,
        db.or_(
            AflGame.home_team == player.afl_team,
            AflGame.away_team == player.afl_team,
        ),
    ).first()

    if not game:
        return False

    # Lock if game status is live/complete
    if game.status in ("live", "complete"):
        return True

    # Fallback: lock if scheduled_start has passed (even if status not updated yet)
    # scheduled_start is stored in Melbourne local time
    if game.scheduled_start and game.scheduled_start <= datetime.now():
        return True

    return False


def _get_roster_entry(player_id, team, user):
    """Validate ownership and return the FantasyRoster entry or (None, error_response)."""
    if team.owner_id != user.id:
        return None, (jsonify({"error": "Not your team"}), 403)
    entry = FantasyRoster.query.filter_by(
        team_id=team.id, player_id=player_id, is_active=True
    ).first()
    if not entry:
        return None, (jsonify({"error": "Player not on roster"}), 404)
    return entry, None


@team_bp.route("/<int:league_id>/team/<int:team_id>/api/set-captain", methods=["POST"])
@login_required
def api_set_captain(league_id, team_id):
    league = db.session.get(League, league_id)
    team = db.session.get(FantasyTeam, team_id)
    if not league or not team or team.league_id != league_id:
        return jsonify({"error": "Team not found"}), 404

    data = request.get_json(silent=True) or {}
    player_id = data.get("player_id")
    if not player_id:
        return jsonify({"error": "Missing player_id"}), 400

    entry, err = _get_roster_entry(player_id, team, current_user)
    if err:
        return err

    if _check_player_locked(player_id, league.season_year, team):
        return jsonify({"error": "Player is locked (game started)"}), 409

    # If current captain is locked, can't change captain at all
    current_cap = FantasyRoster.query.filter_by(
        team_id=team_id, is_active=True, is_captain=True
    ).first()
    if current_cap and current_cap.player_id != player_id and _check_player_locked(current_cap.player_id, league.season_year, team):
        return jsonify({"error": "Captain is locked (game started)"}), 409

    # Only on-field/flex players can be captain
    if entry.is_benched:
        return jsonify({"error": "Only on-field players can be captain"}), 409

    # Clear old captain on this team
    if current_cap:
        current_cap.is_captain = False
    entry.is_captain = True
    # Can't be both captain and VC
    entry.is_vice_captain = False
    db.session.commit()
    _refresh_snapshot_if_live(league)
    return jsonify({"ok": True, "captain_id": player_id})


@team_bp.route("/<int:league_id>/team/<int:team_id>/api/set-vc", methods=["POST"])
@login_required
def api_set_vc(league_id, team_id):
    league = db.session.get(League, league_id)
    team = db.session.get(FantasyTeam, team_id)
    if not league or not team or team.league_id != league_id:
        return jsonify({"error": "Team not found"}), 404

    data = request.get_json(silent=True) or {}
    player_id = data.get("player_id")
    if not player_id:
        return jsonify({"error": "Missing player_id"}), 400

    entry, err = _get_roster_entry(player_id, team, current_user)
    if err:
        return err

    if _check_player_locked(player_id, league.season_year, team):
        return jsonify({"error": "Player is locked (game started)"}), 409

    # If current VC is locked, can't change VC at all
    current_vc = FantasyRoster.query.filter_by(
        team_id=team_id, is_active=True, is_vice_captain=True
    ).first()
    if current_vc and current_vc.player_id != player_id and _check_player_locked(current_vc.player_id, league.season_year, team):
        return jsonify({"error": "Vice Captain is locked (game started)"}), 409

    # Only on-field/flex players can be vice-captain
    if entry.is_benched:
        return jsonify({"error": "Only on-field players can be vice-captain"}), 409

    # Clear old VC on this team
    if current_vc:
        current_vc.is_vice_captain = False
    entry.is_vice_captain = True
    # Can't be both captain and VC
    entry.is_captain = False
    db.session.commit()
    _refresh_snapshot_if_live(league)
    return jsonify({"ok": True, "vc_id": player_id})


@team_bp.route("/<int:league_id>/team/<int:team_id>/api/set-position", methods=["POST"])
@login_required
def api_set_position(league_id, team_id):
    league = db.session.get(League, league_id)
    team = db.session.get(FantasyTeam, team_id)
    if not league or not team or team.league_id != league_id:
        return jsonify({"error": "Team not found"}), 404

    data = request.get_json(silent=True) or {}
    player_id = data.get("player_id")
    position_code = data.get("position_code")
    if not player_id:
        return jsonify({"error": "Missing player_id"}), 400

    entry, err = _get_roster_entry(player_id, team, current_user)
    if err:
        return err

    if _check_player_locked(player_id, league.season_year, team):
        return jsonify({"error": "Player is locked (game started)"}), 409

    valid_codes = ("DEF", "MID", "FWD", "RUC", "FLEX")
    if position_code and position_code not in valid_codes:
        return jsonify({"error": "Invalid position_code"}), 400

    # Validate slot count if moving to field or bench
    if position_code:
        slot_counts = {}
        for ps in LeaguePositionSlot.query.filter_by(league_id=league_id):
            if not ps.is_bench:
                slot_counts[ps.position_code] = ps.count
        if not slot_counts:
            slot_counts = config.POSITIONS.copy()

        max_slots = slot_counts.get(position_code, 0)
        current_count = FantasyRoster.query.filter_by(
            team_id=team_id, is_active=True, position_code=position_code, is_benched=False
        ).count()
        # Don't count the player themselves if already in that position
        if entry.position_code == position_code and not entry.is_benched:
            current_count -= 1
        if current_count >= max_slots:
            return jsonify({"error": f"{position_code} slots full ({max_slots})"}), 409

        entry.position_code = position_code
        entry.is_benched = False
        # Player on field/bench cannot be emergency
        entry.is_emergency = False
    else:
        # Move to reserves
        entry.position_code = None
        entry.is_benched = True
        # Clear captain/VC when moving off field
        entry.is_captain = False
        entry.is_vice_captain = False

    db.session.commit()
    return jsonify({"ok": True})


@team_bp.route("/<int:league_id>/team/<int:team_id>/api/swap", methods=["POST"])
@login_required
def api_swap(league_id, team_id):
    """Swap two players' positions (field↔bench, field↔reserve, bench↔reserve)."""
    league = db.session.get(League, league_id)
    team = db.session.get(FantasyTeam, team_id)
    if not league or not team or team.league_id != league_id:
        return jsonify({"error": "Team not found"}), 404

    data = request.get_json(silent=True) or {}
    pid1 = data.get("player_id_1")
    pid2 = data.get("player_id_2")
    if not pid1 or not pid2:
        return jsonify({"error": "Missing player IDs"}), 400
    if pid1 == pid2:
        return jsonify({"error": "Cannot swap a player with themselves"}), 400

    entry1, err = _get_roster_entry(pid1, team, current_user)
    if err:
        return err
    entry2, err = _get_roster_entry(pid2, team, current_user)
    if err:
        return err

    # Rolling lockout — block swap if either player's game has started
    if _check_player_locked(pid1, league.season_year, team):
        return jsonify({"error": f"{entry1.player.name} is locked (game started)"}), 409
    if _check_player_locked(pid2, league.season_year, team):
        return jsonify({"error": f"{entry2.player.name} is locked (game started)"}), 409

    # Validate position eligibility before swapping
    p1 = entry1.player
    p2 = entry2.player
    p1_positions = (p1.position or "MID").split("/")
    p2_positions = (p2.position or "MID").split("/")

    def _check_slot_eligibility(player_positions, target_code, target_benched, player_name):
        """Position eligibility only applies to on-field slots. Bench/reserve
        slots (and FLEX) accept any position — matches the frontend."""
        if not target_benched and target_code in ("DEF", "MID", "FWD", "RUC"):
            if target_code not in player_positions:
                return f"{player_name} can't play {target_code}"
        return None

    err_msg = _check_slot_eligibility(p1_positions, entry2.position_code, entry2.is_benched, p1.name)
    if err_msg:
        return jsonify({"error": err_msg}), 409
    err_msg = _check_slot_eligibility(p2_positions, entry1.position_code, entry1.is_benched, p2.name)
    if err_msg:
        return jsonify({"error": err_msg}), 409

    # Remember emergency status before the swap
    was_e1 = entry1.is_emergency
    was_e2 = entry2.is_emergency

    # Swap position_code and is_benched
    entry1.position_code, entry2.position_code = entry2.position_code, entry1.position_code
    entry1.is_benched, entry2.is_benched = entry2.is_benched, entry1.is_benched

    # Emergency status: only a player in reserves (is_benched=True) can be emergency.
    # Transfer the E to whichever player ends up in reserves; clear it on field/bench.
    entry1.is_emergency = was_e2 if entry1.is_benched else False
    entry2.is_emergency = was_e1 if entry2.is_benched else False

    # Emergency and 7s are mutually exclusive. If either player ends up in
    # reserves with is_emergency=True AND is already in Reserve7sLineup
    # for the upcoming round, clear the emergency flag — 7s membership is
    # a deliberate persistent row and wins. Without this, a swap could
    # inherit an emergency flag onto a player who's already in 7s, and the
    # UI would then see them as both (emergency badge visible, but the 7s
    # slot counter also claims them → "7s full" with no way to fix in-app
    # because the action sheet hides both toggles when a player is both).
    from models.database import Reserve7sLineup as _R7s  # local import — avoid cycle
    from blueprints.reserve7s import get_7s_target as _7s_target
    _s_year, _s_round, _ = _7s_target(league_id, league.season_year)
    if _s_round is not None:
        for _entry in (entry1, entry2):
            if _entry.is_emergency and _entry.is_benched:
                if _R7s.query.filter_by(
                    league_id=league_id,
                    team_id=team_id,
                    afl_round=_s_round,
                    year=_s_year,
                    player_id=_entry.player_id,
                ).first():
                    _entry.is_emergency = False

    # Captain/VC can only be on-field — clear if player moved off field
    if entry1.is_benched:
        entry1.is_captain = False
        entry1.is_vice_captain = False
    if entry2.is_benched:
        entry2.is_captain = False
        entry2.is_vice_captain = False

    # Auto-remove from 7s if a player moved out of reserves (to field)
    from models.database import Reserve7sLineup
    from blueprints.reserve7s import get_7s_target
    sevens_year, sevens_round, _ = get_7s_target(league_id, league.season_year)
    if sevens_round is not None:
        for entry in (entry1, entry2):
            if not entry.is_benched:
                Reserve7sLineup.query.filter_by(
                    league_id=league_id, team_id=team_id,
                    afl_round=sevens_round, year=sevens_year,
                    player_id=entry.player_id,
                ).delete()

    db.session.commit()
    _refresh_snapshot_if_live(league)
    return jsonify({"ok": True})


@team_bp.route("/<int:league_id>/team/<int:team_id>/api/set-emergency", methods=["POST"])
@login_required
def api_set_emergency(league_id, team_id):
    """Toggle is_emergency on a reserve player. Max 4 emergencies per team."""
    league = db.session.get(League, league_id)
    team = db.session.get(FantasyTeam, team_id)
    if not league or not team or team.league_id != league_id:
        return jsonify({"error": "Team not found"}), 404

    data = request.get_json(silent=True) or {}
    player_id = data.get("player_id")
    if not player_id:
        return jsonify({"error": "Missing player_id"}), 400

    entry, err = _get_roster_entry(player_id, team, current_user)
    if err:
        return err

    # Rolling lockout — block if player's game has started
    if _check_player_locked(player_id, league.season_year, team):
        return jsonify({"error": "Player is locked (game started)"}), 409

    # Must be a reserve (is_benched=True)
    if not entry.is_benched:
        return jsonify({"error": "Only reserve players can be set as emergency"}), 409

    MAX_EMERGENCIES = 4

    if entry.is_emergency:
        # Toggle off
        entry.is_emergency = False
    else:
        # Check mutual exclusivity with 7s
        from models.database import Reserve7sLineup
        from blueprints.reserve7s import get_7s_target
        sevens_year, sevens_round, _ = get_7s_target(league_id, league.season_year)
        in_7s = Reserve7sLineup.query.filter_by(
            league_id=league_id, team_id=team_id,
            afl_round=sevens_round, year=sevens_year,
            player_id=player_id,
        ).first()
        if in_7s:
            return jsonify({"error": "Player is in 7s lineup, remove from 7s first"}), 409

        # Check limit — if full, bump the earliest unlocked emergency player
        current_emgs = FantasyRoster.query.filter_by(
            team_id=team_id, is_active=True, is_emergency=True
        ).all()
        if len(current_emgs) >= MAX_EMERGENCIES:
            # Find an unlocked emergency to bump (earliest = lowest player_id)
            bumped = None
            for emg_entry in sorted(current_emgs, key=lambda e: e.player_id):
                if not _check_player_locked(emg_entry.player_id, league.season_year, team):
                    bumped = emg_entry
                    break
            if not bumped:
                return jsonify({"error": "All emergency slots are locked"}), 409
            bumped.is_emergency = False
        entry.is_emergency = True

    db.session.commit()
    _refresh_snapshot_if_live(league)
    return jsonify({"ok": True, "is_emergency": entry.is_emergency})


@team_bp.route("/<int:league_id>/team/<int:team_id>/api/optimise", methods=["POST"])
@login_required
def api_optimise(league_id, team_id):
    """Auto-build the best legal playing list by rating or SC average.

    Excludes bye / short+long-injured / 7s / LTIL players from the field, freezes
    locked players, sets the best eligible reserves as emergencies, keeps C/VC.
    """
    league = db.session.get(League, league_id)
    team = db.session.get(FantasyTeam, team_id)
    if not league or not team or team.league_id != league_id:
        return jsonify({"error": "Team not found"}), 404
    if team.owner_id != current_user.id:
        return jsonify({"error": "Not your team"}), 403

    data = request.get_json(silent=True) or {}
    metric = data.get("metric", "rating")
    if metric not in ("rating", "sc_avg"):
        return jsonify({"error": "metric must be 'rating' or 'sc_avg'"}), 400

    result, error = optimise_roster(team_id, league_id, league.season_year, metric)
    if error:
        return jsonify({"error": error}), 409
    _refresh_snapshot_if_live(league)
    return jsonify(result)


@team_bp.route("/<int:league_id>/team/<int:team_id>/api/toggle-7s", methods=["POST"])
@login_required
def api_toggle_7s(league_id, team_id):
    """Toggle a reserve player in/out of the Reserve 7s lineup for the upcoming round."""
    from models.database import Reserve7sLineup, Reserve7sFixture
    from blueprints.reserve7s import get_7s_target, _ensure_7s_lineup, AGE_CUTOFF

    league = db.session.get(League, league_id)
    team = db.session.get(FantasyTeam, team_id)
    if not league or not team or team.league_id != league_id:
        return jsonify({"error": "Team not found"}), 404

    data = request.get_json(silent=True) or {}
    player_id = data.get("player_id")
    if not player_id:
        return jsonify({"error": "Missing player_id"}), 400

    entry, err = _get_roster_entry(player_id, team, current_user)
    if err:
        return err

    # Must be a reserve (is_benched=True)
    if not entry.is_benched:
        return jsonify({"error": "Only reserve players can be in the 7s"}), 409

    # Off-season selections are next year's plan — see get_7s_target.
    year, sevens_round, _is_plan = get_7s_target(league_id, league.season_year)

    # Auto-carry lineup from previous round if this round has none yet
    _ensure_7s_lineup(league_id, team_id, sevens_round, year)

    # Check if already in 7s
    existing = Reserve7sLineup.query.filter_by(
        league_id=league_id, team_id=team_id,
        afl_round=sevens_round, year=year, player_id=player_id,
    ).first()

    if existing:
        # Toggle off
        db.session.delete(existing)
        db.session.commit()
        _refresh_snapshot_if_live(league)
        return jsonify({"ok": True, "in_7s": False, "sevens_count": Reserve7sLineup.query.filter_by(
            league_id=league_id, team_id=team_id, afl_round=sevens_round, year=year,
        ).count()})
    else:
        # Adding — if full, bump the earliest unlocked 7s player
        current_7s = Reserve7sLineup.query.filter_by(
            league_id=league_id, team_id=team_id,
            afl_round=sevens_round, year=year,
        ).all()
        if len(current_7s) >= 7:
            bumped = None
            for s_entry in sorted(current_7s, key=lambda e: e.player_id):
                if not _check_player_locked(s_entry.player_id,
                                            league.season_year, team, comp="7s"):
                    bumped = s_entry
                    break
            if not bumped:
                return jsonify({"error": "All 7s slots are locked"}), 409
            db.session.delete(bumped)

        # Check age constraint: max 2 seniors
        player = db.session.get(AflPlayer, player_id)
        is_young = player and (player.age or 99) < AGE_CUTOFF

        if not is_young:
            senior_count = 0
            current_entries = Reserve7sLineup.query.filter_by(
                league_id=league_id, team_id=team_id,
                afl_round=sevens_round, year=year,
            ).all()
            for e in current_entries:
                p = db.session.get(AflPlayer, e.player_id)
                if p and (p.age or 99) >= AGE_CUTOFF:
                    senior_count += 1
            if senior_count >= 2:
                return jsonify({"error": "Max 2 senior (24+) players in 7s"}), 409

        # Mutually exclusive with emergency
        if entry.is_emergency:
            entry.is_emergency = False

        new_entry = Reserve7sLineup(
            league_id=league_id, team_id=team_id,
            afl_round=sevens_round, year=year,
            player_id=player_id, is_captain=False,
        )
        db.session.add(new_entry)
        db.session.commit()
        _refresh_snapshot_if_live(league)
        return jsonify({"ok": True, "in_7s": True, "sevens_count": Reserve7sLineup.query.filter_by(
            league_id=league_id, team_id=team_id, afl_round=sevens_round, year=year,
        ).count()})


@team_bp.route("/<int:league_id>/team/<int:team_id>/api/set-7s-captain", methods=["POST"])
@login_required
def api_set_7s_captain(league_id, team_id):
    """Set or unset captain for the 7s lineup."""
    from models.database import Reserve7sLineup
    from blueprints.reserve7s import get_7s_target

    league = db.session.get(League, league_id)
    team = db.session.get(FantasyTeam, team_id)
    if not league or not team or team.league_id != league_id or team.owner_id != current_user.id:
        return jsonify({"error": "Not your team"}), 403

    data = request.get_json(silent=True) or {}
    player_id = data.get("player_id")
    if not player_id:
        return jsonify({"error": "Missing player_id"}), 400

    year, sevens_round, _is_plan = get_7s_target(league_id, league.season_year)

    # Must be in the 7s lineup
    entry = Reserve7sLineup.query.filter_by(
        league_id=league_id, team_id=team_id,
        afl_round=sevens_round, year=year, player_id=player_id,
    ).first()
    if not entry:
        return jsonify({"error": "Player not in 7s lineup"}), 404

    # Clear all captains first
    Reserve7sLineup.query.filter_by(
        league_id=league_id, team_id=team_id,
        afl_round=sevens_round, year=year,
    ).update({"is_captain": False})

    # Toggle: if already captain, we just cleared; otherwise set
    if not entry.is_captain:
        entry.is_captain = True

    db.session.commit()
    _refresh_snapshot_if_live(league)
    return jsonify({"ok": True, "captain_id": player_id if entry.is_captain else None})


@team_bp.route("/<int:league_id>/team/<int:team_id>/api/player/<int:player_id>")
@login_required
def api_player_detail(league_id, team_id, player_id):
    """Return JSON player profile data for the scouting-report modal."""
    from models.database import ScScore, PlayerStat
    from sqlalchemy import func
    league, _user_team = check_league_access(league_id)
    if not league:
        return jsonify({"error": "Not a league member"}), 403
    team = db.session.get(FantasyTeam, team_id)
    if not team or team.league_id != league_id:
        return jsonify({"error": "Team not found"}), 404

    player = db.session.get(AflPlayer, player_id)
    if not player:
        return jsonify({"error": "Player not found"}), 404

    # The season the chart, averages and last-3/last-5 come from: the league's
    # year once it has games, the season before until then (the months
    # between the AFL draft and Opening Round). The modal labels it.
    from models.years import stats_year
    stats_y = min(league.season_year, stats_year())
    current_year = stats_y
    all_scores = (
        ScScore.query
        .filter_by(player_id=player_id, year=current_year)
        .order_by(ScScore.round)
        .all()
    )
    round_scores = [
        {"round": s.round, "sc": s.sc_score or 0}
        for s in all_scores if s.sc_score is not None
    ]

    # Last game detailed stats
    last_stat = (
        PlayerStat.query
        .filter_by(player_id=player_id)
        .order_by(PlayerStat.year.desc(), PlayerStat.round.desc())
        .first()
    )
    last_game = None
    if last_stat:
        last_game = {
            "round": last_stat.round, "year": last_stat.year,
            "disposals": last_stat.disposals, "kicks": last_stat.kicks,
            "handballs": last_stat.handballs, "marks": last_stat.marks,
            "goals": last_stat.goals, "behinds": last_stat.behinds,
            "tackles": last_stat.tackles, "hitouts": last_stat.hitouts,
            "clearances": last_stat.clearances,
            "inside_fifties": last_stat.inside_fifties,
            "contested_possessions": last_stat.contested_possessions,
            "pressure_acts": last_stat.pressure_acts,
            "metres_gained": last_stat.metres_gained,
            "supercoach_score": last_stat.supercoach_score,
        }

    # Season averages
    season_avgs = db.session.query(
        func.count(PlayerStat.id).label("games"),
        func.avg(PlayerStat.disposals).label("disposals"),
        func.avg(PlayerStat.kicks).label("kicks"),
        func.avg(PlayerStat.handballs).label("handballs"),
        func.avg(PlayerStat.marks).label("marks"),
        func.avg(PlayerStat.goals).label("goals"),
        func.avg(PlayerStat.tackles).label("tackles"),
        func.avg(PlayerStat.hitouts).label("hitouts"),
        func.avg(PlayerStat.clearances).label("clearances"),
        func.avg(PlayerStat.supercoach_score).label("sc"),
    ).filter_by(player_id=player_id, year=current_year).first()

    season_avg = None
    if season_avgs and season_avgs.games:
        season_avg = {
            "games": season_avgs.games,
            "disposals": round(float(season_avgs.disposals or 0), 1),
            "kicks": round(float(season_avgs.kicks or 0), 1),
            "handballs": round(float(season_avgs.handballs or 0), 1),
            "marks": round(float(season_avgs.marks or 0), 1),
            "goals": round(float(season_avgs.goals or 0), 1),
            "tackles": round(float(season_avgs.tackles or 0), 1),
            "hitouts": round(float(season_avgs.hitouts or 0), 1),
            "clearances": round(float(season_avgs.clearances or 0), 1),
            "sc": round(float(season_avgs.sc or 0), 1),
        }

    # Form: last 5 SC scores for sparkline
    form_scores = (
        PlayerStat.query
        .filter_by(player_id=player_id)
        .filter(PlayerStat.supercoach_score.isnot(None))
        .order_by(PlayerStat.year.desc(), PlayerStat.round.desc())
        .limit(5)
        .all()
    )
    form = [{"round": s.round, "sc": s.supercoach_score} for s in reversed(form_scores)]

    return jsonify({
        "id": player.id,
        "name": player.name,
        "afl_team": player.afl_team,
        "position": player.position,
        "age": player.age,
        "height_cm": player.height_cm,
        "career_games": player.career_games,
        "sc_avg": player.sc_avg,
        "sc_avg_prev": player.sc_avg_prev,
        "games_played": player.games_played,
        "rating": player.rating,
        "potential": player.potential,
        "injury_type": player.injury_type,
        "injury_return": player.injury_return,
        "injury_severity": player.injury_severity,
        "injury_return_display": _injury_return_display(player),
        "round_scores": round_scores,
        "last_game": last_game,
        "season_avg": season_avg,
        "season_games": (season_avg or {}).get("games", 0),
        "stats_year": stats_y,
        "stats_are_last_season": stats_y < config.CURRENT_YEAR,
        "position_expected": bool(player.position_expected),
        "is_new": player.joined_year == config.CURRENT_YEAR,
        "is_former": player.is_former,
        "left_afl_year": player.left_afl_year,
        "photo_url": player_photo_url(player.name),
        "honours": _player_honours(league_id, player_id),
        "pre_afl": _pre_afl(player) if not (player.career_games or 0) and not round_scores else None,
        "season_table": _season_table(player, stats_y),
    })


def _season_table(player, year):
    from models.season_table import afl_table
    try:
        return afl_table(player, year)
    except Exception:
        _logo_logger.warning("season table failed for %s", player.id, exc_info=True)
        return None


def _player_honours(league_id, player_id):
    from models.player_honours import for_player
    try:
        return for_player(league_id, player_id)
    except Exception:
        current_app.logger.exception("player honours failed for %s", player_id)
        return {"emblems": [], "next": None}


def _pre_afl(player):
    from models.pre_afl import pre_afl
    try:
        return pre_afl(player)
    except Exception:
        current_app.logger.exception("pre-AFL profile failed for %s", player.id)
        return None


@team_bp.route("/<int:league_id>/team/<int:team_id>/api/roster-stats")
@login_required
def api_roster_stats(league_id, team_id):
    """Return per-player 'For My Club' stats — only rounds where in scoring 23."""
    import json
    league, _user_team = check_league_access(league_id)
    if not league:
        return jsonify({"error": "Not a league member"}), 403
    team = db.session.get(FantasyTeam, team_id)
    if not team or team.league_id != league_id:
        return jsonify({"error": "Team not found"}), 404

    roster = FantasyRoster.query.filter_by(team_id=team_id, is_active=True).all()
    player_ids = {r.player_id for r in roster}

    # Get all RoundScores for this team
    round_scores = RoundScore.query.filter_by(team_id=team_id).all()

    # Parse breakdowns: map player_id -> list of (year, round, sc_from_breakdown)
    player_rounds = {}  # pid -> [(year, round, sc), ...]
    for rs in round_scores:
        breakdown = rs.breakdown
        if not breakdown:
            continue
        if isinstance(breakdown, str):
            try:
                breakdown = json.loads(breakdown)
            except (json.JSONDecodeError, TypeError):
                continue
        for pid_str, sc_val in breakdown.items():
            try:
                pid = int(pid_str)
            except (ValueError, TypeError):
                continue
            if pid in player_ids:
                player_rounds.setdefault(pid, []).append(
                    (rs.year, rs.afl_round, float(sc_val) if sc_val else 0)
                )

    # For each player, query PlayerStat for the specific (year, round) combos
    result = {}
    for pid, rounds_list in player_rounds.items():
        games = len(rounds_list)
        total_sc = sum(r[2] for r in rounds_list)

        # Batch query detailed stats for these rounds
        conditions = [
            db.and_(PlayerStat.year == yr, PlayerStat.round == rd)
            for yr, rd, _ in rounds_list
        ]
        if conditions:
            stats_rows = PlayerStat.query.filter(
                PlayerStat.player_id == pid,
                db.or_(*conditions)
            ).all()

            total_goals = sum(s.goals or 0 for s in stats_rows)
            total_disposals = sum(s.disposals or 0 for s in stats_rows)
            total_marks = sum(s.marks or 0 for s in stats_rows)
            total_tackles = sum(s.tackles or 0 for s in stats_rows)
        else:
            total_goals = total_disposals = total_marks = total_tackles = 0

        result[str(pid)] = {
            "games": games,
            "goals": total_goals,
            "disposals": total_disposals,
            "marks": total_marks,
            "tackles": total_tackles,
            "sc_avg": round(total_sc / games, 1) if games else 0,
        }

    # Include players on roster with 0 games if not in any breakdown
    for pid in player_ids:
        if str(pid) not in result:
            result[str(pid)] = {
                "games": 0, "goals": 0, "disposals": 0,
                "marks": 0, "tackles": 0, "sc_avg": 0,
            }

    return jsonify(result)


@team_bp.route("/<int:league_id>/team/<int:team_id>/api/season-stats")
@login_required
def api_season_stats(league_id, team_id):
    """Return per-player stats for the current season year only."""
    league, _user_team = check_league_access(league_id)
    if not league:
        return jsonify({"error": "Not a league member"}), 403
    team = db.session.get(FantasyTeam, team_id)
    if not team or team.league_id != league_id:
        return jsonify({"error": "Team not found"}), 404

    roster = FantasyRoster.query.filter_by(team_id=team_id, is_active=True).all()
    player_ids = [r.player_id for r in roster]
    current_year = league.season_year

    result = {}
    if player_ids:
        rows = db.session.query(
            PlayerStat.player_id,
            sa_func.count(PlayerStat.id).label("games"),
            sa_func.sum(PlayerStat.goals).label("goals"),
            sa_func.sum(PlayerStat.disposals).label("disposals"),
            sa_func.sum(PlayerStat.marks).label("marks"),
            sa_func.sum(PlayerStat.tackles).label("tackles"),
            sa_func.avg(PlayerStat.supercoach_score).label("sc_avg"),
        ).filter(
            PlayerStat.player_id.in_(player_ids),
            PlayerStat.year == current_year,
        ).group_by(PlayerStat.player_id).all()

        for r in rows:
            result[str(r.player_id)] = {
                "games": r.games,
                "goals": int(r.goals or 0),
                "disposals": int(r.disposals or 0),
                "marks": int(r.marks or 0),
                "tackles": int(r.tackles or 0),
                "sc_avg": round(float(r.sc_avg or 0), 1),
            }

    # Fill in zeros for players with no season stats
    for pid in player_ids:
        if str(pid) not in result:
            result[str(pid)] = {
                "games": 0, "goals": 0, "disposals": 0,
                "marks": 0, "tackles": 0, "sc_avg": 0,
            }

    return jsonify(result)


# ── LTIL / SSP API routes ──────────────────────────────────────────


@team_bp.route("/<int:league_id>/team/<int:team_id>/api/add-to-ltil", methods=["POST"])
@login_required
def api_add_to_ltil(league_id, team_id):
    """Place a player on the Long-Term Injury List."""
    league = db.session.get(League, league_id)
    team = db.session.get(FantasyTeam, team_id)
    if not league or not team or team.league_id != league_id:
        return jsonify({"error": "Team not found"}), 404
    if team.owner_id != current_user.id:
        return jsonify({"error": "Not your team"}), 403

    data = request.get_json(silent=True) or {}
    player_id = data.get("player_id")
    if not player_id:
        return jsonify({"error": "Missing player_id"}), 400

    from models.season_manager import add_to_ltil
    ltil, err = add_to_ltil(team_id, player_id, league_id, league.season_year)
    if err:
        return jsonify({"error": err}), 409

    # Fan out a league-wide list_change notif so other managers see
    # who's on LTIL without checking the player pool. Same shape as
    # delist + SSP notifs.
    from models.notification_manager import create_notification
    player = db.session.get(AflPlayer, player_id)
    pname = player.name if player else "Unknown"
    suffix = " (pending approval)" if ltil.status == "pending" else ""
    for t in FantasyTeam.query.filter_by(league_id=league_id).all():
        create_notification(
            user_id=t.owner_id,
            league_id=league_id,
            notif_type="list_change",
            title=f"{team.name} added {pname} to LTIL{suffix}",
            body=f"{pname} placed on the long-term injury list.",
            link=url_for("leagues.list_changes_page", league_id=league_id),
        )
    return jsonify({"ok": True, "ltil_id": ltil.id})


@team_bp.route("/<int:league_id>/team/<int:team_id>/api/remove-from-ltil", methods=["POST"])
@login_required
def api_remove_from_ltil(league_id, team_id):
    """Remove a player from LTIL — blocked unless offseason."""
    league = db.session.get(League, league_id)
    team = db.session.get(FantasyTeam, team_id)
    if not league or not team or team.league_id != league_id:
        return jsonify({"error": "Team not found"}), 404
    if team.owner_id != current_user.id:
        return jsonify({"error": "Not your team"}), 403

    data = request.get_json(silent=True) or {}
    player_id = data.get("player_id")
    if not player_id:
        return jsonify({"error": "Missing player_id"}), 400

    from models.season_manager import remove_from_ltil
    ltil, err = remove_from_ltil(team_id, player_id, league_id=league_id)
    if err:
        return jsonify({"error": err}), 409

    from models.notification_manager import create_notification
    player = db.session.get(AflPlayer, player_id)
    pname = player.name if player else "Unknown"
    for t in FantasyTeam.query.filter_by(league_id=league_id).all():
        create_notification(
            user_id=t.owner_id,
            league_id=league_id,
            notif_type="list_change",
            title=f"{team.name} returned {pname} from LTIL",
            body=f"{pname} is back on the active squad.",
            link=url_for("leagues.list_changes_page", league_id=league_id),
        )
    return jsonify({"ok": True})


@team_bp.route("/<int:league_id>/team/<int:team_id>/api/ssp-pick", methods=["POST"])
@login_required
def api_ssp_pick(league_id, team_id):
    """Select an SSP replacement for an LTIL player."""
    league = db.session.get(League, league_id)
    team = db.session.get(FantasyTeam, team_id)
    if not league or not team or team.league_id != league_id:
        return jsonify({"error": "Team not found"}), 404
    if team.owner_id != current_user.id:
        return jsonify({"error": "Not your team"}), 403

    data = request.get_json(silent=True) or {}
    ltil_id = data.get("ltil_id")
    replacement_player_id = data.get("replacement_player_id")
    if not ltil_id or not replacement_player_id:
        return jsonify({"error": "Missing ltil_id or replacement_player_id"}), 400

    from models.season_manager import ssp_select_replacement
    ltil, err = ssp_select_replacement(team_id, ltil_id, replacement_player_id, league_id)
    if err:
        return jsonify({"error": err}), 409

    # Notify all league members about the SSP signing
    from models.notification_manager import create_notification
    replacement_player = db.session.get(AflPlayer, replacement_player_id)
    player_name = replacement_player.name if replacement_player else "Unknown"
    all_teams = FantasyTeam.query.filter_by(league_id=league_id).all()
    for t in all_teams:
        create_notification(
            user_id=t.owner_id,
            league_id=league_id,
            notif_type="list_change",
            title=f"{team.name} signed {player_name} (SSP)",
            body=f"{team.name} selected {player_name} as an SSP replacement.",
            link=url_for("leagues.list_changes_page", league_id=league_id),
        )

    return jsonify({"ok": True})


@team_bp.route("/<int:league_id>/team/<int:team_id>/api/ssp-available")
@login_required
def api_ssp_available(league_id, team_id):
    """List unrostered players available for SSP selection."""
    league = db.session.get(League, league_id)
    team = db.session.get(FantasyTeam, team_id)
    if not league or not team or team.league_id != league_id:
        return jsonify({"error": "Team not found"}), 404
    if team.owner_id != current_user.id:
        return jsonify({"error": "Not your team"}), 403

    # Get all rostered player IDs in this league
    rostered_ids = set(
        r.player_id for r in
        FantasyRoster.query
        .join(FantasyTeam, FantasyRoster.team_id == FantasyTeam.id)
        .filter(FantasyTeam.league_id == league_id, FantasyRoster.is_active == True)
        .all()
    )

    # Get unrostered players with SC data
    available = (
        AflPlayer.query
        .filter(AflPlayer.listed())
        .filter(AflPlayer.id.notin_(rostered_ids))
        .filter(AflPlayer.sc_avg.isnot(None))
        .order_by(AflPlayer.sc_avg.desc())
        .limit(200)
        .all()
    )

    return jsonify([
        {
            "id": p.id,
            "name": p.name,
            "afl_team": p.afl_team,
            "position": p.position,
            "sc_avg": p.sc_avg,
        }
        for p in available
    ])


@team_bp.route("/<int:league_id>/team/<int:team_id>/analytics/api")
@login_required
def team_analytics_api(league_id, team_id):
    """JSON API — serves all analytics data for client-side rendering.

    Performance strategy:
    1. Check cache first — if everything is cached, return in <1s
    2. If cold, compute independent sections in parallel threads
    3. GPT summary runs async — returns None if not ready yet
    4. Frontend shows what it has immediately, lazy-loads the rest
    """
    league = db.session.get(League, league_id)
    team = db.session.get(FantasyTeam, team_id)
    if not league or not team or team.league_id != league_id:
        return jsonify({"error": "Team not found"}), 404

    from models.profile_tags import compute_profile_tags
    from models.team_analytics import compute_deep_analytics
    from models.team_ai_summary import (
        generate_team_summary, get_cached_analytics, cache_analytics,
    )
    from models.war_room import compute_trade_table, compute_squad_depth, compute_league_landscape, compute_state_league_intel
    from models.dynasty_sim import simulate_dynasty

    year = league.season_year

    # Manual rebuild: ?rebuild=1 clears all caches for this team
    if request.args.get("rebuild") == "1":
        from models.team_ai_summary import invalidate_analytics_cache
        invalidate_analytics_cache(team_id, year)
        invalidate_analytics_cache(0, year)

    # ── Fastest path: single combined cache entry ──
    full_response = get_cached_analytics(team_id, year, "full_response")
    if full_response and request.args.get("rebuild") != "1":
        return jsonify(full_response)

    # ── Fast path: per-section caches ──
    analytics = get_cached_analytics(team_id, year, "deep")
    trade_table = get_cached_analytics(team_id, year, "trade_table")
    squad_depth_data = get_cached_analytics(team_id, year, "squad_depth")
    dynasty = get_cached_analytics(0, year, "dynasty_sim")
    landscape = get_cached_analytics(team_id, year, "landscape")
    sl_intel = get_cached_analytics(team_id, year, "sl_intel")
    ai_summary = get_cached_analytics(team_id, year, "ai_summary")

    needs_compute = not analytics or not trade_table or not dynasty

    if needs_compute:
        import concurrent.futures

        all_players = AflPlayer.query.all()
        profile_tags = compute_profile_tags(all_players)

        # Compute independent sections in parallel
        roster = FantasyRoster.query.filter_by(team_id=team_id, is_active=True).all()
        field_p = [db.session.get(AflPlayer, r.player_id) for r in roster if not r.is_benched]
        bench_p = [db.session.get(AflPlayer, r.player_id) for r in roster if r.is_benched]
        field_p = [p for p in field_p if p]
        bench_p = [p for p in bench_p if p]

        from collections import defaultdict as _ddict
        _lp = _ddict(list)
        for _lt in FantasyTeam.query.filter_by(league_id=league_id).all():
            for _r in FantasyRoster.query.filter_by(team_id=_lt.id, is_active=True, is_benched=False).all():
                _p = db.session.get(AflPlayer, _r.player_id)
                if _p and _p.sc_avg:
                    _lp[(_p.position or "MID").split("/")[0]].append(_p.sc_avg)
        league_pos_avgs = {pos: sum(v)/len(v) for pos, v in _lp.items() if v}

        # These are the expensive ones — run them (SQLite can't truly parallel,
        # but we avoid redundant queries and structure for future PostgreSQL migration)
        if not analytics:
            analytics = compute_deep_analytics(team_id, league_id, year, profile_tags)
            cache_analytics(team_id, year, "deep", analytics)

        if not trade_table:
            trade_table = compute_trade_table(team_id, league_id, year, profile_tags)
            cache_analytics(team_id, year, "trade_table", trade_table)

        if not squad_depth_data:
            squad_depth_data = compute_squad_depth(field_p, bench_p, profile_tags, league_pos_avgs)
            cache_analytics(team_id, year, "squad_depth", squad_depth_data)

        if not landscape:
            landscape = compute_league_landscape(league_id, year, profile_tags)
            cache_analytics(team_id, year, "landscape", landscape)

        if not dynasty:
            dynasty = simulate_dynasty(league_id, year, profile_tags, years_ahead=5)
            cache_analytics(0, year, "dynasty_sim", dynasty)
    else:
        profile_tags = None  # not needed when fully cached

    # SL intel — compute if missing
    if not sl_intel:
        if not profile_tags:
            all_players = AflPlayer.query.all()
            profile_tags = compute_profile_tags(all_players)
        try:
            sl_intel = compute_state_league_intel(team_id, league_id, year, trade_table)
            cache_analytics(team_id, year, "sl_intel", sl_intel)
        except Exception:
            logger.exception("SL intel failed for team %d", team_id)

    # Narrative + comparative insights — only compute if not fully cached
    # The page reads the narrative on every load, so it is cached with the rest.
    # (It used to be None whenever the AI summary was already cached, which
    # crashed the page.)
    narr = get_cached_analytics(team_id, year, "narrative")
    comp_insights = None
    if not narr or not ai_summary or request.args.get("rebuild") == "1":
        if not profile_tags:
            all_players = AflPlayer.query.all()
            profile_tags = compute_profile_tags(all_players)
        narr = _build_narrative_safe(team_id, league_id, year, dynasty, analytics, trade_table, profile_tags)
        if narr:
            cache_analytics(team_id, year, "narrative", narr)
        try:
            from models.team_analytics import compute_comparative_insights
            comp_insights = compute_comparative_insights(
                team_id, league_id, year, analytics, dynasty, trade_table, narr)
        except Exception:
            pass

    # AI summary — generate synchronously (required for full response cache).
    # Performance note: GPT call is ~8-10s but only happens on cold rebuild.
    # Weekly precompute job ensures this path is rarely hit by real users.
    if not ai_summary and analytics:
        try:
            ai_summary = generate_team_summary(
                team_id, team.name, year, analytics, {},
                narrative=narr, comparative_insights=comp_insights)
            if ai_summary:
                cache_analytics(team_id, year, "ai_summary", ai_summary)
        except Exception:
            logger.exception("GPT generation failed for team %d", team_id)

    # Parse AI into sections (will be empty if GPT is still generating)
    ai_sections = []
    if ai_summary:
        import re as _re
        for section in str(ai_summary).split("---"):
            section = section.strip()
            if not section:
                continue
            # Strip markdown headers (##, ###, **) from title line
            section = _re.sub(r'^#{1,4}\s*', '', section)
            section = _re.sub(r'^\*{1,2}', '', section)
            if ":" in section:
                title, body = section.split(":", 1)
                title = _re.sub(r'\*{1,2}$', '', title).strip()
                body = body.strip()
                if body:
                    ai_sections.append({"title": title, "body": body})
            elif section:
                ai_sections.append({"title": "", "body": section})

    response_data = {
        "team": {"id": team.id, "name": team.name},
        "analytics": analytics,
        "trade_table": trade_table,
        "dynasty": dynasty,
        "landscape": landscape,
        "ai_sections": ai_sections,
        "narrative": narr or {},
        "comparative_insights": comp_insights,
        "sl_intel": sl_intel,
        "ai_pending": not ai_summary and analytics is not None,
    }

    # Cache the full assembled response for instant next load (single DB read)
    if ai_sections and analytics and dynasty:
        cache_analytics(team_id, year, "full_response", response_data)

    return jsonify(response_data)


@team_bp.route("/<int:league_id>/team/<int:team_id>/analytics/ai-poll")
@login_required
def analytics_ai_poll(league_id, team_id):
    """Poll endpoint: returns AI report sections once GPT finishes generating."""
    league = db.session.get(League, league_id)
    if not league:
        return jsonify({"ready": False})

    from models.team_ai_summary import get_cached_analytics
    year = league.season_year
    ai_summary = get_cached_analytics(team_id, year, "ai_summary")
    if not ai_summary:
        return jsonify({"ready": False, "sections": []})

    import re as _re
    sections = []
    for section in str(ai_summary).split("---"):
        section = section.strip()
        if not section:
            continue
        section = _re.sub(r'^#{1,4}\s*', '', section)
        section = _re.sub(r'^\*{1,2}', '', section)
        if ":" in section:
            title, body = section.split(":", 1)
            title = _re.sub(r'\*{1,2}$', '', title).strip()
            body = body.strip()
            if body:
                sections.append({"title": title, "body": body})
        elif section:
            sections.append({"title": "", "body": section})

    return jsonify({"ready": True, "sections": sections})


def _build_narrative_safe(team_id, league_id, year, dynasty, analytics, trade_table, profile_tags):
    try:
        from models.narrative import build_narrative
        if not dynasty or not analytics:
            return {}
        return build_narrative(team_id, league_id, year, dynasty, analytics, trade_table, profile_tags or {})
    except Exception:
        return {}


@team_bp.route("/<int:league_id>/team/<int:team_id>/analytics")
@login_required
def team_analytics(league_id, team_id):
    """Team analytics: deep roster analysis, composition, trajectory, performance."""
    league = db.session.get(League, league_id)
    team = db.session.get(FantasyTeam, team_id)
    if not league or not team or team.league_id != league_id:
        flash("Team not found.", "warning")
        return redirect(url_for("leagues.league_list"))

    from models.analytics import (
        compute_projected_score, captain_recommendations,
        detect_bye_clashes, get_team_form,
    )
    from models.profile_tags import compute_profile_tags
    from models.team_analytics import compute_deep_analytics
    from models.team_ai_summary import (
        generate_team_summary, compute_league_comparison,
        get_cached_analytics, cache_analytics, invalidate_analytics_cache,
    )
    from models.war_room import (
        compute_trade_table, compute_contention_timeline,
        compute_squad_depth, compute_league_landscape,
    )
    from models.dynasty_sim import simulate_dynasty

    year = league.season_year

    # Old analytics (keep for captain recs + bye clashes)
    projection = compute_projected_score(team_id, year, league_id)
    captain_recs = captain_recommendations(team_id, year)
    bye_clashes = detect_bye_clashes(team_id, year)
    form_data = get_team_form(team_id, year)

    # Try loading cached analytics first (recomputed weekly)
    analytics = get_cached_analytics(team_id, year, "deep")
    team_comparison = get_cached_analytics(team_id, year, "league_comp") or {}
    ai_summary = get_cached_analytics(team_id, year, "ai_summary")

    if analytics is None:
        # Cache miss — compute just THIS team (not all 6), much faster
        import threading
        all_players = AflPlayer.query.all()
        profile_tags = compute_profile_tags(all_players)

        try:
            analytics = compute_deep_analytics(team_id, league_id, year, profile_tags)
            cache_analytics(team_id, year, "deep", analytics)
        except Exception:
            logger.exception("Analytics failed for team %d", team_id)
            analytics = {}

        # Compute other teams + AI summary in background thread (non-blocking)
        def _background_compute(app, league_id, team_id, team_name, year, profile_tags):
            with app.app_context():
                try:
                    league_teams = FantasyTeam.query.filter_by(league_id=league_id).all()
                    all_team_analytics = {}
                    for lt in league_teams:
                        cached = get_cached_analytics(lt.id, year, "deep")
                        if cached:
                            all_team_analytics[lt.id] = cached
                        else:
                            try:
                                lt_a = compute_deep_analytics(lt.id, league_id, year, profile_tags)
                                all_team_analytics[lt.id] = lt_a
                                cache_analytics(lt.id, year, "deep", lt_a)
                            except Exception:
                                pass

                    league_comp = compute_league_comparison(league_id, year, all_team_analytics)
                    for tid, comp in league_comp.items():
                        cache_analytics(tid, year, "league_comp", comp)

                    a = all_team_analytics.get(team_id, {})
                    tc = league_comp.get(team_id, {})
                    try:
                        summary = generate_team_summary(team_id, team_name, year, a, tc)
                        if summary:
                            cache_analytics(team_id, year, "ai_summary", summary)
                    except Exception:
                        pass
                except Exception:
                    pass

        t = threading.Thread(target=_background_compute,
                             args=(current_app._get_current_object(), league_id, team_id, team.name, year, profile_tags),
                             daemon=True)
        t.start()

    # War room data (cached with analytics)
    trade_table = get_cached_analytics(team_id, year, "trade_table")
    contention = get_cached_analytics(team_id, year, "contention")
    squad_depth_data = get_cached_analytics(team_id, year, "squad_depth")
    landscape = get_cached_analytics(team_id, year, "landscape")

    if not trade_table and analytics:
        try:
            try:
                all_players
            except NameError:
                all_players = AflPlayer.query.all()
            try:
                profile_tags
            except NameError:
                profile_tags = compute_profile_tags(all_players)

            # Roster data for squad depth
            roster = FantasyRoster.query.filter_by(team_id=team_id, is_active=True).all()
            field_p = [db.session.get(AflPlayer, r.player_id) for r in roster if not r.is_benched]
            bench_p = [db.session.get(AflPlayer, r.player_id) for r in roster if r.is_benched]
            field_p = [p for p in field_p if p]
            bench_p = [p for p in bench_p if p]

            # League position averages — compute directly, don't rely on cached comparison
            from collections import defaultdict as _ddict
            _lp = _ddict(list)
            for _lt in FantasyTeam.query.filter_by(league_id=league_id).all():
                for _r in FantasyRoster.query.filter_by(team_id=_lt.id, is_active=True, is_benched=False).all():
                    _p = db.session.get(AflPlayer, _r.player_id)
                    if _p and _p.sc_avg:
                        _lp[(_p.position or "MID").split("/")[0]].append(_p.sc_avg)
            league_pos_avgs = {pos: sum(v)/len(v) for pos, v in _lp.items() if v}

            trade_table = compute_trade_table(team_id, league_id, year, profile_tags)
            cache_analytics(team_id, year, "trade_table", trade_table)

            contention = compute_contention_timeline(field_p, profile_tags, analytics.get("projections", {}))
            cache_analytics(team_id, year, "contention", contention)

            squad_depth_data = compute_squad_depth(field_p, bench_p, profile_tags, league_pos_avgs)
            cache_analytics(team_id, year, "squad_depth", squad_depth_data)

            landscape = compute_league_landscape(league_id, year, profile_tags)
            cache_analytics(team_id, year, "landscape", landscape)

            # Dynasty simulation (5 years, all teams)
            dynasty = simulate_dynasty(league_id, year, profile_tags, years_ahead=5)
            cache_analytics(0, year, "dynasty_sim", dynasty)
        except Exception:
            logger.debug("War room computation failed", exc_info=True)

    dynasty = get_cached_analytics(0, year, "dynasty_sim")

    # Generate AI summary synchronously if not cached (only ~3s for GPT call)
    if not ai_summary and analytics:
        try:
            ai_summary = generate_team_summary(team_id, team.name, year, analytics, team_comparison or {})
            if ai_summary:
                cache_analytics(team_id, year, "ai_summary", ai_summary)
        except Exception:
            logger.debug("AI summary sync generation failed", exc_info=True)

    # Ensure ai_summary is a string
    if isinstance(ai_summary, dict):
        ai_summary = ai_summary.get("text", "")

    # Parse AI summary into sections
    ai_sections = []
    if ai_summary:
        import re as _re
        for section in str(ai_summary).split("---"):
            section = section.strip()
            if not section:
                continue
            # Strip markdown headers (##, ###, **) from title line
            section = _re.sub(r'^#{1,4}\s*', '', section)
            section = _re.sub(r'^\*{1,2}', '', section)
            if ":" in section:
                title, body = section.split(":", 1)
                title = _re.sub(r'\*{1,2}$', '', title).strip()
                body = body.strip()
                if body:
                    ai_sections.append({"title": title, "body": body})
            elif section:
                ai_sections.append({"title": "", "body": section})

    # Serve the React analytics SPA
    react_html = os.path.join(current_app.static_folder, "analytics", "index.html")
    if os.path.exists(react_html):
        with open(react_html, "r") as f:
            html = f.read()
        # Inject API URL and team ID so React can fetch its own data
        inject = (
            f'<script>window.__ANALYTICS_API__="/leagues/{league_id}/team/{team_id}/analytics/api";'
            f'window.__TEAM_ID__={team_id};</script>'
        )
        html = html.replace("</head>", inject + "</head>")
        return html
    # Fallback to old template if React build missing
    return render_template("team/analytics.html",
                           league=league, team=team,
                           projection=projection,
                           captain_recs=captain_recs,
                           bye_clashes=bye_clashes,
                           form_data=form_data,
                           a=analytics,
                           lc=team_comparison,
                           ai_summary=ai_summary,
                           ai_sections=ai_sections,
                           trade_table=trade_table,
                           contention=contention,
                           squad_depth=squad_depth_data,
                           landscape=landscape,
                           dynasty=dynasty)


# ── Team logo generation & serving ──────────────────────────────────

_logo_logger = logging.getLogger(__name__)

LOGO_DIR = os.path.join(config.DATA_DIR, "team_logos")


@team_bp.route("/<int:league_id>/team/<int:team_id>/generate-logo",
               methods=["POST"])
@login_required
def generate_logo(league_id, team_id):
    """Generate a team logo with OpenAI's image model from a user prompt."""
    league = db.session.get(League, league_id)
    team = db.session.get(FantasyTeam, team_id)
    if not league or not team or team.league_id != league_id:
        return jsonify(error="Team not found"), 404
    if team.owner_id != current_user.id:
        return jsonify(error="Only the team owner can generate a logo"), 403

    api_key = os.environ.get("OPENAI_API_KEY", "")
    if not api_key:
        return jsonify(error="Logo generation is not configured. Ask the commissioner to add an OPENAI_API_KEY."), 400

    user_prompt = (request.json or {}).get("prompt", "").strip()
    if not user_prompt:
        return jsonify(error="Please describe what you want your logo to look like."), 400
    if len(user_prompt) > 400:
        return jsonify(error="Prompt is too long (max 400 characters)."), 400

    # Build the full prompt, enforcing the logo style. The team name is left
    # out: the logo has no text, and OpenAI's filter refused every attempt by
    # "Reservoir Wogs" over the word in the name, not the description
    # (safety_violations=[abuse] at the input stage, 2026-11-27).
    full_prompt = (
        f"A professional sports team logo for a fantasy AFL football team. "
        f"User description: {user_prompt}. "
        f"Style: clean vector-style emblem, bold and modern, readable as a small icon. "
        f"Only the crest itself on a fully transparent background: no backing square, "
        f"no frame or border around the image. No text or letters in the logo."
    )

    # OpenAI Images 2.6 (GA 4 Nov 2026): Sunburst is the higher-quality model,
    # gpt-image-2 the fallback. The gpt-image models always return base64 and
    # reject DALL-E's `response_format` (that is what broke every attempt on
    # 2026-11-26). moderation "low" so club names like Demons aren't refused.
    models = [os.environ.get("LOGO_IMAGE_MODEL", "gpt-image-2.6-sunburst"), "gpt-image-2"]
    try:
        import requests as _req

        resp = None
        for model in dict.fromkeys(models):
            resp = _req.post(
                "https://api.openai.com/v1/images/generations",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": model,
                    "prompt": full_prompt,
                    "n": 1,
                    "size": "1024x1024",
                    "quality": "medium",
                    "moderation": "low",
                    # Just the crest, no square behind it (Lucas, 2026-11-26).
                    "background": "transparent",
                    "output_format": "png",
                },
                timeout=100,
            )
            if resp.status_code == 200:
                break
            _logo_logger.warning("OpenAI image error %s %d: %s", model, resp.status_code, resp.text[:500])
            try:
                code = resp.json().get("error", {}).get("code") or ""
            except Exception:
                code = ""
            if code not in ("model_not_found", "unsupported_model", "invalid_model"):
                break
        if resp.status_code != 200:
            try:
                err = resp.json().get("error", {})
            except Exception:
                err = {}
            if err.get("code") in ("moderation_blocked", "content_policy_violation"):
                return jsonify(error="OpenAI turned that description down. Try describing it a different way."), 400
            return jsonify(error=f"OpenAI error: {err.get('message') or resp.text[:300]}"), 502
        data = resp.json()
        b64_image = data["data"][0]["b64_json"]
    except Exception as exc:
        _logo_logger.warning("Logo generation failed: %s", exc, exc_info=True)
        return jsonify(error=f"Logo generation failed: {exc}"), 502

    # Save to disk
    import base64

    os.makedirs(LOGO_DIR, exist_ok=True)
    filename = f"team_{team_id}.png"
    filepath = os.path.join(LOGO_DIR, filename)
    with open(filepath, "wb") as f:
        f.write(base64.b64decode(b64_image))

    # Update DB
    team.logo_url = f"/leagues/{league_id}/team/{team_id}/logo"
    team.logo_prompt = user_prompt
    db.session.commit()

    return jsonify(ok=True, logo_url=team.logo_url, prompt=user_prompt)


@team_bp.route("/<int:league_id>/team/<int:team_id>/logo")
def team_logo(league_id, team_id):
    """Serve a team's crest. The generated PNG is 1024px and about 1MB, shown
    everywhere at 96px or less, so pages get a 384px WebP (tens of KB) made
    from it once and remade when the PNG changes. `?full=1` serves the PNG.
    The browser keeps it an hour; a regenerated crest shows within that."""
    filename = f"team_{team_id}.png"
    filepath = os.path.join(LOGO_DIR, filename)
    if not os.path.isfile(filepath):
        return "", 404
    if not request.args.get("full"):
        small = _crest_thumb(filepath)
        if small:
            return send_from_directory(LOGO_DIR, os.path.basename(small), mimetype="image/webp", max_age=3600)
    return send_from_directory(LOGO_DIR, filename, mimetype="image/png", max_age=3600)


CREST_PX = 384


def _crest_thumb(png_path):
    """Path of the small WebP for a crest PNG, made if missing or older than
    the PNG. None when it cannot be made (no Pillow, bad file): the caller
    serves the PNG."""
    out = png_path[:-4] + f".{CREST_PX}.webp"
    try:
        if os.path.isfile(out) and os.path.getmtime(out) >= os.path.getmtime(png_path):
            return out
        from PIL import Image
        with Image.open(png_path) as im:
            im = im.convert("RGBA")
            im.thumbnail((CREST_PX, CREST_PX), Image.LANCZOS)
            tmp = out + ".tmp"
            im.save(tmp, "WEBP", quality=88, method=6)
        os.replace(tmp, out)
        return out
    except Exception:
        _logo_logger.warning("Crest thumbnail failed for %s", png_path, exc_info=True)
        return None
