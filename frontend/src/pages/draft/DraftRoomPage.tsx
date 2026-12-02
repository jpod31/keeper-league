import { useParams, Link, useNavigate } from 'react-router'
import { useState, useEffect, useLayoutEffect, useCallback, useRef, useMemo, Component, type ErrorInfo, type ReactNode } from 'react'
import { api } from '../../lib/api'
import { DraftSkeleton } from '../../components/ui/DraftSkeleton'
import { useSocket } from '../../hooks/useSocket'
import { useWishlist } from '../../hooks/useWishlist'
import { useLeague, useStatsYear } from '../../contexts/LeagueContext'
import { TeamCrest } from '../../components/draft/TeamCrest'
import { OutlookChip, type Outlook } from '../../components/draft/OutlookChip'
import { useOpenPlayer } from '../../components/squad/PlayerPopup'
import { clubVars, rgbOf, ratingTier as rtBand } from '../../lib/clubs'
import { ask, tell } from '../../components/ui/dialog'
import { DraftQueue, type QueueEntry } from '../../components/draft/DraftQueue'
import { DraftBoard, ClubHauls, type BoardSlot } from '../../components/draft/DraftBoard'
import { useWide } from '../../hooks/useWide'
import { usePageState } from '../../lib/pageMemory'

interface PickHistoryEntry {
  seq?: number
  pick_number: number
  round: number
  team_id: number
  team_name: string
  via_team_name?: string | null
  label?: string | null
  player_id: number | null
  player_name: string | null
  player_position: string | null
  player_afl_team: string | null
  player_rating?: number | null
  player_potential?: number | null
  player_age?: number | null
  is_auto_pick: boolean
  is_pass: boolean
}

interface DraftState {
  session_id: number
  league_id: number
  status: 'scheduled' | 'in_progress' | 'paused' | 'completed'
  draft_type: string
  draft_round_type: string
  is_mock: boolean
  pick_timer_secs: number
  timer_remaining: number | null
  current_pick: number | null
  current_pick_id?: number | null
  current_seq?: number | null
  current_round: number | null
  current_team_id: number | null
  current_team_name: string | null
  current_via_team_name?: string | null
  current_label?: string | null
  total_rounds: number
  total_picks: number
  picks_made: number
  teams: { id: number; name: string; owner_id: number; draft_order: number; logo?: string | null; accent?: string }[]
  /** Slots still to come, in order. */
  upcoming?: { seq: number; pick_number: number; round: number; team_id: number; via_team_name?: string | null; label?: string | null }[]
  pick_history: PickHistoryEntry[]
  picked_player_ids: number[]
}

interface DraftRoomData {
  league: { id: number; name: string; draft_type: string; pick_timer_secs: number }
  session: { id: number; status: string; draft_round_type: string; pick_timer_secs: number; scheduled_start: string | null }
  user_team: { id: number; name: string } | null
  is_commissioner: boolean
  can_restart: boolean
  user_weights: Record<string, number>
  has_custom_weights: boolean
  state: DraftState
}

interface DraftEmptyState {
  empty_state: true
  league: { id: number; name: string; draft_type: string; pick_timer_secs: number }
  is_commissioner: boolean
}

type DraftRoomResponse = DraftRoomData | DraftEmptyState

interface AvailablePlayer {
  id: number
  name: string
  position: string | null
  afl_team: string | null
  age: number | null
  sc_avg: number | null
  rating: number | null
  potential: number | null
  draft_score: number | null
  is_new?: boolean
  position_expected?: boolean
  outlook_ten?: number | null
}


interface PositionNeeds {
  drafted: Record<string, number>
  required: Record<string, number>
  needs: Record<string, number>
  blocked_positions: string[]
  north_count: number
  // supplemental draft: the club's list, and picks it has left
  list_by_pos?: Record<string, number>
  list_size?: number
  squad_size?: number
  picks_left?: number
}

interface ChatMessage {
  user_id?: number
  team_name: string
  message: string
  is_system?: boolean
  created_at?: string
}

const WEIGHT_KEYS: { key: string; label: string }[] = [
  { key: 'sc_average', label: 'SC Avg' },
  { key: 'age_factor', label: 'Longevity' },
  { key: 'positional_scarcity', label: 'Scarcity' },
  { key: 'trajectory', label: 'Trajectory' },
  { key: 'durability', label: 'Durability' },
  { key: 'rating_potential', label: 'Ceiling' },
]

