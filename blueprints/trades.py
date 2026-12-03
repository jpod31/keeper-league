"""Trade center blueprint: propose, respond, veto, comment, history."""

from models.draft_picks import pick_name
from models import timefmt
from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify
from flask_login import login_required, current_user

from models.database import db, League, FantasyTeam, FantasyRoster, Trade, FutureDraftPick, SeasonConfig
from blueprints import check_league_access
from models.trade_manager import (
    propose_trade, respond_to_trade, cancel_trade, veto_trade,
    add_comment, get_team_trades, get_league_trades,
)
from models.notification_manager import create_notification

trades_bp = Blueprint("trades", __name__, url_prefix="/leagues",
                      template_folder="../templates")


@trades_bp.route("/<int:league_id>/trades")
@login_required
def trade_center(league_id):
    league, user_team = check_league_access(league_id)
    if not league:
        flash("You don't have access to this league.", "warning")
        return redirect(url_for("leagues.league_list"))

    is_commissioner = league.commissioner_id == current_user.id

    # Get trades. Three audiences:
    #   - Pending: the user's own active offers (in + out). Private — a
    #     pending offer is only ever visible to the two parties.
    #   - Completed: the user's OWN accepted (finalised) trades.
    #   - History: ALL-league accepted trades — the public ledger.
    # Rejected / cancelled / vetoed / expired trades are NOT surfaced
    # league-wide (that was the privacy leak — previously `history` was
    # every non-pending trade, exposing other teams' declined offers).
    tab = request.args.get("tab", "pending")
    ACTIVE = ("pending", "agreed")
    if user_team:
        my_trades = get_team_trades(user_team.id)
        incoming = [t for t in my_trades if t.recipient_team_id == user_team.id and t.status in ACTIVE]
        outgoing = [t for t in my_trades if t.proposer_team_id == user_team.id and t.status in ACTIVE]
        completed = [t for t in my_trades if t.status == "accepted"]
    else:
        incoming = []
        outgoing = []
        completed = []

    all_trades = get_league_trades(league_id)
    # Public ledger: accepted trades only.
    history = [t for t in all_trades if t.status == "accepted"]

    if request.args.get("format") == "json":
        from config import TEAM_LOGOS

        # One resolver for both trade pages so their banners can't disagree.
        from models.window_state import get_trade_window
        window_label, trade_close = get_trade_window(league_id, league.season_year)

        def _ser_team(t):
            if not t:
                return None
            from models.team_identity import team_card
            return {**team_card(t), "logo_url": t.logo_url}

        def _ser_asset(a, t):
            if a.player_id and a.player:
                return {
                    "kind": "player",
                    "name": a.player.name,
                    "position": a.player.position or "",
                    "afl_team": a.player.afl_team or "",
                    "sc_avg": a.player.sc_avg or 0,
                    "from_team_id": a.from_team_id,
                }
            if a.future_pick_id and a.future_pick:
                return {
                    "kind": "pick",
                    "name": pick_name(a.future_pick),
                    "year": a.future_pick.year,
                    "round_number": a.future_pick.round_number,
                    "from_team_id": a.from_team_id,
                }
            return {"kind": "unknown", "name": "?", "from_team_id": a.from_team_id}

        def _ser_trade(t):
            proposer_id = t.proposer_team_id
            recipient_id = t.recipient_team_id
            assets = [_ser_asset(a, t) for a in (t.assets or [])]
            from_proposer = [a for a in assets if a["from_team_id"] == proposer_id]
            from_recipient = [a for a in assets if a["from_team_id"] == recipient_id]
            return {
                "id": t.id,
                "status": t.status,
                "proposer_team": _ser_team(t.proposer_team),
                "recipient_team": _ser_team(t.recipient_team),
                "asset_count": len(assets),
                "from_proposer": from_proposer,
                "from_recipient": from_recipient,
                "proposed_at": timefmt.when(t.proposed_at),
                "proposed_at_iso": (t.proposed_at.isoformat() + ("" if t.proposed_at.tzinfo else "+00:00")) if t.proposed_at else None,
                "intended_period": getattr(t, "intended_period", None),
            }

        return jsonify({
            "league": {"id": league.id, "name": league.name,
                       "trade_window_open": bool(league.trade_window_open),
                       "trade_close_at": trade_close,
                       "trade_window_label": window_label},
            "user_team": _ser_team(user_team),
            "is_commissioner": is_commissioner,
            "tab": tab,
            "team_logos": TEAM_LOGOS,
            "incoming": [_ser_trade(t) for t in incoming],
            "outgoing": [_ser_trade(t) for t in outgoing],
            "completed": [_ser_trade(t) for t in completed],
            "history": [_ser_trade(t) for t in history],
        })

    return render_template("trades/center.html",
                           league=league,
                           user_team=user_team,
                           is_commissioner=is_commissioner,
                           incoming=incoming,
                           outgoing=outgoing,
                           completed=completed,
                           history=history,
                           tab=tab)


