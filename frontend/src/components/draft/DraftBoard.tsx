import { TeamCrest, type TeamCard } from './TeamCrest'
import { clubVars, ratingTier as rtBand } from '../../lib/clubs'

export interface BoardPick {
  player_id: number | null
  player_name: string | null
  player_position: string | null
  player_afl_team: string | null
  player_rating?: number | null
  player_potential?: number | null
  is_auto_pick: boolean
  is_pass: boolean
}

export interface BoardSlot {
  seq: number
  pick_number: number
  round: number
  team_id: number
  via_team_name?: string | null
  label?: string | null
  pick?: BoardPick
}

interface Common {
  slots: BoardSlot[]
  teamOf: (id: number | null | undefined) => TeamCard | undefined
  clubLogos: Record<string, string>
  myTeamId: number | null
  currentSeq: number | null
  live: boolean
  onOpen: (id: number) => void
}

function splitName(name: string) {
  const parts = name.trim().split(/\s+/)
  return parts.length > 1 ? { first: parts[0], last: parts.slice(1).join(' ') } : { first: '', last: name }
}

function posOf(p?: string | null) {
  const s = (p || '').split('/')
  return { a: (s[0] || '').toLowerCase(), b: (s[1] || s[0] || '').toLowerCase() }
}

/** One slot on the board: the club that picks, then who it took. */
function Cell({ s, c }: { s: BoardSlot; c: Common }) {
  const team = c.teamOf(s.team_id)
  const mine = c.myTeamId != null && s.team_id === c.myTeamId
  const now = c.live && s.seq === c.currentSeq
  const pk = s.pick
  const made = !!pk && !pk.is_pass && !!pk.player_id
  const cls = ['drb-cell', made ? 'made' : pk?.is_pass ? 'pass' : now ? 'now' : 'open', mine ? 'mine' : ''].filter(Boolean).join(' ')
  const head = (
    <div className="drb-top">
      <b>{pk?.is_pass ? '' : s.pick_number}</b>
      <TeamCrest team={team} size={22} />
    </div>
  )
  if (made && pk) {
    const n = splitName(pk.player_name || '')
    const logo = pk.player_afl_team ? c.clubLogos[pk.player_afl_team] : undefined
    const p = posOf(pk.player_position)
    return (
      <button type="button" className={cls} onClick={() => pk.player_id && c.onOpen(pk.player_id)}
        title={`Pick ${s.pick_number}, round ${s.round}: ${pk.player_name}${s.via_team_name ? ` (via ${s.via_team_name})` : ''}`}
        style={{ ...clubVars(pk.player_afl_team), ['--logo' as string]: logo ? `url("${logo}")` : 'none',
          ['--pc' as string]: p.a ? `var(--pos-${p.a})` : 'transparent', ['--pc2' as string]: p.b ? `var(--pos-${p.b})` : 'transparent' } as React.CSSProperties}>
        {head}
        <div className="drb-player">
          {n.first && <span className="drb-first">{n.first}</span>}
          <span className="drb-last">{n.last}</span>
        </div>
        <div className="drb-foot">
          {p.a && <span className={`draft-pos-chip ${p.a}`}>{p.a.toUpperCase()}</span>}
          <span className={`rt ${rtBand(pk.player_rating ?? null)}`}>{pk.player_rating ?? '-'}</span>
          {pk.is_auto_pick && <span className="drb-auto">Auto</span>}
        </div>
      </button>
    )
  }
  return (
    <div className={cls} title={`Pick ${s.pick_number}, round ${s.round}: ${team?.name ?? ''}${s.via_team_name ? ` (via ${s.via_team_name})` : ''}`}>
      {head}
      <div className="drb-team">{team?.name}</div>
      <div className="drb-state">
        {pk?.is_pass ? 'Passed' : now ? 'On the clock' : s.via_team_name ? `via ${s.via_team_name}` : s.label ? s.label : ''}
      </div>
    </div>
  )
}

/** Every pick of the draft, round by round in pick order. */
export function DraftBoard(c: Common) {
  const rounds = new Map<number, BoardSlot[]>()
  for (const s of c.slots) {
    if (!rounds.has(s.round)) rounds.set(s.round, [])
    rounds.get(s.round)!.push(s)
  }
  const cols = Math.max(1, ...[...rounds.values()].map(r => r.length))
  return (
    <div className="drb" style={{ ['--cols' as string]: cols } as React.CSSProperties}>
      {[...rounds.entries()].sort((a, b) => a[0] - b[0]).map(([r, list]) => (
        <div key={r} className="drb-round">
          <div className="drb-rlabel">R{r}</div>
          <div className="drb-row">
            {list.sort((a, b) => a.seq - b.seq).map(s => <Cell key={s.seq} s={s} c={c} />)}
          </div>
        </div>
      ))}
    </div>
  )
}

/** Each club's picks in order, a column a club, yours first. */
export function ClubHauls(c: Common & { teams: { id: number; draft_order: number }[] }) {
  const order = [...c.teams].sort((a, b) => {
    if (a.id === c.myTeamId) return -1
    if (b.id === c.myTeamId) return 1
    return a.draft_order - b.draft_order
  })
  return (
    <div className="drh">
      {order.map(t => {
        const team = c.teamOf(t.id)
        const mine = c.slots.filter(s => s.team_id === t.id).sort((a, b) => a.seq - b.seq)
        const made = mine.filter(s => s.pick && !s.pick.is_pass && s.pick.player_id)
        return (
          <section key={t.id} className={`drh-club${t.id === c.myTeamId ? ' mine' : ''}`}>
            <header className="drh-head">
              <TeamCrest team={team} size={30} />
              <span className="drh-name">{team?.name}</span>
              <span className="drh-count">{mine.some(s => s.pick?.is_pass) ? `${made.length} drafted` : `${made.length}/${mine.length}`}</span>
            </header>
            <ol className="drh-list">
              {mine.map(s => {
                const pk = s.pick
                const now = c.live && s.seq === c.currentSeq
                if (pk && !pk.is_pass && pk.player_id) {
                  const logo = pk.player_afl_team ? c.clubLogos[pk.player_afl_team] : undefined
                  const p = posOf(pk.player_position)
                  return (
                    <li key={s.seq} className="drh-row made">
                      <b>{s.pick_number}</b>
                      <button type="button" className="drh-who" onClick={() => c.onOpen(pk.player_id!)}>
                        {logo ? <img src={logo} alt="" /> : <span className="drq-nologo" />}
                        <span>{pk.player_name}</span>
                      </button>
                      {p.a && <span className={`draft-pos-chip ${p.a}`}>{p.a.toUpperCase()}</span>}
                      <span className={`rt ${rtBand(pk.player_rating ?? null)}`}>{pk.player_rating ?? '-'}</span>
                    </li>
                  )
                }
                return (
                  <li key={s.seq} className={`drh-row ${pk?.is_pass ? 'pass' : now ? 'now' : 'open'}`}>
                    <b>{pk?.is_pass ? '' : s.pick_number}</b>
                    <span className="drh-state">{pk?.is_pass ? 'Passed, no more picks' : now ? 'On the clock' : `Round ${s.round}${s.via_team_name ? `, via ${s.via_team_name}` : ''}`}</span>
                  </li>
                )
              })}
            </ol>
          </section>
        )
      })}
    </div>
  )
}
