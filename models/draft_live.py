"""Live draft session management: creation, pick order, making picks, auto-pick, queues."""

from models import timefmt
import threading
from datetime import datetime, timezone

from models.database import (
    db, DraftSession, DraftPick, DraftQueue,
    FantasyTeam, FantasyRoster, AflPlayer, League,
    LeaguePositionSlot, LongTermInjury,
)

# Thread lock for SQLite concurrency safety during picks
_pick_lock = threading.Lock()


def team_list_size(league, team_id):
    """Active list size for the squad cap: roster players minus approved LTIL.
    Mirrors the canonical rule in team.py / trade_manager / delist enforcement."""
    roster_ids = {
        r.player_id for r in FantasyRoster.query.filter_by(team_id=team_id, is_active=True).all()
    }
    ltil_ids = {
        lt.player_id for lt in LongTermInjury.query.filter_by(
            team_id=team_id, removed_at=None, year=league.season_year, status="approved"
        ).all()
    }
    return len(roster_ids - ltil_ids)


def team_is_full(league, team_id):
    cap = league.squad_size or 0
    return cap > 0 and team_list_size(league, team_id) >= cap


def _resolve_caps_and_completion(session):
    """After a pick/pass in a SUPPLEMENTAL draft: auto-pass the upcoming slots
    of any team that has hit its 45-man cap (excl. LTIL), then complete the
    session if no eligible slots remain or a full round of passes has elapsed
    (everyone full / everyone passed). Returns True if the draft completed.

    No-op for initial drafts (total_rounds == squad_size already bounds them)
    and mocks (no real rosters), so their behaviour is unchanged.
    """
    if is_dynamic(session):
        # The board follows the lists: a full club or one that passed simply
        # has no more slots. Done when nothing is left to come.
        rebalance(session)
        return slots_to_come(session.id) == 0
    if session.is_mock or session.draft_round_type != "supplemental":
        # Original rule: complete only when every slot is picked/passed.
        remaining = (
            DraftPick.query.filter_by(draft_session_id=session.id, player_id=None)
            .filter(DraftPick.is_pass == False).count()
        )
        return remaining == 0

    league = db.session.get(League, session.league_id)
    num_teams = FantasyTeam.query.filter_by(league_id=session.league_id).count() or 1
    now = datetime.now(timezone.utc)

    # Auto-pass the front of the queue while it belongs to a full team.
    while True:
        cur = (
            DraftPick.query.filter_by(draft_session_id=session.id, player_id=None)
            .filter(DraftPick.is_pass == False)
            .order_by(DraftPick.pick_number).first()
        )
        if not cur or not team_is_full(league, cur.team_id):
            break
        cur.is_pass = True
        cur.is_auto_pick = True
        cur.picked_at = now

    remaining = (
        DraftPick.query.filter_by(draft_session_id=session.id, player_id=None)
        .filter(DraftPick.is_pass == False).count()
    )
    # Complete ONLY when every slot is resolved. The auto-pass loop above stops
    # at the first NON-full team, so any remaining unresolved slot belongs to a
    # team that can still pick — the draft must keep going. (A "consecutive
    # passes" shortcut previously counted full-team auto-passes and ended the
    # draft early while an emptier team still had picks left. Voluntary passes
    # still resolve slots, so "everyone passed" → remaining==0 → complete.)
    return remaining == 0


def status_after_draft(league):
    """Where the league goes when a draft ends.

    The initial draft opens the season. A draft held in the off-season hands
    the league back to its off-season: the year only changes through
    season_rollover.start_new_season, which refuses a league that is not in it.
    """
    from models.database import SeasonConfig
    cfg = SeasonConfig.query.filter_by(
        league_id=league.id, year=league.season_year).first()
    if cfg and cfg.season_phase == "offseason":
        return "offseason"
    return "active"


def close_delists_for_draft(league_id):
    """Shut any open delist period: the draft has started. The deadline is
    the draft itself, so this never checks who has or has not finished; a team
    still over its number simply has fewer picks to use."""
    from models.database import DelistPeriod
    closed = 0
    for period in DelistPeriod.query.filter_by(league_id=league_id, status="open").all():
        period.status = "closed"
        closed += 1
    # The trade window shuts with it: a deal done mid-draft would move picks
    # the board has already been built from.
    from models.database import SeasonConfig
    league = db.session.get(League, league_id)
    cfg = SeasonConfig.query.filter_by(
        league_id=league_id, year=league.season_year).first() if league else None
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if cfg and cfg.off_trade_window_close and cfg.off_trade_window_close > now:
        cfg.off_trade_window_close = now
    return closed


def team_quotas(league):
    """team_id -> how many players the club can draft: its open list spots,
    squad cap minus the list (approved LTIL players do not count). There is
    no set number of delistings or picks; a club drafts up to the cap."""
    cap = league.squad_size or 0
    return {
        t.id: max(0, cap - team_list_size(league, t.id))
        for t in FantasyTeam.query.filter_by(league_id=league.id).all()
    }


def trim_to_quota(slots, quotas):
    """Keep each club's first N slots in pick order, N = its open spots.
    A club with four spots gets four picks; one with seven gets seven, the
    extra rounds run with only the clubs that still have room. Traded and
    added picks count toward the same number, earliest first."""
    used = {}
    kept = []
    for slot in slots:
        tid = slot["team_id"]
        if used.get(tid, 0) >= quotas.get(tid, 0):
            continue
        used[tid] = used.get(tid, 0) + 1
        kept.append(slot)
    return kept


