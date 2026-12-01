import { useState } from 'react'
import { useParams, Link } from 'react-router'
import { useFetch } from '../../hooks/useFetch'
import { post } from '../../lib/api'
import { Spinner } from '../../components/ui/Spinner'
import { TeamBadge, useTeamAccent } from '../../components/ui/TeamBadge'
import { PlayerFace } from '../../components/ui/PlayerFace'
import { useOpenPlayer } from '../../components/squad/PlayerPopup'
import { usePageState } from '../../lib/pageMemory'
import { ask } from '../../components/ui/dialog'
import './advisor.css'

// My Team > Trade advisor (2026-12-01). Every club's window and lines, and
// trades that suit both sides; each yes or no tunes the next batch.
// Lucas: "pitches good opportunities depending on where that team sits ...
// are they built for the now or for the future? ... as you click no, yes,
// etc. it tunes the trades even more". Model: models/trade_advisor.py.

type Line = 'DEF' | 'MID' | 'FWD' | 'RUC'
interface Club {
  team_id: number; name: string; window: 'now' | 'future' | 'both'; window_words: string
  ranks: number[]; totals: number[]; seasons: number[]; age: number
  strengths: Line[]; weaknesses: Line[]; fading: Line[]; rising: Line[]
  lines: Record<Line, { now: number; later: number; rank_now: number; rank_later: number }>
}
interface P { id: number; name: string; position: string; afl_team: string; age: number | null; rating: number | null; potential: number | null; proj: number[] }
interface Deal { key: string; partner_id: number; partner: string; give: P[]; get: P[]; mine: number[]; theirs: number[]; value_me: number; value_them: number; pitch: string; tuned: number }
interface Data { me: Club; clubs: Club[]; deals: Deal[]; learned: string[]; votes: number; kept: string[]; error?: string }

const LINE_WORD: Record<Line, string> = { DEF: 'Defence', MID: 'Midfield', FWD: 'Attack', RUC: 'Ruck' }
const ord = (n: number) => `${n}${n % 100 >= 11 && n % 100 <= 13 ? 'th' : ({ 1: 'st', 2: 'nd', 3: 'rd' } as Record<number, string>)[n % 10] ?? 'th'}`
const sgn = (v: number) => `${v > 0 ? '+' : v < 0 ? '-' : ''}${Math.abs(Math.round(v))}`

function Ranks({ c }: { c: Club }) {
  return (
    <div className="ad-ranks">
      {c.seasons.map((y, i) => (
        <span key={y} className={`ad-rank r${c.ranks[i]}`}><b>{ord(c.ranks[i])}</b><span>{y}</span></span>
      ))}
    </div>
  )
}

function Lines({ c }: { c: Club }) {
  return (
    <div className="ad-lines">
      {(['DEF', 'MID', 'FWD', 'RUC'] as Line[]).map(l => {
        const x = c.lines[l]
        const tone = x.rank_now <= 2 ? 'good' : x.rank_now >= 5 ? 'bad' : ''
        return (
          <div key={l} className={`ad-line ${tone}`}>
            <span className={`draft-pos-chip ${l.toLowerCase()}`}>{l}</span>
            <span className="ad-line-r"><b>{ord(x.rank_now)}</b> now</span>
            <span className="ad-line-r"><b>{ord(x.rank_later)}</b> in 3 years</span>
          </div>
        )
      })}
    </div>
  )
}

function Who({ p, openPlayer, later }: { p: P; openPlayer: (id: number) => void; later: number }) {
  const [a, b] = [p.proj[0], p.proj[p.proj.length - 1]]
  return (
    <button type="button" className="ad-who" onClick={() => openPlayer(p.id)}>
      <PlayerFace name={p.name} afl_team={p.afl_team} size={44} />
      <span className="ad-who-t">
        <b>{p.name}</b>
        <span><span className={`draft-pos-chip ${(p.position || 'MID').split('/')[0].toLowerCase()}`}>{(p.position || 'MID').split('/')[0]}</span> Age {p.age ?? '?'}</span>
      </span>
      <span className="ad-proj"><b>{Math.round(a)}</b><span>now</span><b className={b > a + 3 ? 'up' : b < a - 3 ? 'down' : ''}>{Math.round(b)}</b><span>{later}</span></span>
    </button>
  )
}