def _countered_by(trade):
    """The offer that answered this one, if it was countered."""
    if trade.status != "countered":
        return None
    t = Trade.query.filter_by(counter_of_id=trade.id).order_by(Trade.id.desc()).first()
    return t.id if t else None


def _counter_json(trade_id, team_id):
    from models.trade_manager import counterable, counter_prefill
    t = counterable(trade_id, team_id)
    return counter_prefill(t) if t else None


@trades_bp.route("/<int:league_id>/trades/propose", methods=["GET", "POST"])
@login_required
def trade_propose(league_id):
    league = db.session.get(League, league_id)
    if not league:
        flash("League not found.", "warning")
        return redirect(url_for("leagues.league_list"))

    user_team = FantasyTeam.query.filter_by(league_id=league_id, owner_id=current_user.id).first()
    if not user_team:
        flash("You need a team to propose trades.", "warning")
        return redirect(url_for("leagues.dashboard", league_id=league_id))

    other_teams = FantasyTeam.query.filter(
        FantasyTeam.league_id == league_id,
        FantasyTeam.id != user_team.id
    ).all()

    if request.method == "POST":
        recipient_team_id = request.form.get("recipient_team_id", type=int)
        give_ids = [int(x) for x in request.form.getlist("give_player_ids") if x]
        receive_ids = [int(x) for x in request.form.getlist("receive_player_ids") if x]
        give_pick_ids = [int(x) for x in request.form.getlist("give_pick_ids") if x]
        receive_pick_ids = [int(x) for x in request.form.getlist("receive_pick_ids") if x]
        notes = request.form.get("notes", "").strip()
        intended_period = request.form.get("intended_period", "").strip() or None
        counter_of = request.form.get("counter_of", type=int)

        # The app sends format=json. It used to read any 200 as "sent", so an
        # offer the server refused (flashed and re-rendered) looked sent and
        # was never there.
        as_json = request.form.get("format") == "json"
        if not recipient_team_id:
            if as_json:
                return jsonify({"ok": False, "error": "Select a team to trade with."}), 400
            flash("Select a team to trade with.", "warning")
        elif not give_ids and not receive_ids and not give_pick_ids and not receive_pick_ids:
            if as_json:
                return jsonify({"ok": False, "error": "Select at least one player or draft pick to trade."}), 400
            flash("Select at least one player or draft pick to trade.", "warning")
        else:
            trade, error = propose_trade(
                league_id, user_team.id, recipient_team_id,
                give_ids, receive_ids, notes or None,
                give_pick_ids=give_pick_ids, receive_pick_ids=receive_pick_ids,
                intended_period=intended_period, counter_of=counter_of,
            )
            if error and as_json:
                return jsonify({"ok": False, "error": error}), 400
            if error:
                flash(error, "danger")
            else:
                # Notify recipient team owner
                recipient_team = db.session.get(FantasyTeam, recipient_team_id)
                if recipient_team:
                    create_notification(
                        user_id=recipient_team.owner_id,
                        league_id=league_id,
                        notif_type="trade_received",
                        title=(f"Counter offer from {user_team.name}" if trade.counter_of_id
                               else f"Trade offer from {user_team.name}"),
                        body=("They answered your offer with one of their own." if trade.counter_of_id
                              else "You have a new trade proposal to review."),
                        link=url_for("trades.trade_detail", league_id=league_id, trade_id=trade.id),
                        trade_id=trade.id,
                    )
                if as_json:
                    return jsonify({"ok": True, "trade_id": trade.id})
                flash("Trade proposed!", "success")
                return redirect(url_for("trades.trade_detail", league_id=league_id, trade_id=trade.id))

    # Get rosters for player selection
    my_roster = FantasyRoster.query.filter_by(team_id=user_team.id, is_active=True).all()
    my_players = [r.player for r in my_roster]

    # Future draft picks owned by user's team (only years not yet drafted)
    from models.draft_picks import ensure_future_picks, open_picks_query
    ensure_future_picks(league_id)
    my_picks = open_picks_query(league, user_team.id).all()

    if request.args.get("format") == "json":
        from config import TEAM_LOGOS
        from models.database import SeasonStanding
        from models.window_state import get_trade_window

        window_label, trade_close = get_trade_window(league_id, league.season_year)

        standings = {
            s.team_id: s for s in SeasonStanding.query.filter_by(
                league_id=league_id, year=league.season_year).all()
        }

        def _team_card(t):
            st = standings.get(t.id)
            return {
                "id": t.id, "name": t.name,
                "owner": t.owner.display_name if t.owner else "?",
                "logo_url": t.logo_url,
                "roster_count": FantasyRoster.query.filter_by(
                    team_id=t.id, is_active=True).count(),
                "record": (f"{st.wins}-{st.losses}" + (f"-{st.draws}" if st.draws else "")
                           ) if st else None,
                "percentage": round(st.percentage, 1) if st else None,
            }

        return jsonify({
            "league": {"id": league.id, "name": league.name,
                       "squad_size": league.squad_size},
            "user_team": {**_team_card(user_team)},
            "trade_window_open": bool(league.trade_window_open),
            "trade_close_at": trade_close,
            "trade_window_label": window_label,
            "team_logos": TEAM_LOGOS,
            "other_teams": [_team_card(t) for t in other_teams],
            "my_players": [
                {"id": p.id, "name": p.name,
                 "position": p.position or "",
                 "afl_team": p.afl_team or "",
                 "sc_avg": p.sc_avg or 0,
                 "age": p.age or 0,
                 "rating": p.rating}
                for p in my_players
            ],
            "my_picks": [
                {
                    "id": pk.id,
                    "year": pk.year,
                    "round_number": pk.round_number,
                    "name": pick_name(pk),
                    "original_team_id": pk.original_team_id,
                    "original_team": pk.original_team.name if pk.original_team else "?",
                    "is_own": pk.original_team_id == user_team.id,
                }
                for pk in my_picks
            ],
            # ?counter=<trade id>: the builder opens on that offer turned round.
            "counter": _counter_json(request.args.get("counter", type=int), user_team.id),
        })

    return render_template("trades/propose.html",
                           league=league,
                           user_team=user_team,
                           other_teams=other_teams,
                           my_players=my_players,
                           my_picks=my_picks,
                           trade_window_open=league.trade_window_open)