def supplemental_slots(league):
    """(draft_type, total_rounds, slots) for a supplemental draft held now."""
    from models.database import SeasonConfig
    from models.draft_picks import ensure_future_picks, read_plan, build_slots

    quotas = team_quotas(league)
    total_rounds = max(quotas.values()) if quotas else 0

    plan = read_plan(SeasonConfig.query.filter_by(
        league_id=league.id, year=league.season_year).first())
    # "drafting" here means a draft that was scheduled in the off-season and
    # has just been started, so the phase on the season config decides.
    offseason = status_after_draft(league) == "offseason"
    if offseason:
        ensure_future_picks(league.id)
        comp_rounds = [c["round"] for c in plan["draft_compensation"]]
        total_rounds = max([total_rounds] + comp_rounds)
    slots = []
    if total_rounds > 0:
        slots = trim_to_quota(
            build_slots(league.id, league.season_year, plan, total_rounds, offseason), quotas)
        total_rounds = max((s["round"] for s in slots), default=0)
    return plan["draft_style"], total_rounds, slots


def is_dynamic(session):
    """A real supplemental draft: its board follows the lists. Mocks and the
    initial draft keep their fixed boards."""
    return bool(session) and not session.is_mock and session.draft_round_type == "supplemental"


def _row_key(r):
    # A pass shares its number with the selection after it (passes do not use
    # up a number), and it came first.
    return (r.pick_number, 0 if r.is_pass else 1, r.id or 0)


def ordered_rows(session_id):
    """(resolved, to_come): made picks and passes in the order they happened,
    then the slots still to come in pick order."""
    rows = DraftPick.query.filter_by(draft_session_id=session_id).all()
    resolved = sorted((r for r in rows if r.player_id is not None or r.is_pass), key=_row_key)
    to_come = sorted((r for r in rows if r.player_id is None and not r.is_pass), key=_row_key)
    return resolved, to_come


def _plan_to_come(session, league, resolved):
    """The slots still to come, in order, from how things stand right now.

    Each club drafts until its list is full (its open spots now, the players it
    has already taken this draft are on its list). A club that has passed has
    no more picks. The order is the year's plan (reverse ladder, traded and
    added picks), each club using its own earliest slots: the slots it has
    already used are the first ones it had, the rest follow.
    """
    from models.database import SeasonConfig
    from models.draft_picks import read_plan, build_slots

    quotas = team_quotas(league)
    done, passed = {}, set()
    for r in resolved:
        done[r.team_id] = done.get(r.team_id, 0) + 1
        if r.is_pass:
            passed.add(r.team_id)
    wanted = {tid: done.get(tid, 0) + (0 if tid in passed else open_spots)
              for tid, open_spots in quotas.items()}
    if not any(wanted.values()):
        return [], None

    plan = read_plan(SeasonConfig.query.filter_by(
        league_id=league.id, year=league.season_year).first())
    offseason = status_after_draft(league) == "offseason"
    comp_rounds = [c["round"] for c in plan["draft_compensation"]] if offseason else []
    need = max(wanted.values())
    rounds = max([need] + comp_rounds)
    # A club that traded picks away needs extra rounds to reach its number.
    while True:
        slots = build_slots(league.id, league.season_year, plan, rounds, offseason)
        have = {}
        for s in slots:
            have[s["team_id"]] = have.get(s["team_id"], 0) + 1
        if all(have.get(t, 0) >= w for t, w in wanted.items()) or rounds >= need + 12:
            break
        rounds += 1

    used = {}
    to_come = []
    for s in trim_to_quota(slots, wanted):
        t = s["team_id"]
        used[t] = used.get(t, 0) + 1
        if used[t] > done.get(t, 0):
            to_come.append(s)
    return to_come, plan["draft_style"]


def rebalance(session):
    """Bring a live (or scheduled) supplemental draft's board into line with
    the lists, the passes and the picks made. Rewrites only the slots still to
    come, then numbers every row: selections count 1, 2, 3...; a pass takes
    no number (it shows the number of the selection after it).

    The caller holds _pick_lock and commits. Returns True if anything moved.
    """
    if not is_dynamic(session) or session.status not in ("scheduled", "in_progress", "paused"):
        return False
    league = db.session.get(League, session.league_id)
    if not league:
        return False
    db.session.flush()   # a pick just made must count on its club's list
    if session.status == "scheduled":
        from models.draft_picks import ensure_future_picks
        ensure_future_picks(league.id)

    resolved, rows = ordered_rows(session.id)
    before = [(r.id, r.pick_number, r.draft_round, r.team_id, r.original_team_id, r.label)
              for r in resolved + rows]
    plan, style = _plan_to_come(session, league, resolved)

    kept = []
    for i, slot in enumerate(plan):
        if i < len(rows):
            row = rows[i]
        else:
            row = DraftPick(draft_session_id=session.id, pick_number=0, draft_round=slot["round"],
                            team_id=slot["team_id"])
            db.session.add(row)
        row.draft_round = slot["round"]
        row.team_id = slot["team_id"]
        row.original_team_id = slot["original_team_id"]
        row.label = slot["label"]
        kept.append(row)
    for row in rows[len(plan):]:
        db.session.delete(row)

    n = 0
    for r in resolved:
        if r.is_pass:
            r.pick_number = n + 1
        else:
            n += 1
            r.pick_number = n
    for row in kept:
        n += 1
        row.pick_number = n
    db.session.flush()

    rounds = [r.draft_round for r in resolved] + [r.draft_round for r in kept]
    session.total_rounds = max(rounds) if rounds else 0
    if session.status == "scheduled" and style:
        session.draft_type = style
    after = [(r.id, r.pick_number, r.draft_round, r.team_id, r.original_team_id, r.label)
             for r in resolved + kept]
    return before != after


def slots_to_come(session_id):
    return (DraftPick.query.filter_by(draft_session_id=session_id, player_id=None)
            .filter(DraftPick.is_pass == False).count())