const DRAFT_STYLE = `
/* === Draft room · Stadium ====================================== */

@keyframes draftPulse { 0%, 100% { opacity: 1; } 50% { opacity: .65; } }

/* Status pill on page header */
.conn-dot {
  display: inline-block;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #6db38a;
  box-shadow: 0 0 6px rgba(109,179,138,.5);
}
.conn-dot.off { background: #e07a6c; box-shadow: 0 0 6px rgba(224,122,108,.5); }
.draft-header-info { font-size: .8125rem; color: var(--kl-text-primary); letter-spacing: .02em; }

/* Available players card */
.draft-avail-tbl { width: 100%; font-size: .82rem; }
.draft-avail-tbl thead th {
  font-size: .8125rem !important;
  font-weight: 800 !important;
  letter-spacing: .06em !important;
  color: var(--kl-text-primary) !important;
  background: rgba(15,15,17,.7) !important;
  padding: 10px 12px !important;
  border-bottom: 1px solid rgba(220,218,231,.18) !important;
  text-transform: uppercase;
  position: sticky;
  top: 0;
  z-index: 2;
}
.draft-avail-tbl tbody td {
  padding: 8px 12px;
  font-size: .82rem;
  border-bottom: 1px solid rgba(220,218,231,.06);
  color: #ececf1;
  vertical-align: middle;
}
.draft-avail-tbl tbody tr { transition: background .14s; }
.draft-avail-tbl tbody tr:hover { background: rgba(81,78,95,.06); }
.draft-avail-tbl tbody tr:hover .player-name { color: #eae8f0; }
.draft-avail-tbl .player-name { font-weight: 600; color: #f5f5f7; white-space: nowrap; }
.draft-avail-tbl .stat-cell { font-weight: 700; font-variant-numeric: tabular-nums; font-feature-settings: "tnum" 1, "zero" 0; text-align: right; }
.draft-avail-tbl tbody tr.blocked { opacity: .45; }

/* Sortable headers */
.sortable-th { cursor: pointer; user-select: none; white-space: nowrap; transition: color .14s; }
.sortable-th:hover { color: #e8e7f0 !important; }
.sortable-th .sort-icon { display: inline-block; margin-left: 4px; font-size: .8125rem; opacity: .25; transition: opacity .14s, color .14s; }
.sortable-th.active-sort { color: #ececf1 !important; }
.sortable-th.active-sort .sort-icon { opacity: 1; color: #e4e3ed; }

/* Position chips, match Gameday DEF/MID/RUC/FWD palette */
.draft-pos-chip {
  display: inline-flex; align-items: center; justify-content: center;
  width: 36px; height: 22px; border-radius: 5px;
  font-size: .8125rem; font-weight: 800; letter-spacing: .06em; text-transform: uppercase;
  background: rgba(220,218,231,.1); border: 1px solid rgba(220,218,231,.18); color: #e8e7f0;
}
.draft-pos-chip.def { background: rgba(61,138,156,.14); color: #7ec0d3; border-color: rgba(61,138,156,.3); }
.draft-pos-chip.mid { background: rgba(81,78,95,.14); color: #e4e3ed; border-color: rgba(81,78,95,.3); }
.draft-pos-chip.ruc { background: rgba(221,219,232,.14); color: #e6e4ee; border-color: rgba(221,219,232,.3); }
.draft-pos-chip.fwd { background: rgba(184,90,74,.14); color: #e07a6c; border-color: rgba(184,90,74,.3); }

/* Rating / potential / draft-score numeric chips */
.draft-stat-chip {
  display: inline-flex; align-items: center; justify-content: center;
  min-width: 34px; height: 22px; padding: 0 7px; border-radius: 5px;
  font-size: .8125rem; font-weight: 800; font-variant-numeric: tabular-nums; font-feature-settings: "tnum" 1, "zero" 0;
  background: rgba(220,218,231,.1); border: 1px solid rgba(220,218,231,.18); color: #e8e7f0;
}
.draft-stat-chip.tier-elite { background: rgba(194,147,47,.2); color: #f0d27a; border-color: rgba(194,147,47,.45); box-shadow: 0 0 10px -2px rgba(194,147,47,.3); }
.draft-stat-chip.tier-good { background: rgba(81,78,95,.16); color: #e4e3ed; border-color: rgba(81,78,95,.35); }
.draft-stat-chip.tier-ok { background: rgba(221,219,232,.12); color: #e6e4ee; border-color: rgba(221,219,232,.3); }
.draft-stat-chip.tier-low { background: rgba(184,90,74,.1); color: #d68a7e; border-color: rgba(184,90,74,.25); }
.draft-stat-chip.tier-empty { color: var(--kl-text-primary); background: transparent; border-color: transparent; }
.draft-stat-chip.draft-score { background: rgba(81,78,95,.18); color: #eae8f0; border-color: rgba(81,78,95,.4); }

/* Position-need chips (sit above filter row) */
.draft-need-chip {
  display: inline-flex; align-items: center; gap: 4px;
  font-size: .8125rem; padding: 3px 9px; border-radius: 6px;
  font-weight: 700; letter-spacing: .04em;
  background: rgba(220,218,231,.1); border: 1px solid rgba(220,218,231,.18); color: #e8e7f0;
  font-variant-numeric: tabular-nums; font-feature-settings: "tnum" 1, "zero" 0;
}
.draft-need-chip.met { background: rgba(61,140,99,.12); color: #7dc99a; border-color: rgba(61,140,99,.3); }
.draft-need-chip.short { background: rgba(194,147,47,.12); color: #f0d27a; border-color: rgba(194,147,47,.3); }
.draft-need-chip.blocked { background: rgba(184,90,74,.14); color: #e07a6c; border-color: rgba(184,90,74,.36); }
.draft-need-chip.north { background: rgba(81,78,95,.12); color: #e4e3ed; border-color: rgba(81,78,95,.32); }

/* Filter row */
.draft-filter-input, .draft-filter-select {
  background: rgba(19,19,22,.55) !important;
  border: 1px solid rgba(220,218,231,.2) !important;
  color: #ececf1 !important;
  border-radius: 8px !important;
  padding: 7px 12px !important;
  font-size: .8125rem !important;
  height: auto !important;
}
.draft-filter-input:focus, .draft-filter-select:focus { border-color: rgba(81,78,95,.55) !important; outline: 0 !important; box-shadow: 0 0 0 2px rgba(81,78,95,.15) !important; }
.draft-filter-input::placeholder { color: var(--kl-text-primary); }

/* Values panel (weight sliders) */
.draft-values-panel {
  background: rgba(15,15,17,.6);
  border: 1px solid rgba(220,218,231,.16);
  border-radius: 10px;
  padding: 14px 16px;
  margin-bottom: 10px;
}
.draft-values-row { display: flex; align-items: center; gap: 12px; margin-bottom: 9px; }
.draft-values-row:last-of-type { margin-bottom: 4px; }
.draft-values-label { font-size: .8125rem; color: var(--kl-text-primary); font-weight: 700; letter-spacing: .04em; width: 68px; flex-shrink: 0; }
.draft-values-value { font-size: .8125rem; color: #e4e3ed; font-variant-numeric: tabular-nums; font-feature-settings: "tnum" 1, "zero" 0; min-width: 36px; text-align: right; font-weight: 700; }
.draft-values-foot { display: flex; justify-content: space-between; align-items: center; margin-top: 10px; padding-top: 10px; border-top: 1px solid rgba(220,218,231,.12); }
.draft-values-foot-meta { font-size: .8125rem; color: var(--kl-text-primary); }
.draft-values-foot-meta .custom { color: #7dc99a; font-weight: 700; }

input[type="range"].draft-slider {
  appearance: none;
  -webkit-appearance: none;
  flex: 1;
  height: 4px;
  background: rgba(220,218,231,.2);
  border-radius: 2px;
  outline: none;
}
input[type="range"].draft-slider::-webkit-slider-thumb {
  -webkit-appearance: none;
  width: 16px; height: 16px;
  border-radius: 50%;
  background: #514e5f;
  border: 2px solid #f5f5f7;
  cursor: pointer;
  box-shadow: 0 2px 6px rgba(0,0,0,.4);
}
input[type="range"].draft-slider::-moz-range-thumb {
  width: 16px; height: 16px;
  border-radius: 50%;
  background: #514e5f;
  border: 2px solid #f5f5f7;
  cursor: pointer;
}

/* === Draft room v6 (2026-12-01): stage, main panel with tabs, side with
   queue and chat. On desktop the page scrolls (pin, .dr-flow). === */
.dr-room .page-header { margin-bottom: 10px; }
.dr-title { display: flex; align-items: center; gap: 18px; flex-wrap: wrap; }
.dr-when { display: inline-flex; gap: 6px; align-items: center; }
.dr-when input { width: auto; padding: 5px 10px !important; }

.dr-stage { display: flex; align-items: center; gap: 20px; padding: 14px 18px; margin-bottom: 12px; min-height: 86px;
  border-radius: 8px; border: 1px solid var(--hair-2); position: relative; overflow: hidden;
  background: linear-gradient(100deg, rgba(var(--on), .24) 0%, rgba(var(--on), .07) 36%, var(--panel) 68%); }
.dr-stage.pre, .dr-stage.done { background: linear-gradient(100deg, rgba(var(--team), .2) 0%, rgba(var(--team), .05) 36%, var(--panel) 68%); }
.dr-stage.yours { border-color: #ffffff; box-shadow: inset 0 0 0 1px #ffffff; }
.dr-stage-id { display: flex; align-items: center; gap: 14px; flex: none; min-width: 0; }
.dr-stage-icon { width: 54px; height: 54px; border-radius: 8px; border: 1px solid var(--hair-2); flex: none;
  display: inline-flex; align-items: center; justify-content: center; font-size: 1.4rem; color: #ffffff; background: rgba(255,255,255,.04); }
.dr-stage-k { font-size: .8125rem; font-weight: 700; color: #ffffff; }
.dr-stage-big { font-size: 1.9rem; font-weight: 700; letter-spacing: -.03em; line-height: 1.1; color: #ffffff; font-variant-numeric: tabular-nums; white-space: nowrap; }
.dr-stage-via { font-size: .875rem; font-weight: 600; margin-left: 10px; letter-spacing: 0; }
.dr-stage-sub { font-size: .875rem; font-weight: 600; color: #ffffff; margin-top: 2px; }
.dr-next-strip { flex: 1; min-width: 0; display: flex; align-items: center; gap: 10px; }
.dr-next-k { flex: none; font-size: .8125rem; font-weight: 700; color: #ffffff; }
.dr-clock { flex: none; text-align: right; padding-left: 6px; }
.dr-clock-n { display: block; font-size: 2.8rem; font-weight: 600; letter-spacing: -.05em; line-height: 1; color: #ffffff; font-variant-numeric: tabular-nums; }
.dr-clock-n.urgent { color: #ff6b5e; animation: drUrgent 1s ease-in-out infinite; }
@keyframes drUrgent { 0%, 100% { color: #ff6b5e; } 50% { color: #ffc2bc; } }
.dr-clock-k { font-size: .875rem; font-weight: 700; color: #ffffff; }

.dr-grid { display: grid; grid-template-columns: minmax(0, 1fr) 380px; gap: 12px; min-height: 330px; }
/* Desktop: page scroll (see pin in the component) */
.dr-flow { align-items: start; }
.dr-flow .dr-main { overflow: clip; min-height: calc(100vh - var(--dr-stick, 65px) - 24px); }
.dr-flow .dr-main .dr-scroll { overflow: visible; flex: none; }
.dr-flow .draft-avail-tbl thead th { top: var(--dr-stick, 65px); background: #141417 !important; }
.dr-flow .dr-side { position: sticky; top: calc(var(--dr-stick, 65px) + 12px); height: calc(100vh - var(--dr-stick, 65px) - 24px); min-height: 330px; }
.dr-stage.stick { position: sticky; top: var(--dr-top, 65px); z-index: 6; background-color: var(--panel); }
@media (max-width: 1279.98px) { .dr-grid { grid-template-columns: minmax(0, 1fr) 344px; } }
.dr-panel { display: flex; flex-direction: column; min-height: 0; min-width: 0; background: var(--panel); border: 1px solid var(--hair-2); border-radius: 8px; overflow: hidden; }
.dr-side { display: flex; flex-direction: column; gap: 12px; min-height: 0; }
.dr-qpanel { flex: 1 1 56%; min-height: 140px; }
.dr-chatpanel { flex: 1 1 44%; min-height: 150px; }
.dr-chatpanel.shut { flex: none; min-height: 0; }
.dr-scroll { flex: 1; min-height: 0; overflow: auto; }
.dr-pad { padding: 12px; }

.dr-tabs { display: flex; gap: 2px; padding: 6px 8px 0; border-bottom: 1px solid var(--hair-2); overflow-x: auto; scrollbar-width: none; flex: none; }
.dr-tabs::-webkit-scrollbar { display: none; }
.dr-tabs > button { background: none; border: 0; border-bottom: 2px solid transparent; color: #ffffff; font-weight: 600; font-size: .9375rem;
  padding: 8px 12px 9px; display: inline-flex; align-items: center; gap: 8px; white-space: nowrap; border-radius: 6px 6px 0 0; }
.dr-tabs > button:hover { background: rgba(255,255,255,.04); }
.dr-tabs > button.on { border-bottom-color: #ffffff; font-weight: 700; }
.dr-tab-n { min-width: 22px; height: 20px; padding: 0 6px; border-radius: 4px; background: rgba(255,255,255,.12); color: #ffffff;
  display: inline-flex; align-items: center; justify-content: center; font-size: .8125rem; font-weight: 700; font-variant-numeric: tabular-nums; }
.dr-tab-n.hot { background: #f85149; }
.dr-tabs-tools { margin-left: auto; display: inline-flex; gap: 6px; align-items: center; padding-bottom: 6px; }

.dr-filters { display: flex; gap: 8px; padding: 10px 12px; flex-wrap: wrap; align-items: center; flex: none; }
.dr-search { flex: 1 1 160px; min-width: 130px; }
.dr-filters select { width: auto; }
.dr-filters-gap { flex: 1; }
.dr-btn { display: inline-flex; gap: 6px; align-items: center; height: 34px; padding: 0 12px; border-radius: 6px; border: 1px solid var(--hair-2);
  background: transparent; color: #ffffff; font-weight: 700; font-size: .8125rem; }
.dr-btn:hover:not(:disabled) { border-color: #ffffff; }
.dr-btn.on { background: #ffffff; color: #050506; border-color: #ffffff; }
.dr-btn:disabled { cursor: not-allowed; border-style: dashed; }
.dr-needs { display: flex; gap: 6px; flex-wrap: wrap; padding: 0 12px 10px; flex: none; }
.dr-values { margin: 0 12px 10px; }
.dr-qbtn { width: 30px; height: 28px; border-radius: 5px; border: 1px solid var(--hair-2); background: transparent; color: #ffffff; flex: none;
  display: inline-flex; align-items: center; justify-content: center; font-weight: 800; font-size: .8125rem; font-variant-numeric: tabular-nums; }
.dr-qbtn:hover { border-color: #ffffff; }
.dr-qbtn.on { background: var(--role-c, #e3b341); border-color: var(--role-c, #e3b341); color: #050506; }

/* Panel heads: queue and chat */
.dr-ph { display: flex; align-items: center; gap: 8px; padding: 8px 10px; border-bottom: 1px solid var(--hair-2); flex: none; min-height: 48px; }
.dr-ph-click { cursor: pointer; user-select: none; }
.dr-ph-click:hover { background: rgba(255,255,255,.03); }
.dr-ph-t { font-weight: 700; font-size: .9375rem; color: #ffffff; }
.dr-seg { display: inline-flex; border: 1px solid var(--hair-2); border-radius: 6px; overflow: hidden; flex: none; }
.dr-seg button { background: none; border: 0; color: #ffffff; font-weight: 700; font-size: .8125rem; padding: 5px 10px; display: inline-flex; align-items: center; gap: 6px; }
.dr-seg button.on { background: #ffffff; color: #050506; }
.dr-seg button.on .dr-tab-n { background: rgba(0,0,0,.1); color: #050506; }
.dr-mynext { margin-left: auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; font-size: .8125rem; font-weight: 700; color: #ffffff; white-space: nowrap; padding: 4px 8px; border-radius: 5px;
  background: rgba(var(--team), .2); border: 1px solid rgba(var(--team), .7); }
.dr-mynext.now { background: #ffffff; color: #050506; border-color: #ffffff; }
.dr-empty { padding: 18px 16px; font-size: .875rem; color: #ffffff; line-height: 1.5; text-align: center; }

/* Queue rows: rank, grip, player, position, rating, potential, action */
.drq { list-style: none; margin: 0; padding: 0; position: relative; }
.drq-row { display: grid; grid-template-columns: 20px 28px minmax(0, 1fr) 42px 34px 34px 30px; align-items: center; gap: 5px;
  padding: 5px 8px 5px 6px; border-bottom: 1px solid var(--hair); background: var(--panel); position: relative;
  transition: transform .18s cubic-bezier(.2, .8, .2, 1); }
.drq-row.wl { grid-template-columns: minmax(0, 1fr) 42px 34px 34px 30px; padding-left: 12px; }
.drq.is-dragging, .drq.is-dragging * { user-select: none; cursor: grabbing; }
.drq-row.lifted { transition: none; z-index: 3; background: #19191e; border-radius: 6px; box-shadow: 0 12px 28px rgba(0,0,0,.65), inset 0 0 0 1px rgba(255,255,255,.35); }
.drq-rank { font-weight: 700; font-size: .875rem; text-align: right; color: #ffffff; font-variant-numeric: tabular-nums; }
.drq-grip { width: 28px; height: 32px; padding: 0; border: 0; background: none; color: #ffffff; cursor: grab; touch-action: none;
  display: inline-flex; align-items: center; justify-content: center; border-radius: 5px; }
.drq-grip svg { width: 16px; height: 16px; fill: currentColor; }
.drq-grip:hover, .drq-grip:focus-visible { background: rgba(255,255,255,.1); outline: none; }
.drq-who { display: flex; align-items: center; gap: 8px; min-width: 0; padding: 0; border: 0; background: none; color: #ffffff; text-align: left; font-weight: 700; font-size: .875rem; line-height: 1.2; }
.drq-who:hover .drq-name { text-decoration: underline; text-underline-offset: 3px; }
.drq-who img, .drq-nologo { width: 20px; height: 20px; object-fit: contain; flex: none; }
.drq-name { min-width: 0; overflow-wrap: anywhere; }
.drq-row .rt { justify-self: center; }
.drq-pos { display: inline-flex; justify-content: center; }
.drq-x, .drq-pick { height: 28px; border-radius: 5px; border: 1px solid var(--hair-2); background: transparent; color: #ffffff; font-size: .8125rem; font-weight: 700; padding: 0; }
.drq-x { width: 30px; }
.drq-x:hover { border-color: #f85149; color: #f85149; }
.drq-pick { width: 44px; background: #ffffff; color: #050506; border-color: #ffffff; }
.drq-row:has(.drq-pick) { grid-template-columns: 20px 28px minmax(0, 1fr) 42px 34px 34px 44px; }

/* Board: every slot, round by round */
.drb-round { display: grid; grid-template-columns: 30px minmax(0, 1fr); gap: 8px; margin-bottom: 8px; }
.drb-rlabel { display: flex; align-items: center; justify-content: center; font-weight: 700; font-size: .8125rem; color: #ffffff; border-right: 1px solid var(--hair-2); }
.drb-row { display: grid; grid-template-columns: repeat(var(--cols), minmax(0, 1fr)); gap: 6px; }
.drb-cell { position: relative; display: flex; flex-direction: column; gap: 5px; min-height: 70px; padding: 8px; border-radius: 6px;
  border: 1px solid var(--hair-2); background: #0e0e12; color: #ffffff; text-align: left; overflow: hidden; font: inherit; min-width: 0; container-type: inline-size; }
.drb-cell.made { min-height: 100px; cursor: pointer; border-color: color-mix(in srgb, var(--cb) 35%, transparent);
  background: linear-gradient(155deg, color-mix(in srgb, var(--ca) 95%, #000) 0%, color-mix(in srgb, var(--ca) 50%, #0b0b0e) 65%, #0b0b0e 100%);
  box-shadow: 0 4px 12px rgba(0,0,0,.45); transition: transform .14s, border-color .14s; }
.drb-cell.made::before { content: ""; position: absolute; left: 0; right: 0; top: 0; height: 3px; background: linear-gradient(90deg, var(--pc) 50%, var(--pc2) 50%); }
.drb-cell.made::after { content: ""; position: absolute; right: -16px; bottom: -18px; width: 76px; height: 76px; background: var(--logo) center / contain no-repeat; opacity: .16; transform: rotate(-12deg); pointer-events: none; }
.drb-cell.made:hover { transform: translateY(-2px); border-color: #ffffff; }
.drb-cell.open { border-style: dashed; background: transparent; }
.drb-cell.pass { border-style: dashed; background: rgba(255,255,255,.03); }
.drb-cell.now { border: 1px solid #ffffff; background: rgba(255,255,255,.08); animation: drbNow 1.8s ease-in-out infinite; }
@keyframes drbNow { 0%, 100% { box-shadow: 0 0 0 0 rgba(255,255,255,0); } 50% { box-shadow: 0 0 0 3px rgba(255,255,255,.18); } }
.drb-cell.mine { outline: 2px solid rgb(var(--team)); outline-offset: -1px; }
.drb-cell.open.mine { background: rgba(var(--team), .1); }
.drb-top { display: flex; align-items: center; gap: 6px; position: relative; z-index: 1; margin-bottom: 3px; }
.drb-top b { font-size: .8125rem; font-weight: 700; font-variant-numeric: tabular-nums; min-width: 16px; }
.drb-player { display: flex; flex-direction: column; line-height: 1.15; position: relative; z-index: 1; min-width: 0; }
.drb-first { font-size: .8125rem; font-weight: 600; overflow-wrap: break-word; }
.drb-last { font-size: clamp(.8125rem, 16cqi, 1rem); font-weight: 700; letter-spacing: -.01em; overflow-wrap: break-word; }
.drb-foot { margin-top: auto; display: flex; align-items: center; gap: 5px; flex-wrap: wrap; position: relative; z-index: 1; }
.drb-auto { font-size: .8125rem; font-weight: 600; }
.drb-team { font-size: .8125rem; font-weight: 700; line-height: 1.25; overflow-wrap: break-word; }
.drb-state { font-size: .8125rem; font-weight: 600; margin-top: auto; }
.drb-cell.now .drb-state { font-weight: 800; }

/* Clubs: each club's picks */
.drh { display: grid; grid-template-columns: repeat(auto-fill, minmax(250px, 1fr)); gap: 10px; }
.drh-club { border: 1px solid var(--hair-2); border-radius: 8px; overflow: hidden; background: #0d0d10; align-self: start; }
.drh-club.mine { border-color: rgb(var(--team)); }
.drh-head { display: flex; align-items: center; gap: 9px; padding: 9px 10px; border-bottom: 1px solid var(--hair-2); background: rgba(255,255,255,.03); }
.drh-club.mine .drh-head { background: rgba(var(--team), .14); }
.drh-name { flex: 1; min-width: 0; font-weight: 700; font-size: .875rem; overflow-wrap: anywhere; }
.drh-count { font-weight: 700; font-size: .8125rem; font-variant-numeric: tabular-nums; }
.drh-list { list-style: none; margin: 0; padding: 0; }
.drh-row { display: grid; grid-template-columns: 22px minmax(0, 1fr) auto auto; gap: 6px; align-items: center; padding: 6px 10px; border-bottom: 1px solid var(--hair); font-size: .8125rem; min-height: 38px; }
.drh-row:last-child { border-bottom: 0; }
.drh-row > b { font-weight: 700; font-variant-numeric: tabular-nums; }
.drh-row.now { background: rgba(255,255,255,.08); }
.drh-state { grid-column: 2 / -1; font-weight: 600; }
.drh-row.now .drh-state { font-weight: 800; }
.drh-who { display: flex; align-items: center; gap: 7px; min-width: 0; padding: 0; border: 0; background: none; color: #ffffff; text-align: left; font-weight: 700; font-size: .8125rem; }
.drh-who img { width: 18px; height: 18px; object-fit: contain; flex: none; }
.drh-who span { overflow-wrap: anywhere; }
.drh-who:hover span { text-decoration: underline; text-underline-offset: 3px; }

/* Chat */
.dr-msgs { padding: 6px 0; }
.dr-msg { display: flex; gap: 9px; padding: 6px 12px; align-items: flex-start; }
.dr-msg.mine { background: rgba(var(--team), .08); }
.dr-msg-body { min-width: 0; display: flex; flex-direction: column; }
.dr-msg-who { font-weight: 700; font-size: .8125rem; color: #ffffff; }
.dr-msg-text { font-size: .875rem; color: #ffffff; overflow-wrap: anywhere; line-height: 1.4; }
.dr-sys { margin: 4px 12px; padding: 3px 0 3px 9px; font-size: .8125rem; font-weight: 600; color: #ffffff; border-left: 2px solid var(--hair-2); }
.dr-say { display: flex; gap: 6px; padding: 8px 10px; border-top: 1px solid var(--hair-2); flex: none; }
.dr-say input { flex: 1; min-width: 0; }
.dr-send { width: 40px; flex: none; border-radius: 6px; border: 0; background: #ffffff; color: #050506; display: inline-flex; align-items: center; justify-content: center; }
.dr-send:disabled { background: rgba(255,255,255,.12); color: #ffffff; cursor: default; }

/* Smaller laptops: a shorter stage so the work area gets the room */
@media (max-width: 1279.98px) {
  .dr-stage { min-height: 70px; padding: 10px 14px; gap: 16px; }
  .dr-stage-icon { width: 44px; height: 44px; font-size: 1.15rem; }
  .dr-stage-big { font-size: 1.55rem; }
  .dr-clock-n { font-size: 2.3rem; }
}

/* Phone and small tablet: one column, queue and chat are tabs */
@media (max-width: 991.98px) {
  .dr-grid { grid-template-columns: 1fr; }
  .dr-main { height: calc(100dvh - 150px); min-height: 420px; }
  .dr-stage { flex-wrap: wrap; gap: 12px; padding: 12px; }
  .dr-stage-big { font-size: 1.45rem; white-space: normal; }
  .dr-next-strip { order: 3; flex-basis: 100%; }
  .dr-clock { margin-left: auto; }
  .dr-clock-n { font-size: 2.2rem; }
  .drb-row { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .dr-tab-n-board { display: none; }
  .dr-filters { gap: 6px; }
  .dr-search { flex-basis: 100%; }
  .dr-filters .dr-filters-gap { flex-basis: 100%; height: 0; }
  .dr-filters select { flex: 1 1 0; min-width: 0; padding-left: 8px !important; padding-right: 4px !important; }
  .dr-room .draft-avail-tbl td.dn-act { padding-left: 4px !important; padding-right: 6px !important; }
  .dr-room .draft-avail-tbl .dn-act .d-flex { gap: 3px !important; }
  .dr-room .draft-avail-tbl .sortable-th:not(.active-sort) .sort-icon { display: none; }
  .dr-room .draft-avail-tbl th:not(:first-child), .dr-room .draft-avail-tbl td:not(:first-child) { padding-left: 3px !important; padding-right: 3px !important; }
  .dr-tabs > button { padding: 8px 9px 9px; font-size: .875rem; gap: 6px; }
  .dr-room { padding-bottom: 80px; }
  .dr-mclock { position: fixed; left: 0; right: 0; z-index: 30; display: flex; align-items: center; gap: 10px; padding: 7px 14px;
    background: #141417; border-bottom: 1px solid var(--hair-2); box-shadow: 0 6px 16px rgba(0,0,0,.45); }
  .dr-mclock.yours { background: #ffffff; color: #050506; }
  .dr-mclock-name { flex: 1; min-width: 0; display: flex; flex-direction: column; font-weight: 700; font-size: 1rem; line-height: 1.2; color: inherit; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .dr-mclock-k { font-size: .8125rem; font-weight: 600; }
  .dr-mclock-n { flex: none; font-size: 1.6rem; font-weight: 700; letter-spacing: -.04em; font-variant-numeric: tabular-nums; color: inherit; }
  .dr-mclock-n.urgent { color: #ff3b2e; animation: drUrgent 1s ease-in-out infinite; }
  .dr-mclock:not(.yours) { color: #ffffff; }
  .dr-mclock.yours { cursor: pointer; }
  .dr-mhome { display: flex; flex-direction: column; gap: 12px; }
  .dr-mlast { display: flex; flex-direction: column; gap: 6px; text-align: left; width: 100%; padding: 10px 14px; border-radius: 8px;
    border: 1px solid var(--hair-2); background: var(--panel); color: #ffffff; }
  .dr-mlast-k { font-size: .8125rem; font-weight: 700; color: #ffffff; }
  .dr-mlast-row { display: flex; align-items: center; gap: 10px; min-width: 0; }
  .dr-mlast-who { flex: 1; min-width: 0; display: flex; flex-direction: column; line-height: 1.25; }
  .dr-mlast-who b { font-size: 1rem; font-weight: 700; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .dr-mlast-who span { font-size: .875rem; font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .dr-mlast-row img { width: 26px; height: 26px; object-fit: contain; flex: none; }
  .dr-macts { display: grid; grid-template-columns: repeat(3, 1fr); gap: 8px; }
  .dr-macts button { position: relative; display: flex; align-items: center; justify-content: center; gap: 8px; height: 48px; border-radius: 8px;
    border: 1px solid var(--hair-2); background: var(--panel); color: #ffffff; font-weight: 700; font-size: .9375rem; }
  .dr-macts button i { font-size: 1.05rem; }
  .dr-macts-n { min-width: 20px; height: 20px; padding: 0 6px; border-radius: 10px; background: #ff3b2e; color: #ffffff; font-size: .8125rem; line-height: 20px; }
  .dr-mq { overflow: visible; }
  .dr-mq-head { display: flex; align-items: center; gap: 10px; padding: 14px 14px 4px; }
  .dr-mq-t { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
  .dr-mq-t b { font-size: 1.125rem; font-weight: 700; color: #ffffff; letter-spacing: -.01em; }
  .dr-mq-t span { font-size: .875rem; font-weight: 600; color: #ffffff; }
  .dr-mq .dr-scroll { overflow: visible; }
  .dr-sheet { position: fixed; inset: 0; z-index: 1050; height: auto !important; min-height: 0 !important; border-radius: 0; border: 0;
    padding-bottom: env(safe-area-inset-bottom); animation: drSheetIn .18s ease-out; }
  .dr-sheet.shut { display: none; }
  @keyframes drSheetIn { from { transform: translateY(24px); opacity: 0; } to { transform: none; opacity: 1; } }
  .dr-sheet-head { display: flex; align-items: center; gap: 10px; padding: 12px 12px 12px 16px; padding-top: calc(12px + env(safe-area-inset-top)); border-bottom: 1px solid var(--hair-2); flex: none; background: #0c0c0f; }
  .dr-sheet-t { font-size: 1.125rem; font-weight: 700; color: #ffffff; }
  .dr-sheet-clock { margin-left: auto; display: inline-flex; align-items: center; gap: 8px; font-size: .875rem; font-weight: 700; color: #ffffff; white-space: nowrap; max-width: 46%; overflow: hidden; text-overflow: ellipsis; }
  .dr-sheet-clock b { font-size: 1.25rem; font-variant-numeric: tabular-nums; }
  .dr-sheet-clock b.urgent { color: #ff3b2e; }
  .dr-sheet-clock.yours { background: #ffffff; color: #050506; padding: 4px 10px; border-radius: 6px; }
  .dr-sheet-x { margin-left: auto; height: 38px; padding: 0 14px; border-radius: 6px; border: 0; background: #ffffff; color: #050506; font-weight: 700; font-size: .9375rem; flex: none; }
  .dr-sheet-clock + .dr-sheet-x { margin-left: 0; }
  .dr-sheet .dr-needs { display: none; }
  .dr-mq .dr-mynext { display: none; }
  .dr-mpos { display: grid; grid-template-columns: repeat(5, 1fr); gap: 6px; flex-basis: 100%; }
  .dr-mpos button { height: 38px; border-radius: 6px; border: 1px solid var(--hair-2); background: transparent; color: #ffffff; font-weight: 700; font-size: .875rem; }
  .dr-mpos button.on { background: #ffffff; color: #050506; border-color: #ffffff; }
  .drq-row { min-height: 52px; }
  .drq-pick, .drq-x { height: 38px; }
  .drq-pick { width: 60px; font-size: .9375rem; }
  .drq-row:has(.drq-pick) { grid-template-columns: 20px 28px minmax(0, 1fr) 42px 34px 34px 60px; }
}
`