@trades_bp.route("/<int:league_id>/trades/<int:trade_id>")
@login_required
def trade_detail(league_id, trade_id):
    league, user_team = check_league_access(league_id)
    if not league:
        flash("You don't have access to this league.", "warning")
        return redirect(url_for("leagues.league_list"))

    trade = db.session.get(Trade, trade_id)
    if not trade or trade.league_id != league_id:
        flash("Trade not found.", "warning")
        return redirect(url_for("trades.trade_center", league_id=league_id))
    is_commissioner = league.commissioner_id == current_user.id
    is_recipient = user_team and trade.recipient_team_id == user_team.id
    is_proposer = user_team and trade.proposer_team_id == user_team.id

    # Privacy guard: only accepted (finalised) trades are public. A
    # pending / rejected / cancelled / vetoed / expired trade is visible
    # ONLY to the two parties and the commissioner — not the rest of the
    # league, and not via URL-guessing.
    if trade.status != "accepted" and not (is_recipient or is_proposer or is_commissioner):
        if request.args.get("format") == "json":
            return jsonify({"error": "This trade is private to the parties involved."}), 403
        flash("That trade is private to the teams involved.", "warning")
        return redirect(url_for("trades.trade_center", league_id=league_id))

    # Separate assets by direction and type
    giving_players = [a for a in trade.assets if a.from_team_id == trade.proposer_team_id and a.player_id]
    receiving_players = [a for a in trade.assets if a.from_team_id == trade.recipient_team_id and a.player_id]
    giving_picks = [a for a in trade.assets if a.from_team_id == trade.proposer_team_id and a.future_pick_id]
    receiving_picks = [a for a in trade.assets if a.from_team_id == trade.recipient_team_id and a.future_pick_id]

    if request.args.get("format") == "json":
        from config import TEAM_LOGOS

        def _ser_player_asset(a):
            p = a.player
            return {
                "player_id": p.id if p else None,
                "name": p.name if p else "?",
                "position": p.position if p else "",
                "sc_avg": p.sc_avg if p else 0,
                "afl_team": p.afl_team if p else "",
                "age": p.age if p else 0,
            }

        def _ser_pick_asset(a):
            fp = a.future_pick
            return {
                "id": fp.id if fp else None,
                "year": fp.year if fp else None,
                "round_number": fp.round_number if fp else None,
                "name": pick_name(fp) if fp else None,
                "short_name": pick_name(fp, with_year=False) if fp else None,
                "original_team_id": fp.original_team_id if fp else None,
                "original_team": fp.original_team.name if fp and fp.original_team else None,
                "from_team_id": a.from_team_id,
                "is_own": fp.original_team_id == a.from_team_id if fp else True,
            }

        def _ser_comment(c):
            return {
                "user_name": c.user.display_name if c.user else "?",
                "user_initial": (c.user.display_name[0].upper() if c.user and c.user.display_name else "?"),
                "comment": c.comment,
                "created_at": timefmt.when(c.created_at),
            }

        def _ser_team_full(t):
            if not t:
                return None
            return {
                "id": t.id,
                "name": t.name,
                "logo_url": t.logo_url,
                "owner": t.owner.display_name if t.owner else None,
            }

        return jsonify({
            "league": {"id": league.id, "name": league.name,
                       "trade_window_open": bool(league.trade_window_open)},
            "team_logos": TEAM_LOGOS,
            "trade": {
                "id": trade.id,
                "status": trade.status,
                "proposer_team": _ser_team_full(trade.proposer_team),
                "recipient_team": _ser_team_full(trade.recipient_team),
                "proposed_at": timefmt.when(trade.proposed_at),
                "review_deadline": timefmt.when(trade.review_deadline),
                "responded_at": timefmt.when(trade.responded_at),
                "intended_period": trade.intended_period,
                "notes": trade.notes,
                "veto_reason": trade.veto_reason,
                "counter_of_id": trade.counter_of_id,
                "countered_by_id": _countered_by(trade),
            },
            "giving": [_ser_player_asset(a) for a in giving_players],
            "receiving": [_ser_player_asset(a) for a in receiving_players],
            "giving_picks": [_ser_pick_asset(a) for a in giving_picks],
            "receiving_picks": [_ser_pick_asset(a) for a in receiving_picks],
            "comments": [_ser_comment(c) for c in (trade.comments or [])],
            "is_commissioner": is_commissioner,
            "is_recipient": bool(is_recipient),
            "is_proposer": bool(is_proposer),
        })

    return render_template("trades/detail.html",
                           league=league,
                           trade=trade,
                           giving=giving_players,
                           receiving=receiving_players,
                           giving_picks=giving_picks,
                           receiving_picks=receiving_picks,
                           is_commissioner=is_commissioner,
                           is_recipient=is_recipient,
                           is_proposer=is_proposer)