def sync_scheduled_board(session):
    """Before the start, the board follows the lists: a delisting, a trade
    or an LTIL changes how many picks a club has and where. Called whenever
    the room or its state is loaded. Writes only when something moved."""
    if not is_dynamic(session) or session.status != "scheduled":
        return False
    with _pick_lock:
        db.session.refresh(session)
        changed = rebalance(session)
        if changed:
            db.session.commit()
        else:
            db.session.rollback()
        return changed


def refresh_supplemental_slots(session):
    """Kept for callers: rebuild the board from today's lists."""
    return rebalance(session)


def create_draft_session(league_id, supplemental=False, total_rounds_override=None,
                         is_mock=False):
    """Create a draft session with all pick slots pre-generated.
    Returns (session, None) on success or (None, error_msg) on failure.
    """
    league = db.session.get(League, league_id)
    if not league:
        return None, "League not found."

    if not is_mock:
        if not supplemental:
            # Check if initial session already exists
            existing = DraftSession.query.filter_by(
                league_id=league_id, draft_round_type="initial", is_mock=False,
            ).first()
            if existing:
                return None, "Draft session already exists for this league."
        else:
            # Check that initial draft is completed
            initial = DraftSession.query.filter_by(
                league_id=league_id, draft_round_type="initial", is_mock=False,
            ).first()
            if not initial or initial.status != "completed":
                return None, "Initial draft must be completed before scheduling a supplemental draft."
            # Check no active supplemental draft
            active_supp = DraftSession.query.filter_by(
                league_id=league_id, draft_round_type="supplemental", is_mock=False,
            ).filter(DraftSession.status.notin_(["completed"])).first()
            if active_supp:
                return None, "A supplemental draft is already in progress."

    teams = FantasyTeam.query.filter_by(league_id=league_id).order_by(FantasyTeam.draft_order).all()
    if not teams:
        return None, "No teams in the league."

    if supplemental and not is_mock:
        # No fixed round cap on supplemental drafts — generate enough rounds for
        # the emptiest team to fill to the squad cap. The squad-cap auto-pass and
        # the all-pass auto-end terminate the draft, not the round count.
        quotas = team_quotas(league)
        total_rounds = max(quotas.values()) if quotas else 0
        if total_rounds <= 0:
            return None, "Every team is already at the squad cap, no supplemental picks available."
    else:
        total_rounds = total_rounds_override or league.squad_size

    # Supplemental drafts follow the year's draft plan (order basis, linear
    # or snake, added picks); the off-season one also honours traded picks.
    real_supp = supplemental and not is_mock
    offseason_draft = real_supp and league.status == "offseason"
    slots = None
    draft_type = league.draft_type
    if real_supp:
        from models.database import SeasonConfig
        from models.draft_picks import ensure_future_picks, read_plan, build_slots
        plan = read_plan(SeasonConfig.query.filter_by(
            league_id=league_id, year=league.season_year).first())
        draft_type = plan["draft_style"]
        if offseason_draft:
            ensure_future_picks(league_id)
            comp_rounds = [c["round"] for c in plan["draft_compensation"]]
            total_rounds = max([total_rounds] + comp_rounds)
        slots = trim_to_quota(
            build_slots(league_id, league.season_year, plan, total_rounds, offseason_draft), quotas)
        total_rounds = max((s["round"] for s in slots), default=total_rounds)

    session = DraftSession(
        league_id=league_id,
        draft_type=draft_type,
        draft_round_type="supplemental" if supplemental else "initial",
        pick_timer_secs=league.pick_timer_secs,
        total_rounds=total_rounds,
        is_mock=is_mock,
    )
    db.session.add(session)
    db.session.flush()

    if slots is None:
        slots = [
            {"round": rnd, "team_id": team.id, "original_team_id": team.id, "label": None}
            for rnd in range(1, total_rounds + 1)
            for team in _get_round_order(teams, rnd, league.draft_type)
        ]
    for pick_number, slot in enumerate(slots, 1):
        db.session.add(DraftPick(
            draft_session_id=session.id,
            pick_number=pick_number,
            draft_round=slot["round"],
            team_id=slot["team_id"],
            original_team_id=slot["original_team_id"],
            label=slot["label"],
        ))

    db.session.commit()
    return session, None


def _get_round_order(teams, round_num, draft_type):
    """Return team order for a given round. Snake reverses odd/even rounds."""
    if draft_type == "snake" and round_num % 2 == 0:
        return list(reversed(teams))
    return list(teams)