function Gains({ label, v, seasons }: { label: string; v: number[]; seasons: number[] }) {
  return (
    <div className="ad-gains">
      <span className="ad-gains-l">{label}</span>
      {v.map((g, i) => <span key={i} className={`ad-g ${g > 0.5 ? 'up' : g < -0.5 ? 'down' : ''}`}><b>{sgn(g)}</b><span>{seasons[i]}</span></span>)}
    </div>
  )
}

export function TradeAdvisorPage() {
  const { leagueId } = useParams()
  const openPlayer = useOpenPlayer()
  const accent = useTeamAccent()
  const { data, loading, error, refetch } = useFetch<Data>(`/api/leagues/${leagueId}/trade-advisor`)
  const [only, setOnly] = usePageState<number | null>('advisor-club', null)
  const [shortlist, setShortlist] = usePageState<Deal[]>('advisor-shortlist', [])
  const [busy, setBusy] = useState<string | null>(null)

  if (loading && !data) return <div className="kx-page"><Spinner /></div>
  if (error || !data || data.error) return <div className="kx-page"><p className="ad-note">{data?.error || error || 'The advisor could not load.'}</p></div>

  const later = data.me.seasons[data.me.seasons.length - 1]
  const deals = data.deals.filter(d => only == null || d.partner_id === only)

  async function vote(d: Deal, yes: boolean) {
    setBusy(d.key)
    try {
      await post(`/api/leagues/${leagueId}/trade-advisor/vote`, { key: d.key, yes })
      if (yes) setShortlist(s => [d, ...s.filter(x => x.key !== d.key)].slice(0, 12))
      refetch()
    } finally { setBusy(null) }
  }
  async function startOver() {
    if (!(await ask('Forget every yes and no and start the suggestions from scratch?'))) return
    await post(`/api/leagues/${leagueId}/trade-advisor/reset`)
    setShortlist([])
    refetch()
  }
  const build = (d: Deal) => `/leagues/${leagueId}/trades/propose?from=${d.partner_id}&give=${d.give.map(p => p.id).join(',')}&get=${d.get.map(p => p.id).join(',')}`

  return (
    <div className="kx-page ad">
      <div className="page-breadcrumb d-none d-lg-block"><Link to={`/leagues/${leagueId}/trades`}>Trades</Link> / Advisor</div>
      <header className="rb-head">
        <div><h2>Trade advisor</h2><p>Where every club sits, and deals that suit both sides. Say yes or no and the next ones get closer to what you want.</p></div>
      </header>

      <section className="ad-me" style={{ ['--tc' as string]: accent(data.me.team_id).rgb } as React.CSSProperties}>
        <div className="ad-me-h">
          <TeamBadge name={data.me.team_id} size={56} showName={false} />
          <div>
            <h3>{data.me.name} are {data.me.window_words}</h3>
            <p>Your best 23 projects {data.me.totals[0].toLocaleString()} a round this season and {data.me.totals[data.me.totals.length - 1].toLocaleString()} by {later}. Its average age is {data.me.age}.</p>
          </div>
        </div>
        <Ranks c={data.me} />
        <Lines c={data.me} />
      </section>

      <section className="ad-clubs">
        {data.clubs.map(c => (
          <button key={c.team_id} type="button" className={`ad-club${only === c.team_id ? ' on' : ''}`}
            style={{ ['--tc' as string]: accent(c.team_id).rgb } as React.CSSProperties} onClick={() => setOnly(only === c.team_id ? null : c.team_id)}>
            <span className="ad-club-h"><TeamBadge name={c.team_id} size={30} /></span>
            <span className="ad-club-w">{c.window_words[0].toUpperCase() + c.window_words.slice(1)}</span>
            <span className="ad-club-r">{ord(c.ranks[0])} now, {ord(c.ranks[c.ranks.length - 1])} by {later}</span>
            {c.weaknesses.length > 0 && <span className="ad-club-n">Short: {c.weaknesses.map(l => LINE_WORD[l]).join(', ')}</span>}
            {c.strengths.length > 0 && <span className="ad-club-n">Deep: {c.strengths.map(l => LINE_WORD[l]).join(', ')}</span>}
          </button>
        ))}
      </section>

      {(data.learned.length > 0 || data.votes > 0) && (
        <section className="ad-panel ad-learn">
          <div>
            <h3>What it has learned from your {data.votes} {data.votes === 1 ? 'answer' : 'answers'}</h3>
            <ul>{data.learned.map((l, i) => <li key={i}>{l}</li>)}</ul>
            {data.kept.length > 0 && <p className="ad-note">No longer offering: {data.kept.join(', ')}.</p>}
          </div>
          <button type="button" className="kx-btn" onClick={startOver}>Start over</button>
        </section>
      )}

      {shortlist.length > 0 && (
        <section className="ad-panel">
          <h3>Your yeses</h3>
          <ul className="ad-short">
            {shortlist.map(d => (
              <li key={d.key}>
                <TeamBadge name={d.partner_id} size={26} showName={false} />
                <span>Give {d.give.map(p => p.name).join(' and ')} for {d.get.map(p => p.name).join(' and ')}</span>
                <Link className="kx-btn kx-btn-gold" to={build(d)}>Build this offer</Link>
              </li>
            ))}
          </ul>
        </section>
      )}

      <section className="ad-deals">
        {deals.length === 0 && <p className="ad-note">{only != null ? 'Nothing with this club right now. Tap it again to see every club.' : 'No deal suits both sides right now. Lists change after the draft and every trade.'}</p>}
        {deals.map(d => (
          <article key={d.key} className="ad-deal" style={{ ['--tc' as string]: accent(d.partner_id).rgb } as React.CSSProperties}>
            <header><TeamBadge name={d.partner_id} size={34} /><span className="ad-deal-v">Worth {Math.round(d.value_me)} to you, {Math.round(d.value_them)} to them</span></header>
            <div className="ad-swap">
              <div className="ad-side"><span className="ad-side-l">You give</span>{d.give.map(p => <Who key={p.id} p={p} openPlayer={openPlayer} later={later} />)}</div>
              <i className="bi bi-arrow-left-right ad-arrow" />
              <div className="ad-side"><span className="ad-side-l">You get</span>{d.get.map(p => <Who key={p.id} p={p} openPlayer={openPlayer} later={later} />)}</div>
            </div>
            <div className="ad-gain-wrap">
              <Gains label="You, a round" v={d.mine} seasons={data.me.seasons} />
              <Gains label="Them, a round" v={d.theirs} seasons={data.me.seasons} />
            </div>
            <p className="ad-pitch">{d.pitch}</p>
            <footer>
              <button type="button" className="kx-btn" disabled={busy === d.key} onClick={() => vote(d, false)}><i className="bi bi-x-lg" /> No</button>
              <button type="button" className="kx-btn kx-btn-gold" disabled={busy === d.key} onClick={() => vote(d, true)}><i className="bi bi-check-lg" /> Yes, interested</button>
            </footer>
          </article>
        ))}
      </section>

      <section className="ad-panel ad-how">
        <h3>How the advisor works</h3>
        <p>Every player is projected for this season and the next three by the site's dynasty model (current level, personal ceiling, age). Each club's best possible 23 in each season sets its rank, its window and the strength of each line.</p>
        <p>A deal's worth to a club is what it does to that best 23, season by season. A club built for now counts this season most, one built for the future counts the later seasons most. Only deals that leave both clubs better off are shown, because those are the ones that get accepted.</p>
        <p>Your answers are only seen by you. They teach it which players you will not move, what you want back, and whether you are playing for now or later.</p>
      </section>
    </div>
  )
}