@trades_bp.route("/<int:league_id>/trades/<int:trade_id>/respond", methods=["POST"])
@login_required
def trade_respond(league_id, trade_id):
    resp = _trade_respond(league_id, trade_id)
    # The app sends format=json so it can show why an answer did not go
    # through (it used to refetch and say nothing). The messages are the
    # same ones a page form would flash.
    if request.form.get("format") == "json":
        from flask import get_flashed_messages
        msgs = get_flashed_messages(with_categories=True)
        bad = [m for c, m in msgs if c in ("danger", "warning")]
        return jsonify({"ok": not bad, "error": bad[0] if bad else None,
                        "message": msgs[-1][1] if msgs else None})
    return resp


def _trade_respond(league_id, trade_id):
    action = request.form.get("action")
    trade = db.session.get(Trade, trade_id)
    if not trade or trade.league_id != league_id:
        flash("Trade not found.", "warning")
        return redirect(url_for("trades.trade_center", league_id=league_id))
    # Only the club an offer was sent to can answer it, and only the club
    # that sent it can cancel it. This route used to take either from anyone.
    me = FantasyTeam.query.filter_by(league_id=league_id, owner_id=current_user.id).first()
    my_id = me.id if me else None
    if (action in ("accept", "reject") and my_id != trade.recipient_team_id) or \
            (action == "cancel" and my_id != trade.proposer_team_id):
        flash("That is not your trade to answer.", "danger")
        return redirect(url_for("trades.trade_detail", league_id=league_id, trade_id=trade_id))
    if action == "accept":
        _, error = respond_to_trade(trade_id, accept=True)
        if error:
            flash(error, "danger")
        else:
            if trade:
                create_notification(
                    user_id=trade.proposer_team.owner_id,
                    league_id=league_id,
                    notif_type="trade_accepted",
                    title=f"{trade.recipient_team.name} accepted your trade",
                    link=url_for("trades.trade_detail", league_id=league_id, trade_id=trade_id),
                    trade_id=trade_id,
                )
                # Notify all other league members about the completed trade
                from models.database import TradeAsset
                assets = TradeAsset.query.filter_by(trade_id=trade_id).all()
                outgoing = [a.player.name for a in assets if a.player and a.from_team_id == trade.proposer_team_id]
                incoming = [a.player.name for a in assets if a.player and a.from_team_id == trade.recipient_team_id]
                trade_summary = f"{trade.proposer_team.name} traded {', '.join(outgoing or ['picks'])} for {', '.join(incoming or ['picks'])}"
                other_teams = FantasyTeam.query.filter(
                    FantasyTeam.league_id == league_id,
                    FantasyTeam.id != trade.proposer_team_id,
                    FantasyTeam.id != trade.recipient_team_id,
                ).all()
                for t in other_teams:
                    create_notification(
                        user_id=t.owner_id,
                        league_id=league_id,
                        notif_type="list_change",
                        title="Trade completed",
                        body=trade_summary,
                        link=url_for("leagues.list_changes_page", league_id=league_id),
                    )
            flash("Trade accepted! Rosters have been updated.", "success")
    elif action == "reject":
        _, error = respond_to_trade(trade_id, accept=False)
        if error:
            flash(error, "danger")
        else:
            if trade:
                create_notification(
                    user_id=trade.proposer_team.owner_id,
                    league_id=league_id,
                    notif_type="trade_rejected",
                    title=f"{trade.recipient_team.name} rejected your trade",
                    link=url_for("trades.trade_detail", league_id=league_id, trade_id=trade_id),
                    trade_id=trade_id,
                )
            flash("Trade rejected.", "info")
    elif action == "cancel":
        _, error = cancel_trade(trade_id)
        if error:
            flash(error, "danger")
        else:
            flash("Trade cancelled.", "info")
    return redirect(url_for("trades.trade_detail", league_id=league_id, trade_id=trade_id))