def get_draft_state(session_id):
    """Get the full current state of a draft session for client sync."""
    session = db.session.get(DraftSession, session_id)
    if not session:
        return None

    resolved, to_come = ordered_rows(session_id)
    picks = resolved + to_come          # draft order; seq = place in it
    seq_of = {p.id: i + 1 for i, p in enumerate(picks)}
    current_pick = to_come[0] if to_come else None

    # Get teams
    teams = FantasyTeam.query.filter_by(league_id=session.league_id).order_by(FantasyTeam.draft_order).all()
    order_of = {t.id: t.draft_order for t in teams}
    if session.draft_round_type == "supplemental":
        # Supplemental drafts run in their own (reverse-ladder) order: read it
        # off round one rather than the initial draft's order.
        first = [p.original_team_id or p.team_id for p in picks
                 if p.draft_round == 1 and not p.label]
        order_of = {tid: i + 1 for i, tid in enumerate(first)}
        teams.sort(key=lambda t: order_of.get(t.id, 99))

    def _via(p):
        if p.original_team_id and p.original_team_id != p.team_id and p.original_team:
            return p.original_team.name
        return None

    # Picked player IDs
    picked_ids = {p.player_id for p in picks if p.player_id is not None}
    from models.team_identity import team_accent

    # Timer remaining (imported lazily to avoid circular imports)
    try:
        from sockets.draft_events import get_timer_remaining
        timer_remaining = get_timer_remaining(session_id)
    except ImportError:
        timer_remaining = None

    return {
        "session_id": session.id,
        "league_id": session.league_id,
        "status": session.status,
        "draft_type": session.draft_type,
        "draft_round_type": session.draft_round_type,
        "is_mock": session.is_mock,
        "pick_timer_secs": session.pick_timer_secs,
        "timer_remaining": timer_remaining,
        "current_pick": current_pick.pick_number if current_pick else None,
        "current_pick_id": current_pick.id if current_pick else None,
        "current_seq": seq_of[current_pick.id] if current_pick else None,
        "current_round": current_pick.draft_round if current_pick else session.total_rounds,
        "current_team_id": current_pick.team_id if current_pick else None,
        "current_team_name": current_pick.team.name if current_pick else None,
        "current_via_team_name": _via(current_pick) if current_pick else None,
        "current_label": current_pick.label if current_pick else None,
        "total_rounds": session.total_rounds,
        # Selections only: a pass is not a pick.
        "total_picks": len([p for p in picks if not p.is_pass]),
        "picks_made": len([p for p in resolved if p.player_id is not None]),
        "teams": [{"id": t.id, "name": t.name, "owner_id": t.owner_id,
                    "logo": t.logo_url, "accent": team_accent(t),
                    "draft_order": order_of.get(t.id, t.draft_order)} for t in teams],
        # Every slot still to come, in order: the strip shows who is next and
        # the draft board draws every empty slot.
        "upcoming": [
            {"seq": seq_of[p.id], "pick_number": p.pick_number, "round": p.draft_round,
             "team_id": p.team_id, "via_team_name": _via(p), "label": p.label}
            for p in to_come
        ],
        "pick_history": [
            {
                "seq": seq_of[p.id],
                "pick_number": p.pick_number,
                "round": p.draft_round,
                "team_id": p.team_id,
                "team_name": p.team.name,
                "via_team_name": _via(p),
                "label": p.label,
                "player_id": p.player_id,
                "player_name": p.player.name if p.player else None,
                "player_position": p.player.position if p.player else None,
                "player_afl_team": p.player.afl_team if p.player else None,
                "player_rating": p.player.rating if p.player else None,
                "player_potential": p.player.potential if p.player else None,
                "player_age": p.player.age if p.player else None,
                "player_sc_avg": p.player.sc_avg if p.player else None,
                "is_auto_pick": p.is_auto_pick,
                "is_pass": p.is_pass,
            }
            for p in resolved
        ],
        "picked_player_ids": list(picked_ids),
    }


def start_draft(session_id):
    """Move draft status to in_progress."""
    with _pick_lock:
        return _start_draft(session_id)


def _start_draft(session_id):
    session = db.session.get(DraftSession, session_id)
    if not session:
        return None, "Session not found."
    if session.status not in ("scheduled", "paused"):
        return None, f"Cannot start draft in '{session.status}' status."

    first_start = session.status == "scheduled"
    if first_start and not session.is_mock and session.draft_round_type == "supplemental":
        # The draft may have been scheduled days ago. Lists and pick ownership
        # have moved since (delists, trades), so the board is rebuilt from how
        # things stand now, and delistings shut: nobody cuts a player once the
        # room is open.
        close_delists_for_draft(session.league_id)
        refresh_supplemental_slots(session)

    session.status = "in_progress"
    session.started_at = session.started_at or datetime.now(timezone.utc)
    # Update league status (skip for mock drafts)
    if not session.is_mock:
        league = db.session.get(League, session.league_id)
        if league:
            league.status = "drafting"

    # Skip any teams already at the 45-man cap so the clock starts on a team
    # that can actually pick; complete immediately if everyone is already full.
    if _resolve_caps_and_completion(session):
        session.status = "completed"
        session.completed_at = datetime.now(timezone.utc)
        if not session.is_mock:
            league = db.session.get(League, session.league_id)
            if league:
                league.status = status_after_draft(league)
    db.session.commit()
    return session, None


def pause_draft(session_id):
    """Pause an in-progress draft."""
    session = db.session.get(DraftSession, session_id)
    if not session or session.status != "in_progress":
        return None, "Draft is not in progress."
    session.status = "paused"
    db.session.commit()
    return session, None


def resume_draft(session_id):
    """Resume a paused draft."""
    session = db.session.get(DraftSession, session_id)
    if not session or session.status != "paused":
        return None, "Draft is not paused."
    session.status = "in_progress"
    db.session.commit()
    return session, None


def current_slot(session_id):
    """The slot on the clock: first still to come in pick order."""
    _, to_come = ordered_rows(session_id)
    return to_come[0] if to_come else None


MOVED_ON = "That pick has already been made. The board has moved on."