function formatCountdown(diffMs: number): string {
  if (diffMs <= 0) return 'Starting soon...'
  const secs = Math.floor(diffMs / 1000)
  const d = Math.floor(secs / 86400)
  const h = Math.floor((secs % 86400) / 3600)
  const m = Math.floor((secs % 3600) / 60)
  const s = secs % 60
  if (d > 0) return `${d}d ${h}h ${m}m`
  if (h > 0) return `${h}h ${m}m ${s}s`
  if (m > 0) return `${m}m ${s}s`
  return `${s}s`
}

function posClass(position: string | null | undefined): string {
  if (!position) return 'mid'
  return position.split('/')[0].toLowerCase()
}

function DraftRoomPageInner() {
  const { leagueId } = useParams()
  const statsYr = useStatsYear()
  const openPlayer = useOpenPlayer()
  const clubLogos = useLeague().league?.club_logos ?? {}
  // The pick that has just been made, shown as a card for a few seconds.
  const [reveal, setReveal] = useState<PickHistoryEntry | null>(null)
  const navigate = useNavigate()
  const [data, setData] = useState<DraftRoomData | null>(null)
  const [emptyState, setEmptyState] = useState<DraftEmptyState | null>(null)
  const [loading, setLoading] = useState(true)
  const [state, setState] = useState<DraftState | null>(null)
  const [available, setAvailable] = useState<AvailablePlayer[]>([])
  const [positionNeeds, setPositionNeeds] = useState<PositionNeeds | null>(null)

  const [search, setSearch] = useState('')
  const [posFilter, setPosFilter] = useState('')
  const [ageFilter, setAgeFilter] = useState('')
  const [clubFilter, setClubFilter] = useState('')
  const [sortColumn, setSortColumn] = useState<string>('draft_score')
  // Every new player's outlook from his scouting card: the verdict and his
  // chance of 10+ games next year, as a column on the board (2026-11-27).
  const [outlook, setOutlook] = useState<Record<string, Outlook>>({})
  useEffect(() => {
    api<{ players: Record<string, Outlook> }>(`/api/leagues/${leagueId}/draft-scouting`)
      .then(d => setOutlook(d.players || {})).catch(() => setOutlook({}))
  }, [leagueId])
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>('desc')
  const [weights, setWeights] = useState<Record<string, number>>({})
  const [weightsOpen, setWeightsOpen] = useState(false)
  const [hasCustomWeights, setHasCustomWeights] = useState(false)

  // The main panel: the players, the whole board, or each club's picks. On a
  // phone the queue and the chat are tabs here too.
  const [mainTab, setMainTab] = usePageState<'players' | 'board' | 'clubs' | 'queue' | 'chat'>('draftTab', 'players')
  const wide = useWide()
  const tab = wide && (mainTab === 'queue' || mainTab === 'chat') ? 'players' : mainTab
  const [pendingPickId, setPendingPickId] = useState<number | null>(null)
  const [showPassModal, setShowPassModal] = useState(false)
  const [showEndDraftModal, setShowEndDraftModal] = useState(false)
  const [commOverride, setCommOverride] = useState(false)

  // Pre-draft queue (preselected picks) + wishlist board
  const [queue, setQueue] = useState<QueueEntry[]>([])
  const [boardTab, setBoardTab] = useState<'queue' | 'wishlist'>('queue')
  const wishlist = useWishlist(leagueId)

  const [chatOpen, setChatOpen] = useState(true)
  const [chatMessages, setChatMessages] = useState<ChatMessage[]>([])
  const [chatInput, setChatInput] = useState('')
  const [chatUnread, setChatUnread] = useState(0)
  const chatScrollRef = useRef<HTMLDivElement>(null)
  // Desktop: the main panel runs the length of the page and the page
  // scrolls, so the player list uses the whole window. The queue and chat
  // stay pinned beside it, and so do the table's headings. While the draft
  // is live the stage (who is on the clock, the timer) is pinned too.
  // stick = how far down the window the pinned things start.
  const gridRef = useRef<HTMLDivElement>(null)
  const stageRef = useRef<HTMLDivElement>(null)
  const sideRef = useRef<HTMLElement>(null)
  const [pin, setPin] = useState<{ top: number; stick: number } | null>(null)

  const chatVisible = useRef(true)
  const [scheduleInput, setScheduleInput] = useState('')
  const [editTime, setEditTime] = useState(false)
  const [countdownLabel, setCountdownLabel] = useState<string>('')
  const countdownTimer = useRef<number | null>(null)

  // Load initial data
  useEffect(() => {
    setLoading(true)
    api<DraftRoomResponse>(`/leagues/${leagueId}/draft?format=json`)
      .then(d => {
        if ('empty_state' in d) {
          // Per #35: no upcoming draft. Surface a stub state via setEmptyState
          // and skip the data wiring, the render path will branch.
          setEmptyState(d)
          return
        }
        setData(d)
        setState(d.state)
        setWeights(d.user_weights)
        setHasCustomWeights(d.has_custom_weights)
        if (d.session.scheduled_start) {
          setScheduleInput(d.session.scheduled_start.slice(0, 16))
        }
      })
      .catch(() => {})
      .finally(() => setLoading(false))
  }, [leagueId])

  // Countdown
  useEffect(() => {
    if (countdownTimer.current) window.clearInterval(countdownTimer.current)
    const scheduled = data?.session.scheduled_start
    if (!scheduled || state?.status !== 'scheduled') {
      setCountdownLabel(scheduled ? '' : 'No time set')
      return
    }
    const tick = () => {
      const diff = new Date(scheduled).getTime() - Date.now()
      setCountdownLabel(formatCountdown(diff))
    }
    tick()
    countdownTimer.current = window.setInterval(tick, 1000)
    return () => { if (countdownTimer.current) window.clearInterval(countdownTimer.current) }
  }, [data?.session.scheduled_start, state?.status])

  // Fetch position needs
  const fetchPositionNeeds = useCallback(() => {
    if (!data?.user_team) return
    fetch(`/leagues/${leagueId}/draft/api/position_needs`, { credentials: 'same-origin' })
      .then(r => r.json())
      .then(d => { if (!d.error) setPositionNeeds(d) })
      .catch(() => {})
  }, [leagueId, data?.user_team])

  // Fetch available players
  const fetchAvailable = useCallback(() => {
    const wParams = WEIGHT_KEYS.map(w => `w_${w.key}=${weights[w.key] ?? 0.2}`).join('&')
    // The whole pool, every time: the board is where coaches plan, so a
    // player missing from it is a player they never see.
    const params = new URLSearchParams()
    params.set('q', search)
    if (posFilter) params.set('pos', posFilter)
    fetch(`/leagues/${leagueId}/draft/api/available?${params.toString()}&${wParams}`, { credentials: 'same-origin' })
      .then(r => r.json())
      .then((players: AvailablePlayer[]) => setAvailable(Array.isArray(players) ? players : []))
      .catch(() => setAvailable([]))
  }, [leagueId, search, posFilter, weights])

  // Pre-draft queue
  const fetchQueue = useCallback(() => {
    if (!data?.user_team) return
    fetch(`/leagues/${leagueId}/draft/api/queue`, { credentials: 'same-origin' })
      .then(r => r.json())
      .then(q => setQueue(Array.isArray(q) ? q : []))
      .catch(() => {})
  }, [leagueId, data?.user_team])

  const addToQueue = useCallback((playerId: number) => {
    fetch(`/leagues/${leagueId}/draft/api/queue`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ player_id: playerId }), credentials: 'same-origin',
    }).then(() => fetchQueue()).catch(() => {})
  }, [leagueId, fetchQueue])

  // New order straight on screen, then saved; a failed save reloads the
  // order the server holds.
  const reorderQueue = useCallback((ids: number[]) => {
    setQueue(q => {
      const by = new Map(q.map(x => [x.player_id, x]))
      return ids.map((id, i) => ({ ...by.get(id)!, priority: i + 1 })).filter(x => x.player_id != null)
    })
    fetch(`/leagues/${leagueId}/draft/api/queue`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ player_ids: ids }), credentials: 'same-origin',
    }).then(r => { if (!r.ok) throw new Error() }).catch(() => fetchQueue())
  }, [leagueId, fetchQueue])

  const removeFromQueue = useCallback((playerId: number) => {
    fetch(`/leagues/${leagueId}/draft/api/queue`, {
      method: 'DELETE', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ player_id: playerId }), credentials: 'same-origin',
    }).then(() => fetchQueue()).catch(() => {})
  }, [leagueId, fetchQueue])

  useEffect(() => { if (data) fetchAvailable() }, [data, fetchAvailable])
  useEffect(() => { if (data) { fetchPositionNeeds(); fetchQueue() } }, [data, fetchPositionNeeds, fetchQueue])

  // Load chat history once
  useEffect(() => {
    if (!data) return
    fetch(`/leagues/${leagueId}/draft/api/chat_history`, { credentials: 'same-origin' })
      .then(r => r.json())
      .then((msgs: ChatMessage[]) => setChatMessages(Array.isArray(msgs) ? msgs : []))
      .catch(() => {})
  }, [leagueId, data])

  // Scroll chat on new message
  useEffect(() => {
    if (chatScrollRef.current) chatScrollRef.current.scrollTop = chatScrollRef.current.scrollHeight
  }, [chatMessages, chatOpen, tab])

  // On a phone a tab tap brings the panel up to the top of the screen, so
  // the list (and the chat box) sit between the top bar and the bottom nav.
  const pickTab = (t: typeof mainTab) => {
    setMainTab(t)
    if (!wide && t === 'queue' && gridRef.current) {
      const top = gridRef.current.getBoundingClientRect().top + window.scrollY - 70
      window.scrollTo({ top, behavior: 'instant' as ScrollBehavior })
    }
  }

  // The chat counts as read while it is on screen.
  useEffect(() => {
    const visible = wide ? chatOpen : tab === 'chat'
    chatVisible.current = visible
    if (visible) setChatUnread(0)
  }, [wide, chatOpen, tab])

  const stageLive = state?.status === 'in_progress' || state?.status === 'paused'
  useLayoutEffect(() => {
    if (!wide) { setPin(null); return }
    const measure = () => {
      const bar = document.querySelector('header.kl-bar')
      const top = bar ? Math.round(bar.getBoundingClientRect().height) : 0
      const stage = stageLive && stageRef.current ? stageRef.current.offsetHeight : 0
      setPin(prev => (prev && prev.top === top && prev.stick === top + stage) ? prev : { top, stick: top + stage })
    }
    measure()
    const ro = stageRef.current ? new ResizeObserver(measure) : null
    if (ro && stageRef.current) ro.observe(stageRef.current)
    window.addEventListener('resize', measure)
    return () => { window.removeEventListener('resize', measure); ro?.disconnect() }
  }, [wide, loading, data, stageLive])

  // Phone: once the stage scrolls away, a slim clock bar pins under the top
  // bar so the coach always sees who is picking and the timer.
  const [mclockTop, setMclockTop] = useState<number | null>(null)
  useEffect(() => {
    const el = stageRef.current
    if (wide || !stageLive || !el) { setMclockTop(null); return }
    const barH = () => Math.round(document.querySelector('header.kl-bar')?.getBoundingClientRect().height ?? 0)
    const io = new IntersectionObserver(([e]) => {
      const gone = !e.isIntersecting && e.boundingClientRect.top < barH() + 1
      setMclockTop(gone ? barH() : null)
    }, { rootMargin: `-${barH()}px 0px 0px 0px` })
    io.observe(el)
    return () => io.disconnect()
  }, [wide, stageLive, loading])

  // The side always ends at the bottom of the window, so the chat box is on
  // screen at rest and once the page is scrolled. Written straight to the
  // element on scroll, no re-render.
  useLayoutEffect(() => {
    if (!wide || !pin) return
    let raf = 0
    const fit = () => {
      raf = 0
      const side = sideRef.current, grid = gridRef.current
      if (!side || !grid) return
      const top = Math.max(grid.getBoundingClientRect().top, pin.stick + 12)
      side.style.height = `${Math.max(330, Math.round(window.innerHeight - top - 12))}px`
    }
    const queue = () => { if (!raf) raf = requestAnimationFrame(fit) }
    fit()
    window.addEventListener('scroll', queue, { passive: true })
    window.addEventListener('resize', queue)
    return () => { window.removeEventListener('scroll', queue); window.removeEventListener('resize', queue); if (raf) cancelAnimationFrame(raf) }
  }, [wide, pin, loading, data])

  // Before the start the board follows the lists (a delisting or trade
  // changes who has how many picks). The server rebuilds it on each state
  // read, so the room re-reads every 20 seconds until the draft starts.
  const scheduledNow = state?.status === 'scheduled'
  useEffect(() => {
    if (!scheduledNow) return
    const t = window.setInterval(() => {
      fetch(`/leagues/${leagueId}/draft/api/state`, { credentials: 'same-origin' })
        .then(r => r.ok ? r.json() : null)
        .then(d => { if (d && d.status) setState(d as DraftState) })
        .catch(() => {})
    }, 20000)
    return () => window.clearInterval(t)
  }, [scheduledNow, leagueId])

  // Socket
  const { socket, state: connState } = useSocket({
    namespace: '/draft',
    onConnect: s => s.emit('join_draft', { league_id: Number(leagueId) }),
    events: {
      draft_state: p => {
        setState(p as DraftState)
        fetchPositionNeeds()
        fetchAvailable()
        fetchQueue()
      },
      pick_made: p => {
        const pick = p as PickHistoryEntry
        // The numbered board comes with the draft_state that follows; here the
        // player only drops out of the list at once.
        setState(prev => {
          if (!prev || !pick.player_id) return prev
          return { ...prev, picked_player_ids: [...prev.picked_player_ids, pick.player_id] }
        })
        setChatMessages(prev => [...prev, {
          team_name: pick.team_name,
          message: pick.is_pass ? `${pick.team_name} passed and has no more picks` : `${pick.team_name} drafted ${pick.player_name}`,
          is_system: true,
        }])
        // He is gone, so he comes out of everyone's queue on screen too.
        if (pick.player_id) setQueue(q => q.filter(x => x.player_id !== pick.player_id))
        if (!pick.is_pass) {
          setReveal(pick)
          window.setTimeout(() => setReveal(cur => (cur === pick ? null : cur)), 4500)
        }
        fetchPositionNeeds()
        fetchAvailable()
      },
      timer_tick: p => {
        const { remaining } = p as { remaining: number }
        setState(prev => prev ? { ...prev, timer_remaining: remaining } : prev)
      },
      draft_completed: p => {
        const s = p as DraftState
        setState({ ...s, status: 'completed' })
      },
      draft_chat_msg: p => {
        const m = p as ChatMessage
        setChatMessages(prev => [...prev, m])
        if (!chatVisible.current) setChatUnread(u => u + 1)
      },
      schedule_updated: p => {
        const { scheduled_start } = p as { scheduled_start: string | null }
        setData(prev => prev ? { ...prev, session: { ...prev.session, scheduled_start } } : prev)
        if (scheduled_start) setScheduleInput(scheduled_start.slice(0, 16))
      },
      error: p => tell((p as { message: string }).message),
    },
  })

  const sortedAvailable = useMemo(() => {
    let filtered = available.map(p => ({ ...p, outlook_ten: outlook[String(p.id)]?.ten ?? null })).filter(p => {
      if (state && p.id != null && state.picked_player_ids.includes(p.id)) return false
      return true
    })
    if (ageFilter === 'new') {
      filtered = filtered.filter(p => !!p.is_new)
    } else if (ageFilter) {
      filtered = filtered.filter(p => {
        if (p.age == null) return false
        if (ageFilter === '30+') return p.age >= 30
        if (ageFilter === '25-30') return p.age >= 25 && p.age <= 30
        return p.age < parseInt(ageFilter)
      })
    }
    if (clubFilter) {
      filtered = filtered.filter(p => p.afl_team === clubFilter)
    }
    const dir = sortDir === 'asc' ? 1 : -1
    return filtered.slice().sort((a, b) => {
      const va = (a as unknown as Record<string, number | string | null>)[sortColumn]
      const vb = (b as unknown as Record<string, number | string | null>)[sortColumn]
      if (va == null && vb == null) return 0
      if (va == null) return 1
      if (vb == null) return -1
      if (typeof va === 'string' && typeof vb === 'string') return dir * va.localeCompare(vb)
      return dir * ((va as number) - (vb as number))
    })
  }, [available, ageFilter, clubFilter, sortColumn, sortDir, state, outlook])

  const clubOptions = useMemo(() => {
    const set = new Set<string>()
    available.forEach(p => { if (p.afl_team) set.add(p.afl_team) })
    return [...set].sort()
  }, [available])

  const toggleSort = (col: string) => {
    if (sortColumn === col) {
      setSortDir(d => d === 'desc' ? 'asc' : 'desc')
    } else {
      setSortColumn(col)
      setSortDir(['name', 'position', 'afl_team'].includes(col) ? 'asc' : 'desc')
    }
  }

  const sortIcon = (col: string) => {
    if (sortColumn !== col) return 'bi-chevron-expand'
    return sortDir === 'desc' ? 'bi-chevron-down' : 'bi-chevron-up'
  }

  const isMyTurn = !!(data?.user_team && state?.current_team_id === data.user_team.id)
  const canPick = state?.status === 'in_progress' && (isMyTurn || (data?.is_commissioner && commOverride))

  // Phone: the queue is the coach's home. It opens on the queue when he has
  // one, and his turn brings it up, where any queued player has a Pick button.
  const queueLeft = state ? queue.filter(q => !state.picked_player_ids.includes(q.player_id)).length : 0
  void queueLeft
  const phoneHome = !wide && !!data?.user_team
  const openedOnQueue = useRef(false)
  useEffect(() => {
    if (!phoneHome || openedOnQueue.current) return
    openedOnQueue.current = true
    setMainTab('queue')
  }, [phoneHome, setMainTab])
  const myTurnLive = isMyTurn && state?.status === 'in_progress'
  const myPickNo = myTurnLive ? state?.current_pick : null
  useEffect(() => {
    if (myPickNo == null || !phoneHome) return
    if (mainTab !== 'players') pickTab('queue')
    try { navigator.vibrate?.([180, 90, 180]) } catch { /* not supported */ }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [myPickNo])

  function isPositionBlocked(playerPos: string | null): boolean {
    if (!positionNeeds || !positionNeeds.blocked_positions.length || !playerPos) return false
    const positions = playerPos.split('/').map(p => p.trim().toUpperCase())
    return positions.every(p => positionNeeds.blocked_positions.includes(p))
  }

  function pickPlayer(playerId: number) {
    if (!socket?.connected) { tell('Not connected, refresh the page.'); return }
    setPendingPickId(playerId)
  }

  function confirmPick() {
    if (pendingPickId == null || !socket) return
    socket.emit('make_pick', { league_id: Number(leagueId), player_id: pendingPickId, pick_id: state?.current_pick_id ?? null })
    setPendingPickId(null)
  }

  function confirmPass() {
    socket?.emit('pass_pick', { league_id: Number(leagueId), pick_id: state?.current_pick_id ?? null })
    setShowPassModal(false)
  }

  function sendChat() {
    if (!chatInput.trim() || !socket) return
    socket.emit('draft_chat', { league_id: Number(leagueId), message: chatInput.trim() })
    setChatInput('')
  }

  function toggleChat() {
    const next = !chatOpen
    setChatOpen(next)
    if (next) setChatUnread(0)
  }

  function onWeightChange(key: string, value: number) {
    setWeights(w => ({ ...w, [key]: value }))
  }

  function applyWeights() {
    fetchAvailable()
  }

  async function saveWeights() {
    try {
      const res = await fetch(`/leagues/${leagueId}/draft/api/save_weights`, {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(weights),
      })
      const d = await res.json()
      if (d.status === 'ok') {
        if (d.weights) setWeights(d.weights)
        setHasCustomWeights(true)
        fetchAvailable()
      }
    } catch { /* noop */ }
  }

  function updateSchedule() {
    socket?.emit('update_schedule', { league_id: Number(leagueId), scheduled_start: scheduleInput || null })
  }

  function startDraft() { socket?.emit('start_draft', { league_id: Number(leagueId) }) }
  async function pauseDraft() { if (await ask('Pause the draft? All timers will stop.')) socket?.emit('pause_draft', { league_id: Number(leagueId) }) }
  function resumeDraft() { socket?.emit('resume_draft', { league_id: Number(leagueId) }) }
  async function undoPick() { if (await ask('Undo the last pick?')) socket?.emit('undo_pick', { league_id: Number(leagueId) }) }

  async function confirmRestart() {
    if (!await ask('Are you sure you want to restart the draft?\n\nThis will DELETE the current draft session, remove all drafted players from rosters, and take you to settings where you can make changes before re-drafting.\n\nThis cannot be undone.')) return
    const fd = new FormData()
    fd.set('action', 'restart_draft')
    fetch(`/leagues/${leagueId}/draft/setup`, { method: 'POST', body: fd, credentials: 'same-origin' })
      .then(() => navigate(`/leagues/${leagueId}/settings`))
  }

  async function submitEndDraft() {
    const fd = new FormData()
    try {
      await fetch(`/leagues/${leagueId}/draft/api/end`, { method: 'POST', body: fd, credentials: 'same-origin' })
      setShowEndDraftModal(false)
    } catch { /* noop */ }
  }

  if (loading) return <DraftSkeleton />
  if (emptyState) {
    // Per #35: render a prep-friendly empty state instead of redirecting
    // away when no draft is scheduled. Browsing the pool + setting up
    // the draft are both accessible from here.
    return (
      <div>
        <div className="empty-state">
          <div className="empty-icon"><i className="bi bi-list-check"></i></div>
          <h4>No draft scheduled yet</h4>
          <p>
            {emptyState.is_commissioner
              ? "Set up a draft session to get everyone in the room. While you wait, you can plan your picks in the player pool."
              : "Your commissioner hasn't scheduled the next draft. You can still browse the player pool and plan your picks."}
          </p>
          <div className="d-flex justify-content-center gap-2 flex-wrap">
            <Link to={`/leagues/${leagueId}/player-pool`} className="btn btn-primary btn-sm">
              <i className="bi bi-search me-1"></i>Browse player pool
            </Link>
            {emptyState.is_commissioner && (
              <Link to={`/leagues/${leagueId}/draft/setup`} className="btn btn-outline-primary btn-sm">
                <i className="bi bi-calendar-plus me-1"></i>Set up draft
              </Link>
            )}
            <Link to={`/leagues/${leagueId}/player-ratings`} className="btn btn-outline-secondary btn-sm">
              <i className="bi bi-star me-1"></i>Player ratings
            </Link>
          </div>
        </div>
      </div>
    )
  }
  if (!data || !state) return <p className="text-danger">Failed to load draft room</p>

  const { league, user_team, is_commissioner, can_restart, session } = data
  const scheduledDate = session.scheduled_start ? new Date(session.scheduled_start) : null
  const scheduledDisplay = scheduledDate
    ? scheduledDate.toLocaleDateString('en-AU', { weekday: 'short', day: 'numeric', month: 'short' }) + ', ' + scheduledDate.toLocaleTimeString('en-AU', { hour: 'numeric', minute: '2-digit' })
    : ''

  // A queued player can be outside the loaded list (a search or filter is
  // on), so the queue's own copy of him fills the confirm card.
  const pendingPickPlayer: AvailablePlayer | null = pendingPickId == null ? null
    : available.find(p => p.id === pendingPickId) ?? (() => {
      const q = queue.find(x => x.player_id === pendingPickId)
      return q ? { id: q.player_id, name: q.player_name ?? '', position: q.position ?? null, afl_team: q.afl_team ?? null,
        age: q.age ?? null, sc_avg: null, rating: q.rating ?? null, potential: q.potential ?? null, draft_score: null,
        position_expected: q.position_expected } : null
    })()
  const teamOf = (id: number | null | undefined) => {
    const t = state.teams.find(x => x.id === id)
    return t ? { id: t.id, name: t.name, logo: t.logo ?? null, accent: t.accent ?? '#ececf6' } : undefined
  }
  const bannerYourPick = isMyTurn && state.status === 'in_progress'
  const bannerCompleted = state.status === 'completed'

  // Every slot of the draft, made or to come, for the board and the clubs view.
  // Keyed by seq (place in the draft order): a pass shares its number with
  // the selection after it, because passes do not use up a number.
  const slotMap = new Map<number, BoardSlot>()
  for (const u of state.upcoming ?? []) slotMap.set(u.seq, { ...u })
  for (const p of state.pick_history) if (p.seq != null) slotMap.set(p.seq, {
    seq: p.seq, pick_number: p.pick_number, round: p.round, team_id: p.team_id,
    via_team_name: p.via_team_name, label: p.label, pick: p,
  })
  const slots = [...slotMap.values()].sort((a, b) => a.seq - b.seq)
  const nextSlots = (state.upcoming ?? []).slice(state.status === 'scheduled' ? 0 : 1, 14)

  // Drafted players drop out of the queue on screen at once.
  const pickedSet = new Set(state.picked_player_ids)
  const visibleQueue = queue.filter(q => !pickedSet.has(q.player_id))
  const queueRank = new Map(visibleQueue.map((q, i) => [q.player_id, i + 1]))
  const myNextIdx = user_team ? (state.upcoming ?? []).findIndex(u => u.team_id === user_team.id) : -1
  const myNext = myNextIdx >= 0 ? { n: state.upcoming![myNextIdx].pick_number, away: myNextIdx } : null
  const live = state.status === 'in_progress' || state.status === 'paused'
  const teamByName = (name: string) => state.teams.find(t => t.name === name)
  const wishlistAvail = available.filter(p => wishlist.ids.has(p.id) && !pickedSet.has(p.id))

  const passLeft = (state.upcoming ?? []).filter(u => u.team_id === state.current_team_id).length
  const passWho = state.current_team_id === user_team?.id ? 'You' : (state.current_team_name ?? 'This club')

  const playerTools = (
    <>
      {state.status === 'in_progress' && (
        <button type="button" className="dr-btn" onClick={() => setShowPassModal(true)} disabled={!canPick} title={canPick ? 'Pass on this pick' : 'You can pass when it is your turn'}>
          <i className="bi bi-skip-forward"></i>Pass
        </button>
      )}
      <button type="button" className={`dr-btn${weightsOpen ? ' on' : ''}`} onClick={() => setWeightsOpen(o => !o)} title="Adjust your draft value weights">
        <i className="bi bi-sliders"></i>Values
      </button>
    </>
  )

  const queuePanel = (
    <>
      <div className="dr-ph">
        <div className="dr-seg" role="tablist">
          <button type="button" role="tab" aria-selected={boardTab === 'queue'} className={boardTab === 'queue' ? 'on' : ''} onClick={() => setBoardTab('queue')}>
            Queue<span className="dr-tab-n">{visibleQueue.length}</span>
          </button>
          <button type="button" role="tab" aria-selected={boardTab === 'wishlist'} className={boardTab === 'wishlist' ? 'on' : ''} onClick={() => setBoardTab('wishlist')}>
            Wishlist<span className="dr-tab-n">{wishlistAvail.length}</span>
          </button>
        </div>
        {myNext && (
          <span className={`dr-mynext${live && myNext.away === 0 ? ' now' : ''}`}
            title={`Your next pick is ${myNext.n}${myNext.away > 0 ? `, ${myNext.away} pick${myNext.away === 1 ? '' : 's'} from now` : ''}`}>
            {live && myNext.away === 0 ? 'On the clock' : myNext.away === 0 ? `Pick ${myNext.n} first` : `Pick ${myNext.n} in ${myNext.away}`}
          </span>
        )}
      </div>
      <div className="dr-scroll">
        {boardTab === 'queue' ? (
          visibleQueue.length === 0 ? (
            <div className="dr-empty">Queue players with <i className="bi bi-bookmark-plus"></i> and drag them into order. If your time runs out, your top player is drafted.</div>
          ) : (
            <DraftQueue queue={visibleQueue} clubLogos={clubLogos} canPick={!!canPick}
              onReorder={reorderQueue} onRemove={removeFromQueue} onPick={pickPlayer} onOpen={openPlayer} />
          )
        ) : wishlistAvail.length === 0 ? (
          <div className="dr-empty">Star a player anywhere on the site and he shows here while he is still available.</div>
        ) : (
          <ol className="drq">
            {wishlistAvail.map(p => {
              const pos = (p.position || '').split('/')[0]
              const qi = queueRank.get(p.id)
              return (
                <li key={p.id} className="drq-row wl">
                  <button type="button" className="drq-who" onClick={() => openPlayer(p.id)}>
                    {p.afl_team && clubLogos[p.afl_team] ? <img src={clubLogos[p.afl_team]} alt="" /> : <span className="drq-nologo" />}
                    <span className="drq-name">{p.name}</span>
                  </button>
                  <span className="drq-pos">{pos && <span className={`draft-pos-chip ${pos.toLowerCase()}${p.position_expected ? ' pos-expected' : ''}`}>{pos}</span>}</span>
                  <span className={`rt ${rtBand(p.rating)}`}>{p.rating ?? '-'}</span>
                  <span className={`rt rt-line ${rtBand(p.potential)}`}>{p.potential ?? '-'}</span>
                  <button type="button" className={`dr-qbtn${qi ? ' on' : ''}`} onClick={() => qi ? removeFromQueue(p.id) : addToQueue(p.id)}
                    title={qi ? `Number ${qi} in your queue` : 'Add to your queue'} aria-label={qi ? `Take ${p.name} out of your queue` : `Queue ${p.name}`}>
                    {qi ? <span>{qi}</span> : <i className="bi bi-bookmark-plus"></i>}
                  </button>
                </li>
              )
            })}
          </ol>
        )}
      </div>
    </>
  )

  const chatPanel = (
    <>
      {wide && <div className="dr-ph dr-ph-click" onClick={toggleChat} role="button"
        aria-expanded={chatOpen}>
        <span className="dr-ph-t">Chat</span>
        {chatUnread > 0 && <span className="dr-tab-n hot">{chatUnread}</span>}
        <span className="dr-filters-gap" />
        <i className={`bi bi-chevron-${chatOpen ? 'down' : 'up'}`}></i>
      </div>}
      {(chatOpen || !wide) && (
        <>
          <div ref={chatScrollRef} className="dr-scroll dr-msgs">
            {chatMessages.length === 0 ? (
              <div className="dr-empty">No messages yet.</div>
            ) : chatMessages.map((m, i) => m.is_system ? (
              <div key={i} className="dr-sys">{m.message}</div>
            ) : (
              <div key={i} className={`dr-msg${user_team && m.team_name === user_team.name ? ' mine' : ''}`}>
                <TeamCrest team={(() => { const t = teamByName(m.team_name); return t ? { id: t.id, name: t.name, logo: t.logo ?? null, accent: t.accent ?? '#ececf6' } : { id: 0, name: m.team_name, logo: null, accent: '#ececf6' } })()} size={24} />
                <div className="dr-msg-body">
                  <span className="dr-msg-who">{m.team_name}</span>
                  <span className="dr-msg-text">{m.message}</span>
                </div>
              </div>
            ))}
          </div>
          <form className="dr-say" onSubmit={e => { e.preventDefault(); sendChat() }}>
            <input type="text" className="draft-filter-input" placeholder="Message the league" maxLength={500}
              value={chatInput} onChange={e => setChatInput(e.target.value)} aria-label="Chat message" />
            <button type="submit" className="dr-send" aria-label="Send" disabled={!chatInput.trim()}><i className="bi bi-send-fill"></i></button>
          </form>
        </>
      )}
    </>
  )

  return (
    <div className="dr-room" style={pin ? { ['--dr-top' as string]: `${pin.top}px`, ['--dr-stick' as string]: `${pin.stick}px` } as React.CSSProperties : undefined}>
      <style>{DRAFT_STYLE}</style>

      <div className="page-header">
        <div className="page-breadcrumb">
          <Link to={`/leagues/${leagueId}`}>{league.name}</Link> / Draft Room
        </div>
        <div className="d-flex justify-content-between align-items-center flex-wrap gap-2">
          <div className="dr-title">
            <h2 className="mb-0">Draft room</h2>
            <div className="d-flex align-items-center gap-3">
              <span className={`conn-dot${connState === 'connected' ? '' : ' off'}`} title={connState === 'connected' ? 'Connected' : 'Disconnected'}></span>
              <span className={`status-pill status-${state.status.replace('_', '-')}`}>{state.status.replace('_', ' ')}</span>
              <span className="draft-header-info">
                {/* The session's own order, not the league default: an
                    off-season draft runs the same order every round. */}
                {(state.draft_type || league.draft_type) === 'snake' ? 'Snake' : 'Same order every round'}, {session.pick_timer_secs ? `${session.pick_timer_secs}s timer` : 'no timer'}
              </span>
            </div>
          </div>
          {is_commissioner && (
            <div className="d-flex gap-2 align-items-center flex-wrap">
              <button
                className={`btn btn-outline-warning btn-sm${commOverride ? ' active' : ''}`}
                onClick={() => setCommOverride(o => !o)}
                style={{ fontSize: '.8125rem' }}
                title="Pick on behalf of other teams"
              >
                <i className={`bi bi-shield${commOverride ? '-fill-check' : ''} me-1`}></i>
                {commOverride ? 'Override ON' : 'Override'}
              </button>
              {state.status === 'scheduled' && (editTime ? (
                <span className="dr-when">
                  <input type="datetime-local" className="draft-filter-input" value={scheduleInput}
                    onChange={e => setScheduleInput(e.target.value)} aria-label="Draft start time" />
                  <button className="btn btn-outline-secondary btn-sm" onClick={() => { updateSchedule(); setEditTime(false) }} style={{ whiteSpace: 'nowrap' }}>Save time</button>
                </span>
              ) : (
                <button className="btn btn-outline-secondary btn-sm" onClick={() => setEditTime(true)}>
                  <i className="bi bi-clock me-1"></i>Change time
                </button>
              ))}
              {state.status === 'scheduled' && (
                <button className="btn btn-primary btn-sm" onClick={startDraft}>
                  <i className="bi bi-play-fill me-1"></i>Start Draft
                </button>
              )}
              {state.status === 'in_progress' && (
                <button className="btn btn-outline-secondary btn-sm" onClick={pauseDraft}>
                  <i className="bi bi-pause-fill me-1"></i>Pause
                </button>
              )}
              {state.status === 'paused' && (
                <button className="btn btn-primary btn-sm" onClick={resumeDraft}>
                  <i className="bi bi-play-fill me-1"></i>Resume
                </button>
              )}
              {state.pick_history.length > 0 && (state.status === 'in_progress' || state.status === 'paused') && (
                <button className="btn btn-outline-info btn-sm" onClick={undoPick} style={{ fontSize: '.8125rem' }}>
                  <i className="bi bi-arrow-counterclockwise me-1"></i>Undo
                </button>
              )}
              {(state.status === 'in_progress' || state.status === 'paused') && (
                <button className="btn btn-outline-danger btn-sm" onClick={() => setShowEndDraftModal(true)} style={{ fontSize: '.8125rem' }}>
                  <i className="bi bi-stop-fill me-1"></i>End Draft
                </button>
              )}
              {can_restart && (
                <button className="btn btn-outline-danger btn-sm" onClick={confirmRestart} style={{ fontSize: '.8125rem' }}>
                  <i className="bi bi-arrow-counterclockwise me-1"></i>Restart
                </button>
              )}
            </div>
          )}
        </div>
      </div>

      {/* The stage: the countdown, or who is on the clock, and who picks next */}
      <div ref={stageRef} className={`dr-stage${bannerYourPick ? ' yours' : ''}${bannerCompleted ? ' done' : ''}${state.status === 'scheduled' ? ' pre' : ''}${wide && stageLive ? ' stick' : ''}`}
        style={{ ['--on' as string]: rgbOf(teamOf(state.current_team_id)?.accent) } as React.CSSProperties}>
        <div className="dr-stage-id">
          {state.status === 'scheduled' ? (
            <span className="dr-stage-icon"><i className="bi bi-hourglass-split"></i></span>
          ) : !bannerCompleted ? (
            <TeamCrest team={teamOf(state.current_team_id)} size={54} />
          ) : (
            <span className="dr-stage-icon"><i className="bi bi-check2"></i></span>
          )}
          <div className="dr-stage-text">
            <div className="dr-stage-k">
              {state.status === 'scheduled' ? 'Draft starts in'
                : bannerCompleted ? `${state.picks_made} picks made`
                : `${bannerYourPick ? 'You are on the clock' : state.status === 'paused' ? 'Paused' : 'On the clock'}, pick ${state.current_pick ?? '-'}, round ${state.current_round ?? '-'}`}
            </div>
            <div className="dr-stage-big">
              {state.status === 'scheduled' ? (countdownLabel || '-')
                : bannerCompleted ? 'Draft complete'
                : (state.current_team_name || 'TBD')}
              {!bannerCompleted && state.status !== 'scheduled' && state.current_via_team_name && <span className="dr-stage-via">via {state.current_via_team_name}</span>}
              {!bannerCompleted && state.status !== 'scheduled' && state.current_label && <span className="dr-stage-via">{state.current_label}</span>}
            </div>
            {state.status === 'scheduled' && scheduledDisplay && <div className="dr-stage-sub">{scheduledDisplay}</div>}
          </div>
        </div>

        {nextSlots.length > 0 && (
          <div className="dr-next-strip">
            <span className="dr-next-k">{state.status === 'scheduled' ? 'Order' : 'Next'}</span>
            <div className="dn-order-row">
              {nextSlots.map(u => {
                const t = teamOf(u.team_id)
                return (
                  <span key={u.pick_number} className={`dn-slot${user_team && u.team_id === user_team.id ? ' mine' : ''}`}
                    title={`Pick ${u.pick_number}: ${t?.name ?? ''}${u.via_team_name ? ` (via ${u.via_team_name})` : ''}`}>
                    <b>{u.pick_number}</b>
                    <TeamCrest team={t} size={26} />
                    <span className="dn-slot-name">{t?.name}</span>
                  </span>
                )
              })}
            </div>
          </div>
        )}

        {state.status !== 'scheduled' && !bannerCompleted && (
          <div className="dr-clock">
            {session.pick_timer_secs > 0 ? (
              <span className={`dr-clock-n${(state.timer_remaining ?? 99) <= 10 && state.timer_remaining != null ? ' urgent' : ''}`}>
                {state.timer_remaining ?? session.pick_timer_secs}
              </span>
            ) : (
              <span className="dr-clock-k">No timer</span>
            )}
          </div>
        )}
      </div>

      {mclockTop != null && !bannerCompleted && (
        <div className={`dr-mclock${bannerYourPick ? ' yours' : ''}`} style={{ top: mclockTop }} role="status"
          onClick={() => { if (bannerYourPick && user_team) pickTab('queue') }}>
          <TeamCrest team={teamOf(state.current_team_id)} size={30} />
          <span className="dr-mclock-name">
            {bannerYourPick ? 'Your pick' : state.status === 'paused' ? `Paused, ${state.current_team_name || ''}` : (state.current_team_name || 'TBD')}
            <span className="dr-mclock-k">Pick {state.current_pick ?? '-'}</span>
          </span>
          {session.pick_timer_secs > 0 && (
            <span className={`dr-mclock-n${(state.timer_remaining ?? 99) <= 10 && state.timer_remaining != null ? ' urgent' : ''}`}>
              {state.timer_remaining ?? session.pick_timer_secs}
            </span>
          )}
        </div>
      )}

      {/* The pick is in */}
      {reveal && (
        <div className="dn-reveal"
          style={{ ...clubVars(reveal.player_afl_team), ['--logo' as string]: reveal.player_afl_team && clubLogos[reveal.player_afl_team] ? `url("${clubLogos[reveal.player_afl_team]}")` : 'none' } as React.CSSProperties}
          onClick={() => setReveal(null)} role="status">
          <div className="dn-reveal-top">
            <TeamCrest team={teamOf(reveal.team_id)} size={34} />
            <span>Pick {reveal.pick_number}, {reveal.team_name}</span>
          </div>
          <div className="dn-reveal-body">
            {reveal.player_afl_team && clubLogos[reveal.player_afl_team] && <img src={clubLogos[reveal.player_afl_team]} alt="" />}
            <div className="dn-reveal-who">
              <div className="dn-reveal-name">{reveal.player_name}</div>
              <div className="dn-reveal-meta">
                {reveal.player_position && <span className={`draft-pos-chip ${posClass(reveal.player_position)}`}>{reveal.player_position.split('/')[0]}</span>}
                <span>{reveal.player_afl_team}</span>
                {reveal.player_age != null && <span>Age {reveal.player_age}</span>}
              </div>
            </div>
            <div className="dn-reveal-nums">
              <div><b className={`rt ${rtBand(reveal.player_rating ?? null)}`}>{reveal.player_rating ?? '-'}</b><span>Rating</span></div>
              <div><b className={`rt rt-line ${rtBand(reveal.player_potential ?? null)}`}>{reveal.player_potential ?? '-'}</b><span>Potential</span></div>
            </div>
          </div>
        </div>
      )}

      <div ref={gridRef} className={`dr-grid${wide ? ' dr-flow' : ''}`}>
        {/* Phone: the coach's home is his queue; everything else opens as a sheet */}
        {!wide && (
          <div className="dr-mhome">
            {(() => {
              const last = [...state.pick_history].reverse().find(p => !p.is_pass && p.player_name)
              if (!last || state.status === 'scheduled') return null
              const t = teamOf(last.team_id)
              const logo = last.player_afl_team ? clubLogos[last.player_afl_team] : undefined
              return (
                <button type="button" className="dr-mlast" onClick={() => last.player_id && openPlayer(last.player_id)}>
                  <span className="dr-mlast-k">Last pick, {last.pick_number}</span>
                  <span className="dr-mlast-row">
                    <TeamCrest team={t} size={28} />
                    <span className="dr-mlast-who"><b>{last.player_name}</b><span>{last.team_name}{last.is_auto_pick ? ', auto pick' : ''}</span></span>
                    {logo && <img src={logo} alt="" />}
                    {last.player_position && <span className={`draft-pos-chip ${posClass(last.player_position)}`}>{last.player_position.split('/')[0]}</span>}
                  </span>
                </button>
              )
            })()}
            <div className="dr-macts">
              <button type="button" onClick={() => setMainTab('players')}><i className="bi bi-search"></i>Players</button>
              <button type="button" onClick={() => setMainTab('board')}><i className="bi bi-grid-3x3-gap"></i>Board</button>
              <button type="button" onClick={() => setMainTab('chat')}><i className="bi bi-chat"></i>Chat{chatUnread > 0 && <span className="dr-macts-n">{chatUnread}</span>}</button>
            </div>
            {user_team && (
              <section className="dr-panel dr-mq">
                <div className="dr-mq-head">
                  <div className="dr-mq-t">
                    <b>{bannerYourPick ? 'Pick from your queue' : 'Your queue'}</b>
                    {positionNeeds && <span>{positionNeeds.picks_left === 1 ? '1 pick left' : `${positionNeeds.picks_left} picks left`}, list {positionNeeds.list_size} of {positionNeeds.squad_size}</span>}
                  </div>
                  {bannerYourPick && (
                    <button type="button" className="dr-btn" onClick={() => setShowPassModal(true)}><i className="bi bi-skip-forward"></i>Pass</button>
                  )}
                </div>
                {queuePanel}
              </section>
            )}
          </div>
        )}

        {/* Main panel: players, the board, each club (a full-screen sheet on phones) */}
        <section className={`dr-panel dr-main${!wide ? ` dr-sheet${tab === 'queue' ? ' shut' : ''}` : ''}`}>
          {!wide && (
            <div className="dr-sheet-head">
              {tab === 'board' || tab === 'clubs' ? (
                <div className="dr-seg" role="tablist">
                  <button type="button" role="tab" aria-selected={tab === 'board'} className={tab === 'board' ? 'on' : ''} onClick={() => setMainTab('board')}>Board</button>
                  <button type="button" role="tab" aria-selected={tab === 'clubs'} className={tab === 'clubs' ? 'on' : ''} onClick={() => setMainTab('clubs')}>Clubs</button>
                </div>
              ) : (
                <b className="dr-sheet-t">{tab === 'chat' ? 'Chat' : 'Players'}</b>
              )}
              {stageLive && !bannerCompleted && (
                <span className={`dr-sheet-clock${bannerYourPick ? ' yours' : ''}`}>
                  {bannerYourPick ? 'Your pick' : (state.current_team_name || '')}
                  {session.pick_timer_secs > 0 && <b className={(state.timer_remaining ?? 99) <= 10 && state.timer_remaining != null ? 'urgent' : ''}>{state.timer_remaining ?? session.pick_timer_secs}</b>}
                </span>
              )}
              <button type="button" className="dr-sheet-x" onClick={() => setMainTab('queue')} aria-label="Close">Done</button>
            </div>
          )}
          {wide && <div className="dr-tabs" role="tablist">
            {!wide && user_team && (
              <button type="button" role="tab" aria-selected={tab === 'queue'} className={tab === 'queue' ? 'on' : ''} onClick={() => pickTab('queue')}>Queue<span className="dr-tab-n">{visibleQueue.length}</span></button>
            )}
            <button type="button" role="tab" aria-selected={tab === 'players'} className={tab === 'players' ? 'on' : ''} onClick={() => pickTab('players')}>Players<span className="dr-tab-n">{sortedAvailable.length}</span></button>
            <button type="button" role="tab" aria-selected={tab === 'board'} className={tab === 'board' ? 'on' : ''} onClick={() => pickTab('board')}>Board<span className="dr-tab-n dr-tab-n-board">{state.picks_made}/{state.total_picks}</span></button>
            <button type="button" role="tab" aria-selected={tab === 'clubs'} className={tab === 'clubs' ? 'on' : ''} onClick={() => pickTab('clubs')}>Clubs</button>
            {!wide && (
              <button type="button" role="tab" aria-selected={tab === 'chat'} className={tab === 'chat' ? 'on' : ''} onClick={() => pickTab('chat')}>Chat{chatUnread > 0 && <span className="dr-tab-n hot">{chatUnread}</span>}</button>
            )}
            {wide && tab === 'players' && <span className="dr-tabs-tools">{playerTools}</span>}
          </div>}

          {tab === 'players' && (
            <>
              <div className="dr-filters">
                <input type="text" className="draft-filter-input dr-search" placeholder="Search players" value={search} onChange={e => setSearch(e.target.value)} />
                {!wide && (
                  <div className="dr-mpos" role="group" aria-label="Position">
                    {['', 'DEF', 'MID', 'FWD', 'RUC'].map(ps => (
                      <button key={ps || 'all'} type="button" className={posFilter === ps ? 'on' : ''} onClick={() => setPosFilter(ps)}>{ps || 'All'}</button>
                    ))}
                  </div>
                )}
                {wide && <select className="draft-filter-select" value={posFilter} onChange={e => setPosFilter(e.target.value)} aria-label="Position">
                  <option value="">All positions</option>
                  <option value="DEF">DEF</option>
                  <option value="MID">MID</option>
                  <option value="FWD">FWD</option>
                  <option value="RUC">RUC</option>
                </select>}
                {wide && <select className="draft-filter-select" value={ageFilter} onChange={e => setAgeFilter(e.target.value)} aria-label="Age">
                  <option value="">All ages</option>
                  <option value="new">New to the AFL</option>
                  <option value="21">U21</option>
                  <option value="23">U23</option>
                  <option value="25">U25</option>
                  <option value="25-30">25-30</option>
                  <option value="30+">30+</option>
                </select>}
                {wide && <select className="draft-filter-select" value={clubFilter} onChange={e => setClubFilter(e.target.value)} aria-label="Club">
                  <option value="">All clubs</option>
                  {clubOptions.map(c => <option key={c} value={c}>{c}</option>)}
                </select>}
              </div>

              {weightsOpen && (
                <div className="draft-values-panel dr-values">
                  {WEIGHT_KEYS.map(({ key, label }) => (
                    <div key={key} className="draft-values-row">
                      <span className="draft-values-label">{label}</span>
                      <input
                        type="range"
                        className="draft-slider"
                        min={0}
                        max={1}
                        step={0.01}
                        value={weights[key] ?? 0.2}
                        onChange={e => onWeightChange(key, parseFloat(e.target.value))}
                      />
                      <span className="draft-values-value">{Math.round((weights[key] ?? 0.2) * 100)}%</span>
                    </div>
                  ))}
                  <div className="draft-values-foot">
                    <span className="draft-values-foot-meta">
                      {hasCustomWeights ? <span className="custom">Custom</span> : 'League defaults'}
                    </span>
                    <div className="d-flex gap-1">
                      <button className="btn btn-outline-secondary py-0 px-2" onClick={applyWeights} style={{ fontSize: '.8125rem' }}>Apply</button>
                      <button className="btn btn-primary py-0 px-2" onClick={saveWeights} style={{ fontSize: '.8125rem' }}>Save</button>
                    </div>
                  </div>
                </div>
              )}

              {positionNeeds && user_team && positionNeeds.list_by_pos && (
                <div className="dr-needs">
                  {(['DEF', 'MID', 'FWD', 'RUC'] as const).map(pos => (
                    <span key={pos} className={`draft-need-chip met np-${pos.toLowerCase()}`} title={`${pos} on your list`}>
                      {pos} {positionNeeds.list_by_pos![pos] ?? 0}
                    </span>
                  ))}
                  <span className="draft-need-chip north" title="Your list, out of the squad cap (LTIL players not counted)">
                    List {positionNeeds.list_size}/{positionNeeds.squad_size}
                  </span>
                  <span className="draft-need-chip north" title="Picks you have left in this draft">
                    {positionNeeds.picks_left === 1 ? '1 pick left' : `${positionNeeds.picks_left} picks left`}
                  </span>
                </div>
              )}
              {positionNeeds && user_team && !positionNeeds.list_by_pos && (
                <div className="dr-needs">
                  {(['DEF', 'MID', 'FWD', 'RUC'] as const).map(pos => {
                    const drafted = positionNeeds.drafted[pos] ?? 0
                    const required = positionNeeds.required[pos] ?? 0
                    const need = positionNeeds.needs[pos] ?? 0
                    const isBlocked = positionNeeds.blocked_positions.includes(pos)
                    const cls = isBlocked ? 'blocked' : need > 0 ? 'short' : 'met'
                    return (
                      <span key={pos} className={`draft-need-chip ${cls} np-${pos.toLowerCase()}`} title={isBlocked ? 'Blocked' : need > 0 ? `${need} more needed` : 'Requirement met'}>
                        {pos} {drafted}/{required}{isBlocked && <i className="bi bi-lock-fill"></i>}
                      </span>
                    )
                  })}
                  <span className="draft-need-chip north" title="North Melbourne players drafted">
                    NM {positionNeeds.north_count ?? 0}
                  </span>
                </div>
              )}

              <div className="dr-scroll">
                <table className="table table-sm mb-0 draft-avail-tbl">
                  <thead>
                    <tr>
                      {([
                        ['name', 'Player'],
                        ['position', 'Pos'],
                        ['age', 'Age'],
                        ['sc_avg', statsYr.tag ? `SC ${statsYr.tag}` : 'SC'],
                        ['rating', 'Rtg'],
                        ['potential', 'Pot'],
                        ['outlook_ten', '10+'],
                        ['draft_score', 'Value'],
                      ] as const).map(([col, label]) => (
                        <th key={col} className={`sortable-th${sortColumn === col ? ' active-sort' : ''}`} onClick={() => toggleSort(col)}
                          title={col === 'outlook_ten' ? 'Chance of 10+ AFL games next year, for players yet to play one' : undefined}>
                          {label} <i className={`bi sort-icon ${sortIcon(col)}`}></i>
                        </th>
                      ))}
                      <th></th>
                    </tr>
                  </thead>
                  <tbody>
                    {sortedAvailable.map(p => {
                      const blocked = isPositionBlocked(p.position)
                      const qi = queueRank.get(p.id)
                      return (
                        <tr key={p.id} className={blocked ? 'blocked' : undefined}>
                          <td className="player-name"><div className="dn-cell"><button type="button" className="dn-club dn-open" onClick={() => openPlayer(p.id)} title={`Open ${p.name}'s card`}>{p.afl_team && clubLogos[p.afl_team] ? <img src={clubLogos[p.afl_team]} alt="" /> : <span className="dn-club-gap" />}<span className="dn-nm">{p.name}</span></button>{p.is_new && <span className="pl-mark pl-mark-new">NEW</span>}</div></td>
                          <td>{p.position && <span className={`draft-pos-chip ${posClass(p.position)}${p.position_expected ? ' pos-expected' : ''}`} title={p.position_expected ? 'Expected position. He has no SuperCoach position yet.' : undefined}>{p.position.split('/')[0]}</span>}</td>
                          <td>{p.age ?? '-'}</td>
                          <td className="stat-cell">{p.sc_avg != null ? p.sc_avg.toFixed(1) : '-'}</td>
                          <td className="stat-cell"><span className={`rt ${rtBand(p.rating)}`}>{p.rating ?? '–'}</span></td>
                          <td className="stat-cell"><span className={`rt rt-line ${rtBand(p.potential)}`}>{p.potential ?? '–'}</span></td>
                          <td className="stat-cell">{(() => {
                            const o = outlook[String(p.id)]
                            if (!o || o.ten == null) return '–'
                            return <OutlookChip o={o} />
                          })()}</td>
                          <td className="stat-cell"><span className="draft-stat-chip draft-score">{p.draft_score != null ? p.draft_score.toFixed(1) : '–'}</span></td>
                          <td className="dn-act">
                            <div className="d-flex gap-1 justify-content-end align-items-center">
                              {user_team && (
                                <button
                                  type="button"
                                  className={`dr-qbtn${qi ? ' on' : ''}`}
                                  onClick={() => qi ? removeFromQueue(p.id) : addToQueue(p.id)}
                                  title={qi ? `Number ${qi} in your queue. Click to take him out.` : 'Add to your queue'}
                                  aria-label={qi ? `Take ${p.name} out of your queue` : `Queue ${p.name}`}
                                >
                                  {qi ? <span>{qi}</span> : <i className="bi bi-bookmark-plus"></i>}
                                </button>
                              )}
                              <button
                                className="btn btn-outline-primary btn-sm py-0 px-2"
                                onClick={() => canPick && pickPlayer(p.id)}
                                disabled={!canPick}
                                title={blocked ? 'Position blocked, draft other positions first' : ''}
                                style={{ fontSize: '.8125rem' }}
                              >
                                {blocked ? <i className="bi bi-lock-fill"></i> : 'Pick'}
                              </button>
                            </div>
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            </>
          )}

          {tab === 'board' && (
            <div className="dr-scroll dr-pad">
              <DraftBoard slots={slots} teamOf={teamOf} clubLogos={clubLogos} myTeamId={user_team?.id ?? null}
                currentSeq={state.current_seq ?? null} live={state.status === 'in_progress' || state.status === 'paused'} onOpen={openPlayer} />
            </div>
          )}

          {tab === 'clubs' && (
            <div className="dr-scroll dr-pad">
              <ClubHauls slots={slots} teams={state.teams} teamOf={teamOf} clubLogos={clubLogos} myTeamId={user_team?.id ?? null}
                currentSeq={state.current_seq ?? null} live={state.status === 'in_progress' || state.status === 'paused'} onOpen={openPlayer} />
            </div>
          )}

          {wide && tab === 'queue' && queuePanel}
          {tab === 'chat' && chatPanel}
        </section>

        {wide && (
          <aside ref={sideRef} className="dr-side">
            {user_team && <section className="dr-panel dr-qpanel">{queuePanel}</section>}
            <section className={`dr-panel dr-chatpanel${chatOpen ? '' : ' shut'}`}>{chatPanel}</section>
          </aside>
        )}
      </div>

      {/* Pick confirmation modal */}
      {pendingPickId != null && pendingPickPlayer && (() => {
        const pp = pendingPickPlayer
        const logo = pp.afl_team ? clubLogos[pp.afl_team] : undefined
        return (
          <>
            <div onClick={() => setPendingPickId(null)} className="dn-confirm-back" />
            <div role="dialog" aria-modal="true" aria-label="Confirm pick" className="dn-confirm">
              <div className="pmod-face" style={{ ...clubVars(pp.afl_team), ['--logo' as string]: logo ? `url("${logo}")` : 'none',
                ['--pc' as string]: `var(--pos-${(pp.position || 'MID').split('/')[0].toLowerCase()})`, ['--pc2' as string]: `var(--pos-${((pp.position || 'MID').split('/')[1] || (pp.position || 'MID').split('/')[0]).toLowerCase()})` } as React.CSSProperties}>
                <div className="pmod-face-top">
                  {(pp.position || 'MID').split('/').map(ps => (
                    <span key={ps} className={`pos-badge badge-${ps.toLowerCase()}${pp.position_expected ? ' pos-expected' : ''}`}>{ps}</span>
                  ))}
                </div>
                <div className="pmod-face-id">
                  {logo && <img className="pmod-crest" src={logo} alt="" />}
                  <div style={{ minWidth: 0 }}>
                    <div className="pmod-first">{pp.name.split(' ')[0]}</div>
                    <div className="pmod-sur">{pp.name.split(' ').slice(1).join(' ') || pp.name}</div>
                  </div>
                </div>
                <div className="pmod-face-meta">
                  <span>{pp.afl_team}</span>
                  {pp.age != null && <span>Age {pp.age}</span>}
                </div>
                <div className="pmod-nums" style={{ gridTemplateColumns: 'repeat(3, 1fr)' }}>
                  <div className="pmod-num"><b>{pp.sc_avg != null ? Math.round(pp.sc_avg) : '-'}</b><span>Average</span></div>
                  <div className="pmod-num"><b><span className={`rt ${rtBand(pp.rating)}`}>{pp.rating ?? '-'}</span></b><span>Rating</span></div>
                  <div className="pmod-num"><b><span className={`rt rt-line ${rtBand(pp.potential)}`}>{pp.potential ?? '-'}</span></b><span>Potential</span></div>
                </div>
              </div>
              <div className="dn-confirm-foot">
                <button type="button" className="kx-btn" onClick={() => setPendingPickId(null)}>Cancel</button>
                <button type="button" className="kx-btn kx-btn-gold" onClick={confirmPick}>Draft {pp.name.split(' ').slice(-1)[0]}</button>
              </div>
            </div>
          </>
        )
      })()}

      {/* Pass modal */}
      {showPassModal && (
        <>
          <div onClick={() => setShowPassModal(false)} style={{ position: 'fixed', inset: 0, background: 'rgba(0,0,0,.55)', zIndex: 1055 }} />
          <div role="dialog" aria-modal="true" style={{ position: 'fixed', top: '50%', left: '50%', transform: 'translate(-50%,-50%)', zIndex: 1060, width: '90%', maxWidth: 360, background: '#151518', border: '1px solid #2a292f', borderRadius: 12 }}>
            <div style={{ borderBottom: '1px solid #2a292f', padding: '.75rem 1rem', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <h6 className="fw-bold mb-0" style={{ fontSize: '.9375rem' }}>{passWho === 'You' ? 'Pass and finish your draft?' : `Pass for ${passWho}?`}</h6>
              <button type="button" className="btn-close btn-close-white" onClick={() => setShowPassModal(false)}></button>
            </div>
            <div className="text-center" style={{ padding: '1rem' }}>
              <div style={{ fontSize: '.875rem', color: 'var(--kl-text-primary)', textAlign: 'left', lineHeight: 1.5 }}>
                A pass ends {passWho === 'You' ? 'your' : 'their'} draft: no more picks{passLeft > 1 ? ` (${passLeft} left, this one included)` : ''}, and the order closes up behind {passWho === 'You' ? 'you' : 'them'}.
                The open list spots stay open for SSP signings once the draft is over.
              </div>
            </div>
            <div style={{ borderTop: '1px solid #2a292f', padding: '.75rem 1rem', display: 'flex', gap: '.5rem' }}>
              <button type="button" className="btn btn-outline-secondary btn-sm flex-fill" onClick={() => setShowPassModal(false)}>Cancel</button>
              <button type="button" className="btn btn-warning btn-sm flex-fill" onClick={confirmPass}>Pass</button>
            </div>
          </div>
        </>
      )}

      {/* End draft modal */}
      {showEndDraftModal && (
        <>
          <div onClick={() => setShowEndDraftModal(false)} style={{ position: 'fixed', inset: 0, background: 'rgba(0,0,0,.55)', zIndex: 1055 }} />
          <div role="dialog" aria-modal="true" style={{ position: 'fixed', top: '50%', left: '50%', transform: 'translate(-50%,-50%)', zIndex: 1060, width: '90%', maxWidth: 360, background: '#151518', border: '1px solid #2a292f', borderRadius: 12 }}>
            <div style={{ borderBottom: '1px solid #2a292f', padding: '.75rem 1rem', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <h6 className="fw-bold mb-0" style={{ fontSize: '.9rem', color: '#f85149' }}>End Draft Early?</h6>
              <button type="button" className="btn-close btn-close-white" onClick={() => setShowEndDraftModal(false)}></button>
            </div>
            <div className="text-center" style={{ padding: '1rem' }}>
              <div style={{ fontSize: '.85rem', color: 'var(--kl-text-primary)' }}>
                All remaining picks will be marked as <strong style={{ color: '#d29922' }}>PASS</strong> and the draft will be completed immediately.
              </div>
            </div>
            <div style={{ borderTop: '1px solid #2a292f', padding: '.75rem 1rem', display: 'flex', gap: '.5rem' }}>
              <button type="button" className="btn btn-outline-secondary btn-sm flex-fill" onClick={() => setShowEndDraftModal(false)}>Cancel</button>
              <button type="button" className="btn btn-danger btn-sm flex-fill" onClick={submitEndDraft}>End Draft</button>
            </div>
          </div>
        </>
      )}
    </div>
  )
}

// Error boundary so a render error in the draft room shows a contained
// message (with the error) instead of white-screening the whole site.
class DraftRoomErrorBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  state = { error: null as Error | null }
  static getDerivedStateFromError(error: Error) { return { error } }
  componentDidCatch(error: Error, info: ErrorInfo) { console.error('Draft room crash:', error, info) }
  render() {
    if (this.state.error) {
      return (
        <div className="card mt-4"><div className="card-body">
          <h5 style={{ color: '#f85149' }}><i className="bi bi-exclamation-triangle me-2"></i>Draft room hit an error</h5>
          <p style={{ fontSize: '.85rem', color: 'var(--kl-text-primary)' }}>The draft data still loaded, this is a display glitch, not lost picks. Reload to try again.</p>
          <pre style={{ fontSize: '.8125rem', color: 'var(--kl-text-primary)', whiteSpace: 'pre-wrap', maxHeight: 220, overflow: 'auto' }}>{this.state.error.message}{'\n'}{this.state.error.stack}</pre>
          <button className="btn btn-sm btn-outline-primary mt-2" onClick={() => window.location.reload()}>Reload</button>
        </div></div>
      )
    }
    return this.props.children
  }
}

export function DraftRoomPage() {
  return <DraftRoomErrorBoundary><DraftRoomPageInner /></DraftRoomErrorBoundary>
}