@trades_bp.route("/<int:league_id>/trades/<int:trade_id>/veto", methods=["POST"])
@login_required
def trade_veto(league_id, trade_id):
    league = db.session.get(League, league_id)
    if not league or league.commissioner_id != current_user.id:
        flash("Only the commissioner can veto trades.", "warning")
        return redirect(url_for("trades.trade_detail", league_id=league_id, trade_id=trade_id))

    reason = request.form.get("reason", "").strip()
    trade = db.session.get(Trade, trade_id)
    _, error = veto_trade(trade_id, reason or None)
    if error:
        flash(error, "danger")
    else:
        # Notify both teams
        if trade:
            link = url_for("trades.trade_detail", league_id=league_id, trade_id=trade_id)
            for owner_id in (trade.proposer_team.owner_id, trade.recipient_team.owner_id):
                create_notification(
                    user_id=owner_id,
                    league_id=league_id,
                    notif_type="trade_vetoed",
                    title="Commissioner vetoed a trade",
                    body=reason[:100] if reason else None,
                    link=link,
                    trade_id=trade_id,
                )
        flash("Trade vetoed.", "warning")
    return redirect(url_for("trades.trade_detail", league_id=league_id, trade_id=trade_id))


@trades_bp.route("/<int:league_id>/trades/<int:trade_id>/comment", methods=["POST"])
@login_required
def trade_comment(league_id, trade_id):
    comment_text = request.form.get("comment", "").strip()
    if comment_text:
        add_comment(trade_id, current_user.id, comment_text)
    return redirect(url_for("trades.trade_detail", league_id=league_id, trade_id=trade_id))


@trades_bp.route("/<int:league_id>/trades/api/roster/<int:team_id>")
@login_required
def api_team_roster(league_id, team_id):
    """Get a team's roster for trade proposal UI."""
    league, user_team = check_league_access(league_id)
    if not league:
        return jsonify({"error": "Not a league member"}), 403
    roster = FantasyRoster.query.filter_by(team_id=team_id, is_active=True).all()
    return jsonify([{
        "id": r.player.id,
        "name": r.player.name,
        "position": r.player.position,
        "afl_team": r.player.afl_team,
        "sc_avg": r.player.sc_avg,
        "age": r.player.age,
        "rating": r.player.rating,
    } for r in roster])


@trades_bp.route("/<int:league_id>/trades/api/picks/<int:team_id>")
@login_required
def api_team_picks(league_id, team_id):
    """Get a team's future draft picks for trade proposal UI."""
    league, user_team = check_league_access(league_id)
    if not league:
        return jsonify({"error": "Not a league member"}), 403
    from models.draft_picks import ensure_future_picks, open_picks_query
    ensure_future_picks(league_id)
    picks = open_picks_query(league, team_id).all()
    return jsonify([{
        "id": p.id,
        "year": p.year,
        "round_number": p.round_number,
        "name": pick_name(p),
        "original_team": p.original_team.name if p.original_team else "?",
        "is_own": p.original_team_id == team_id,
    } for p in picks])