def make_pick(session_id, player_id, is_auto=False, expected_pick_id=None):
    """Make a draft pick. Thread-safe with lock.
    expected_pick_id: the slot the caller saw on the clock. If the board has
    moved on since (another pick landed, the timer fired), nothing happens,
    so a player can never land on the wrong club.
    Returns (pick, None) on success or (None, error_msg) on failure.
    """
    with _pick_lock:
        session = db.session.get(DraftSession, session_id)
        if not session or session.status != "in_progress":
            return None, "Draft is not in progress."
        # Refresh to get latest DB state inside the lock
        db.session.refresh(session)
        if session.status != "in_progress":
            return None, "Draft is not in progress."

        current_pick = current_slot(session_id)
        if not current_pick:
            return None, "All picks have been made."
        if expected_pick_id is not None and current_pick.id != expected_pick_id:
            return None, MOVED_ON

        # Squad cap: a team at its 45-man limit (excl. LTIL) cannot add more.
        if not session.is_mock and session.draft_round_type == "supplemental":
            _lg = db.session.get(League, session.league_id)
            if _lg and team_is_full(_lg, current_pick.team_id):
                return None, "This team's list is full (45), pass instead."

        # Verify player is available
        already_picked = db.session.query(DraftPick.player_id).filter(
            DraftPick.draft_session_id == session_id,
            DraftPick.player_id.isnot(None),
        ).all()
        picked_ids = {row[0] for row in already_picked}
        if player_id in picked_ids:
            return None, "Player has already been picked."

        # Defensive: never draft a player already on an active roster in this
        # league (owned via initial draft/trades) — that would create a
        # duplicate fantasy_roster row and crash the pick.
        if not session.is_mock:
            owned = db.session.query(FantasyRoster.id).join(
                FantasyTeam, FantasyRoster.team_id == FantasyTeam.id
            ).filter(
                FantasyTeam.league_id == session.league_id,
                FantasyRoster.player_id == player_id,
                FantasyRoster.is_active == True,
            ).first()
            if owned:
                return None, "That player is already on a roster."

        # Verify player exists
        player = db.session.get(AflPlayer, player_id)
        if not player:
            return None, "Player not found."
        if player.is_former:
            return None, f"{player.name} is no longer on an AFL list."

        # Make the pick
        current_pick.player_id = player_id
        current_pick.is_auto_pick = is_auto
        current_pick.picked_at = datetime.now(timezone.utc)

        # Add to fantasy roster (skip for mock drafts)
        if not session.is_mock:
            acquired = "supplemental" if session.draft_round_type == "supplemental" else "draft"
            roster_entry = FantasyRoster(
                team_id=current_pick.team_id,
                player_id=player_id,
                acquired_via=acquired,
            )
            db.session.add(roster_entry)

        # Remove from all queues
        DraftQueue.query.filter_by(player_id=player_id).delete()

        # Auto-pass full teams + decide completion (cap-aware for supplementals).
        is_supplemental = session.draft_round_type == "supplemental"
        completed = _resolve_caps_and_completion(session)
        if completed:
            session.status = "completed"
            session.completed_at = datetime.now(timezone.utc)
            if not session.is_mock:
                league = db.session.get(League, session.league_id)
                if league:
                    league.status = status_after_draft(league)

        db.session.commit()

        # Notifications (after commit so data is persisted)
        if not session.is_mock:
            from models.notification_manager import create_notification
            player = db.session.get(AflPlayer, player_id)
            player_name = player.name if player else "Unknown"
            team = db.session.get(FantasyTeam, current_pick.team_id)
            team_name = team.name if team else "Unknown"

            # Supplemental pick notification
            if is_supplemental:
                all_teams = FantasyTeam.query.filter_by(league_id=session.league_id).all()
                for t in all_teams:
                    create_notification(
                        user_id=t.owner_id,
                        league_id=session.league_id,
                        notif_type="list_change",
                        title=f"{team_name} selected {player_name} (Supplemental Draft)",
                    )

            # Draft completed notification
            if completed:
                draft_label = "Supplemental draft" if is_supplemental else "Draft"
                all_teams = FantasyTeam.query.filter_by(league_id=session.league_id).all()
                for t in all_teams:
                    create_notification(
                        user_id=t.owner_id,
                        league_id=session.league_id,
                        notif_type="list_change",
                        title=f"{draft_label} completed",
                        body=timefmt.when(session.completed_at, year=True),
                    )

        return current_pick, None


def undo_pick(session_id):
    """Undo the last pick in the draft. Commissioner only.
    Returns (undone_pick, None) on success or (None, error_msg) on failure.
    """
    with _pick_lock:
        session = db.session.get(DraftSession, session_id)
        if not session or session.status not in ("in_progress", "paused"):
            return None, "Draft is not active."

        # The last pick or pass made
        resolved, _ = ordered_rows(session_id)
        last_pick = resolved[-1] if resolved else None
        if not last_pick:
            return None, "No picks to undo."

        player_id = last_pick.player_id
        player_name = last_pick.player.name if last_pick.player else "PASS"
        team_name = last_pick.team.name if last_pick.team else "Unknown"

        # Remove from roster if it was a real pick (not pass, not mock)
        if player_id and not session.is_mock:
            # Only the stint this pick created. An earlier stint with the
            # same club (drafted, delisted, drafted again) is history.
            made = (FantasyRoster.query
                    .filter_by(team_id=last_pick.team_id, player_id=player_id, is_active=True)
                    .order_by(FantasyRoster.id.desc()).first())
            if made:
                db.session.delete(made)

        # Reset the pick
        last_pick.player_id = None
        last_pick.is_auto_pick = False
        last_pick.is_pass = False
        last_pick.picked_at = None
        number = last_pick.pick_number

        # The club gets its slot back, and a pass undone gives it back the
        # rest of its picks: the board is laid out again.
        rebalance(session)
        db.session.commit()
        return {"pick_number": number, "player_name": player_name,
                "team_name": team_name}, None


def pass_pick(session_id, rest=False, expected_pick_id=None):
    """Pass on the current pick (supplemental drafts only).
    Marks the pick as passed (no player selected) and advances to next pick.
    In a supplemental draft a pass ENDS the club's draft: it has no more
    picks, the order closes up behind it, and its open list spots stay open
    for SSP signings once the draft is over. (rest is ignored there.)
    Returns (pick, None) on success or (None, error_msg) on failure.
    """
    with _pick_lock:
        session = db.session.get(DraftSession, session_id)
        if not session or session.status != "in_progress":
            return None, "Draft is not in progress."

        if session.draft_round_type != "supplemental":
            return None, "Passing is only allowed in supplemental drafts."

        current_pick = current_slot(session_id)
        if not current_pick:
            return None, "All picks have been made."
        if expected_pick_id is not None and current_pick.id != expected_pick_id:
            return None, MOVED_ON

        # Mark as passed
        current_pick.is_pass = True
        current_pick.picked_at = datetime.now(timezone.utc)
        if rest and not is_dynamic(session):
            for later in DraftPick.query.filter_by(
                    draft_session_id=session_id, team_id=current_pick.team_id, player_id=None
            ).filter(DraftPick.is_pass == False, DraftPick.id != current_pick.id).all():
                later.is_pass = True
                later.picked_at = current_pick.picked_at

        # Auto-pass full teams + decide completion (cap-aware for supplementals).
        completed = _resolve_caps_and_completion(session)
        if completed:
            session.status = "completed"
            session.completed_at = datetime.now(timezone.utc)
            if not session.is_mock:
                league = db.session.get(League, session.league_id)
                if league:
                    league.status = status_after_draft(league)

        db.session.commit()

        # Draft completed notification (via pass)
        if completed and not session.is_mock:
            from models.notification_manager import create_notification
            draft_label = "Supplemental draft" if session.draft_round_type == "supplemental" else "Draft"
            all_teams = FantasyTeam.query.filter_by(league_id=session.league_id).all()
            for t in all_teams:
                create_notification(
                    user_id=t.owner_id,
                    league_id=session.league_id,
                    notif_type="list_change",
                    title=f"{draft_label} completed",
                    body=timefmt.when(session.completed_at, year=True),
                )

        return current_pick, None


def end_draft(session_id):
    """End a draft early (commissioner action).

    Marks all remaining unpicked slots as passed and completes the session.
    Returns (session, None) on success or (None, error_msg) on failure.
    """
    with _pick_lock:
        session = db.session.get(DraftSession, session_id)
        if not session or session.status not in ("in_progress", "paused"):
            return None, "Draft is not active."

        # Mark all remaining unpicked slots as passed
        remaining_picks = (
            DraftPick.query
            .filter_by(draft_session_id=session_id, player_id=None)
            .filter(DraftPick.is_pass == False)
            .all()
        )
        now = datetime.now(timezone.utc)
        for pick in remaining_picks:
            if is_dynamic(session):
                db.session.delete(pick)   # never used, not a club's pass
            else:
                pick.is_pass = True
                pick.picked_at = now

        session.status = "completed"
        session.completed_at = now
        if not session.is_mock:
            league = db.session.get(League, session.league_id)
            if league:
                league.status = status_after_draft(league)

        # Clean up stale draft queues for all teams in this league
        team_ids = [t.id for t in FantasyTeam.query.filter_by(league_id=session.league_id).all()]
        if team_ids:
            DraftQueue.query.filter(DraftQueue.team_id.in_(team_ids)).delete(synchronize_session=False)

        db.session.commit()
        return session, None


def get_position_needs(league_id, session_id, team_id):
    """Calculate remaining position needs for a team during a draft.

    Returns dict with required/drafted counts, remaining picks, and blocked positions.
    A position is blocked when picking another player of that position would make it
    impossible to fill all required roster slots.
    """
    session = db.session.get(DraftSession, session_id)
    if is_dynamic(session):
        return _supplemental_needs(session, team_id)

    slots = LeaguePositionSlot.query.filter_by(league_id=league_id).all()

    # Sum required per position (on-field + position-specific bench, not flex/reserves)
    required = {}
    flex_count = 0
    for s in slots:
        code = s.position_code.upper()
        if code in ("FLEX", "UTIL", "BENCH"):
            flex_count += s.count
        else:
            required[code] = required.get(code, 0) + s.count

    # Get team's completed picks in this draft
    picks = (
        DraftPick.query
        .filter_by(draft_session_id=session_id, team_id=team_id)
        .filter(DraftPick.player_id.isnot(None))
        .all()
    )

    # Count drafted by primary position (first in "DEF/MID" etc.)
    drafted = {}
    north_count = 0
    for pick in picks:
        player = db.session.get(AflPlayer, pick.player_id)
        if player:
            if player.position:
                primary = player.position.split("/")[0].upper()
                drafted[primary] = drafted.get(primary, 0) + 1
            if player.afl_team == "North Melbourne":
                north_count += 1

    # Remaining position needs
    needs = {}
    for pos, req in required.items():
        needs[pos] = max(0, req - drafted.get(pos, 0))

    total_mandatory = sum(needs.values())

    # Remaining picks for this team
    remaining_picks = (session.total_rounds if session else 0) - len(picks)

    # Determine blocked positions
    blocked = set()
    if total_mandatory >= remaining_picks and remaining_picks > 0:
        # Every remaining pick must fill a mandatory need
        for pos in ("DEF", "MID", "FWD", "RUC"):
            if needs.get(pos, 0) == 0:
                blocked.add(pos)

    return {
        "required": required,
        "drafted": drafted,
        "needs": needs,
        "flex_count": flex_count,
        "total_mandatory": total_mandatory,
        "remaining_picks": remaining_picks,
        "blocked_positions": sorted(blocked),
        "north_count": north_count,
    }


def _supplemental_needs(session, team_id):
    """A supplemental draft tops up a list that is already ~40 strong, so no
    position is ever locked (the team-sheet minimums are for building a side
    from nothing). What a coach needs to see: his list by position and how
    many picks he has left."""
    league = db.session.get(League, session.league_id)
    ltil_ids = {
        lt.player_id for lt in LongTermInjury.query.filter_by(
            team_id=team_id, removed_at=None, year=league.season_year, status="approved").all()
    }
    by_pos = {"DEF": 0, "MID": 0, "FWD": 0, "RUC": 0}
    north = 0
    for r in FantasyRoster.query.filter_by(team_id=team_id, is_active=True).all():
        if r.player_id in ltil_ids or not r.player:
            continue
        primary = (r.player.position or "").split("/")[0].upper()
        if primary in by_pos:
            by_pos[primary] += 1
        if r.player.afl_team == "North Melbourne":
            north += 1
    left = (DraftPick.query.filter_by(draft_session_id=session.id, team_id=team_id, player_id=None)
            .filter(DraftPick.is_pass == False).count())
    return {
        "required": {}, "drafted": {}, "needs": {}, "flex_count": 0, "total_mandatory": 0,
        "remaining_picks": left, "blocked_positions": [], "north_count": north,
        "list_by_pos": by_pos, "list_size": team_list_size(league, team_id),
        "squad_size": league.squad_size or 0, "picks_left": left,
    }


def _player_position_allowed(player, blocked_positions):
    """Check if a player can be drafted given blocked positions.

    A multi-position player (e.g. DEF/MID) is allowed if ANY of their
    positions is not blocked.
    """
    if not blocked_positions:
        return True
    if not player.position:
        return True
    positions = [p.strip().upper() for p in player.position.split("/")]
    return any(pos not in blocked_positions for pos in positions)


def auto_pick(session_id, team_id, expected_pick_id=None):
    """Auto-pick for a team: use their queue first, then highest-ranked available player.
    Respects position limits — won't pick a position that would make it impossible
    to fill required roster slots.
    """
    session = db.session.get(DraftSession, session_id)
    if not session:
        return None, "No draft session."

    # A full team (45 excl. LTIL) can't add players — pass on their behalf so
    # the timer path always advances (never returns an error → never hangs).
    if not session.is_mock and session.draft_round_type == "supplemental":
        league = db.session.get(League, session.league_id)
        if league and team_is_full(league, team_id):
            return pass_pick(session_id, expected_pick_id=expected_pick_id)

    # Get position constraints
    pos_needs = get_position_needs(session.league_id, session_id, team_id)
    blocked = set(pos_needs["blocked_positions"])

    # Check queue first
    queue_entries = (
        DraftQueue.query
        .filter_by(team_id=team_id)
        .order_by(DraftQueue.priority)
        .all()
    )

    already_picked = db.session.query(DraftPick.player_id).filter(
        DraftPick.draft_session_id == session_id,
        DraftPick.player_id.isnot(None),
    ).all()
    unavailable = {row[0] for row in already_picked}
    # Supplemental: players already on ANY active roster in the league are
    # owned and can't be drafted again (mirror get_available_players). Without
    # this the fallback would grab a rostered star → duplicate roster row →
    # IntegrityError → the timer's auto-pick hangs the draft.
    if session.draft_round_type == "supplemental":
        rostered = db.session.query(FantasyRoster.player_id).join(
            FantasyTeam, FantasyRoster.team_id == FantasyTeam.id
        ).filter(
            FantasyTeam.league_id == session.league_id,
            FantasyRoster.is_active == True,
        ).all()
        unavailable.update(row[0] for row in rostered)

    for queue_entry in queue_entries:
        if queue_entry.player_id not in unavailable:
            player = db.session.get(AflPlayer, queue_entry.player_id)
            if player and _player_position_allowed(player, blocked):
                return make_pick(session_id, queue_entry.player_id, is_auto=True,
                                 expected_pick_id=expected_pick_id)

    # Fallback: highest draft_score available player respecting position limits
    query = AflPlayer.query.filter(AflPlayer.listed())
    if unavailable:
        query = query.filter(AflPlayer.id.notin_(unavailable))
    candidates = query.order_by(AflPlayer.draft_score.desc().nullslast()).limit(50).all()

    for player in candidates:
        if _player_position_allowed(player, blocked):
            return make_pick(session_id, player.id, is_auto=True, expected_pick_id=expected_pick_id)

    # If all blocked, fall back to any player (shouldn't happen in practice)
    if candidates:
        return make_pick(session_id, candidates[0].id, is_auto=True, expected_pick_id=expected_pick_id)

    # Nobody left to take: pass, so the clock never stalls on this club.
    if session.draft_round_type == "supplemental":
        return pass_pick(session_id, expected_pick_id=expected_pick_id)
    return None, "No players available for auto-pick."


def get_available_players(session_id, search=None, position=None, limit=None):
    """Get players not yet drafted in this session (all of them unless a
    limit is given). For supplemental drafts, also excludes players already
    on active rosters.
    """
    session = db.session.get(DraftSession, session_id)

    # Players picked in this session
    already_picked = db.session.query(DraftPick.player_id).filter(
        DraftPick.draft_session_id == session_id,
        DraftPick.player_id.isnot(None),
    ).all()
    picked_ids = {row[0] for row in already_picked}

    # For supplemental drafts, also exclude players on active rosters in this league
    if session and session.draft_round_type == "supplemental":
        rostered = db.session.query(FantasyRoster.player_id).join(
            FantasyTeam, FantasyRoster.team_id == FantasyTeam.id
        ).filter(
            FantasyTeam.league_id == session.league_id,
            FantasyRoster.is_active == True,
        ).all()
        picked_ids.update(row[0] for row in rostered)

    query = AflPlayer.query.filter(AflPlayer.listed())
    if picked_ids:
        query = query.filter(AflPlayer.id.notin_(picked_ids))
    if search:
        query = query.filter(AflPlayer.name.ilike(f"%{search}%"))
    if position:
        query = query.filter(AflPlayer.position.ilike(f"%{position}%"))

    query = query.order_by(AflPlayer.draft_score.desc().nullslast())
    if limit:
        query = query.limit(limit)
    return query.all()


def get_team_draft_picks(session_id, team_id):
    """Get all picks made by a specific team."""
    return (
        DraftPick.query
        .filter_by(draft_session_id=session_id, team_id=team_id)
        .filter(DraftPick.player_id.isnot(None))
        .order_by(DraftPick.pick_number)
        .all()
    )


# ── Queue management ────────────────────────────────────────────────


def set_queue(team_id, player_ids):
    """Set the draft queue for a team. Replaces any existing queue."""
    DraftQueue.query.filter_by(team_id=team_id).delete()
    for i, pid in enumerate(player_ids):
        entry = DraftQueue(team_id=team_id, player_id=pid, priority=i + 1)
        db.session.add(entry)
    db.session.commit()


def get_queue(team_id):
    """Get the draft queue for a team, ordered by priority."""
    return (
        DraftQueue.query
        .filter_by(team_id=team_id)
        .order_by(DraftQueue.priority)
        .all()
    )


def add_to_queue(team_id, player_id):
    """Add a player to the end of a team's queue (once: a second add is ignored)."""
    if DraftQueue.query.filter_by(team_id=team_id, player_id=player_id).first():
        return
    max_priority = db.session.query(db.func.max(DraftQueue.priority)).filter_by(team_id=team_id).scalar() or 0
    entry = DraftQueue(team_id=team_id, player_id=player_id, priority=max_priority + 1)
    db.session.add(entry)
    db.session.commit()


def remove_from_queue(team_id, player_id):
    """Remove a player from a team's queue."""
    DraftQueue.query.filter_by(team_id=team_id, player_id=player_id).delete()
    db.session.commit()


def randomize_draft_order(league_id):
    """Randomize the draft order for all teams in a league."""
    import random
    teams = FantasyTeam.query.filter_by(league_id=league_id).all()
    random.shuffle(teams)
    for i, team in enumerate(teams):
        team.draft_order = i + 1
    db.session.commit()
    return teams


# ── Mock draft helpers ─────────────────────────────────────────────


def restart_draft(league_id):
    """Delete the initial draft session, clear all drafted rosters, and reset league status.

    Only allowed before any fixture round has been scored.
    Returns (True, None) on success or (False, error_msg) on failure.
    """
    from models.database import Fixture

    # Check no fixtures have been played
    played = Fixture.query.filter_by(league_id=league_id).filter(
        Fixture.status == "completed"
    ).first()
    if played:
        return False, "Cannot restart draft, fixtures have already been played."

    # Find the initial draft session
    session = DraftSession.query.filter_by(
        league_id=league_id, draft_round_type="initial", is_mock=False,
    ).first()
    if not session:
        return False, "No draft session to restart."

    # Remove all roster entries that were added via draft for teams in this league
    team_ids = [t.id for t in FantasyTeam.query.filter_by(league_id=league_id).all()]
    if team_ids:
        FantasyRoster.query.filter(
            FantasyRoster.team_id.in_(team_ids),
            FantasyRoster.acquired_via.in_(("draft", "supplemental")),
        ).delete(synchronize_session="fetch")

    # Clear all draft queues for teams in this league
    if team_ids:
        DraftQueue.query.filter(DraftQueue.team_id.in_(team_ids)).delete(
            synchronize_session="fetch"
        )

    # Delete the draft session (cascade deletes picks)
    db.session.delete(session)

    # Also delete any supplemental sessions
    supps = DraftSession.query.filter_by(
        league_id=league_id, draft_round_type="supplemental", is_mock=False,
    ).all()
    for s in supps:
        db.session.delete(s)

    # Reset league status
    league = db.session.get(League, league_id)
    if league:
        league.status = "setup"

    db.session.commit()
    return True, None


def delete_mock_draft(session_id):
    """Delete a mock draft session and all its picks."""
    session = db.session.get(DraftSession, session_id)
    if not session or not session.is_mock:
        return False, "Not a mock draft session."
    db.session.delete(session)  # cascade deletes picks
    db.session.commit()
    return True, None


def reset_mock_draft(session_id):
    """Reset a mock draft: clear all picks and set status back to scheduled."""
    session = db.session.get(DraftSession, session_id)
    if not session or not session.is_mock:
        return None, "Not a mock draft session."
    # Clear all picks
    DraftPick.query.filter_by(draft_session_id=session_id).update(
        {"player_id": None, "is_auto_pick": False, "is_pass": False, "picked_at": None}
    )
    session.status = "scheduled"
    session.started_at = None
    session.completed_at = None
    db.session.commit()
    return session, None


def run_mock_auto_picks(session_id, user_team_id):
    """Auto-pick for all computer teams until it's the user's turn or draft is done.
    Returns list of picks made (for broadcasting).
    """
    picks_made = []
    for _ in range(500):  # safety limit
        session = db.session.get(DraftSession, session_id)
        if not session or session.status != "in_progress":
            break

        current_pick = (
            DraftPick.query
            .filter_by(draft_session_id=session_id, player_id=None)
            .order_by(DraftPick.pick_number)
            .first()
        )
        if not current_pick:
            break  # draft complete

        # Stop if it's the user's turn
        if current_pick.team_id == user_team_id:
            break

        # Auto-pick for this computer team
        pick, error = auto_pick(session_id, current_pick.team_id)
        if error or not pick:
            break

        picks_made.append({
            "pick_number": pick.pick_number,
            "round": pick.draft_round,
            "team_id": pick.team_id,
            "team_name": pick.team.name,
            "player_id": pick.player_id,
            "player_name": pick.player.name,
            "player_position": pick.player.position,
            "player_afl_team": pick.player.afl_team,
            "is_auto_pick": True,
        })

    return picks_made
