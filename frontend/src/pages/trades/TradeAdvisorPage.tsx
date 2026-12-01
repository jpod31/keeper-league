import { useState } from 'react'
import { useParams, Link } from 'react-router'
import { AnimatePresence, motion } from 'framer-motion'
import { useFetch } from '../../hooks/useFetch'
import { post } from '../../lib/api'
import { Spinner } from '../../components/ui/Spinner'
import { TeamBadge, useTeamAccent } from '../../components/ui/TeamBadge'
import { PlayerFace } from '../../components/ui/PlayerFace'
import { useOpenPlayer } from '../../components/squad/PlayerPopup'
import { usePageState } from '../../lib/pageMemory'
import { ask } from '../../components/ui/dialog'
import { useInView } from '../../components/fx/useInView'
import { CountUp } from '../../components/fx/CountUp'
import './advisor.css'

// My Team > Trade advisor (2026-12-01). Every club's window and lines, and
// trades that suit both sides; each yes or no tunes the next batch.
// Lucas: "pitches good opportunities depending on where that team sits ...
// are they built for the now or for the future? ... as you click no, yes,
// etc. it tunes the trades even more", then "beautification is key".
// The moments: the rank paths draw themselves; a deal you answer is stamped
// and thrown off the stack in the direction of your answer.

type Line = 'DEF' | 'MID' | 'FWD' | 'RUC'
interface Club {
  team_id: number; name: string; window: 'now' | 'future' | 'both'; window_words: string
  ranks: number[]; totals: number[]; seasons: number[]; age: number
  strengths: Line[]; weaknesses: Line[]; fading: Line[]; rising: Line[]
  lines: Record<Line, { now: number; later: number; rank_now: number; rank_later: number }>
}
interface P { id: number; name: string; position: string; afl_team: string; age: number | null; rating: number | null; potential: number | null; proj: number[]; photo_url?: string | null }
interface Deal { key: string; partner_id: number; partner: string; give: P[]; get: P[]; mine: number[]; theirs: number[]; value_me: number; value_them: number; pitch: string; tuned: number }
interface Data { me: Club; clubs: Club[]; deals: Deal[]; learned: string[]; votes: number; kept: string[]; error?: string }

const LINE_WORD: Record<Line, string> = { DEF: 'Defence', MID: 'Midfield', FWD: 'Attack', RUC: 'Ruck' }
const ord = (n: number) => `${n}${n % 100 >= 11 && n % 100 <= 13 ? 'th' : ({ 1: 'st', 2: 'nd', 3: 'rd' } as Record<number, string>)[n % 10] ?? 'th'}`
const sgn = (v: number) => `${v > 0 ? '+' : v < 0 ? '-' : ''}${Math.abs(Math.round(v))}`
const capital = (s: string) => s[0].toUpperCase() + s.slice(1)

/** Rank by season: 1st at the top. Mine drawn bold, the league faint behind. */
function RankPaths({ me, clubs, size, big = false }: { me: Club; clubs: Club[]; size: number; big?: boolean }) {
  const accent = useTeamAccent()
  const [ref, seen] = useInView<HTMLDivElement>()
  const n = me.seasons.length, teams = Math.max(2, size)
  const W = big ? 520 : 150, H = big ? 190 : 56, L = big ? 40 : 6, R = big ? 18 : 6, T = big ? 16 : 6, B = big ? 28 : 6
  const x = (i: number) => L + (i / (n - 1)) * (W - L - R)
  const y = (r: number) => T + ((r - 1) / (teams - 1)) * (H - T - B)
  const path = (c: Club) => c.ranks.map((r, i) => `${i ? 'L' : 'M'}${x(i)},${y(r)}`).join(' ')
  return (
    <div ref={ref} className={`ad-paths${seen ? ' on' : ''}${big ? ' big' : ''}`}>
      <svg width={big ? '100%' : W} height={big ? undefined : H} viewBox={`0 0 ${W} ${H}`} aria-label={`${me.name}: ${me.ranks.map(ord).join(', ')}`}>
        {big && Array.from({ length: teams }, (_, i) => i + 1).map(r => (
          <g key={r}><line x1={L} x2={W - R} y1={y(r)} y2={y(r)} /><text x={L - 10} y={y(r) + 4} textAnchor="end">{ord(r)}</text></g>
        ))}
        {big && me.seasons.map((s, i) => <text key={s} x={x(i)} y={H - 6} textAnchor="middle">{s}</text>)}
        {big && clubs.map(c => <path key={c.team_id} d={path(c)} className="ad-path faint" stroke={accent(c.team_id).hex} pathLength={1} />)}
        <path d={path(me)} className="ad-path mine" stroke={accent(me.team_id).hex} pathLength={1} />
        {me.ranks.map((r, i) => <circle key={i} cx={x(i)} cy={y(r)} r={big ? 6 : 3.5} fill={accent(me.team_id).hex} className="ad-dot" style={{ transitionDelay: `${0.25 + i * 0.22}s` }} />)}
      </svg>
    </div>
  )
}

function Who({ p, openPlayer, later }: { p: P; openPlayer: (id: number) => void; later: number }) {
  const [a, b] = [p.proj[0], p.proj[p.proj.length - 1]]
  const pos = (p.position || 'MID').split('/')[0]
  return (
    <button type="button" className="ad-who" onClick={() => openPlayer(p.id)}>
      <PlayerFace name={p.name} afl_team={p.afl_team} photo_url={p.photo_url} size={50} />
      <span className="ad-who-t">
        <b>{p.name}</b>
        <span><span className={`draft-pos-chip ${pos.toLowerCase()}`}>{pos}</span> Age {p.age ?? '?'}</span>
      </span>
      <span className="ad-proj">
        <span><b>{Math.round(a)}</b> now</span>
        <span><b className={b > a + 3 ? 'up' : b < a - 3 ? 'down' : ''}>{Math.round(b)}</b> in {later}</span>
      </span>
    </button>
  )
}

/** Gain by season as bars either side of zero: right and green is better. */
function Gains({ label, v, seasons, max }: { label: string; v: number[]; seasons: number[]; max: number }) {
  const [ref, seen] = useInView<HTMLDivElement>()
  return (
    <div ref={ref} className={`ad-gains${seen ? ' on' : ''}`}>
      <span className="ad-gains-l">{label}</span>
      {v.map((g, i) => {
        const w = Math.min(50, (Math.abs(g) / max) * 50)
        return (
          <span key={i} className="ad-g">
            <span className="ad-g-track"><i className={g >= 0 ? 'up' : 'down'} style={{ width: seen ? `${w}%` : '0%', [g >= 0 ? 'left' : 'right']: '50%', transitionDelay: `${i * 0.08}s` }} /></span>
            <span className="ad-g-n"><b className={g > 0.5 ? 'up' : g < -0.5 ? 'down' : ''}>{sgn(g)}</b> {seasons[i]}</span>
          </span>
        )
      })}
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
  const [stamp, setStamp] = useState<Record<string, 'yes' | 'no'>>({})
  const [gone, setGone] = useState<Record<string, 'yes' | 'no'>>({})

  if (loading && !data) return <div className="kx-page ad"><div className="ad-loading"><Spinner /><p>Projecting every list for the next four seasons</p></div></div>
  if (error || !data || data.error) return <div className="kx-page"><p className="ad-note">{data?.error || error || 'The advisor could not load.'}</p></div>

  const later = data.me.seasons[data.me.seasons.length - 1]
  const deals = data.deals.filter(d => (only == null || d.partner_id === only) && !gone[d.key])
  const max = Math.max(8, ...data.deals.flatMap(d => [...d.mine, ...d.theirs].map(Math.abs)))

  async function vote(d: Deal, yes: boolean) {
    const dir = yes ? 'yes' : 'no'
    setStamp(s => ({ ...s, [d.key]: dir }))
    await new Promise(r => setTimeout(r, 380))
    setGone(g => ({ ...g, [d.key]: dir }))
    if (yes) setShortlist(s => [d, ...s.filter(x => x.key !== d.key)].slice(0, 12))
    try { await post(`/api/leagues/${leagueId}/trade-advisor/vote`, { key: d.key, yes }) } finally { refetch() }
  }
  async function startOver() {
    if (!(await ask('Forget every yes and no and start the suggestions from scratch?'))) return
    await post(`/api/leagues/${leagueId}/trade-advisor/reset`)
    setShortlist([]); setGone({}); setStamp({})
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
        <div className="ad-me-l">
          <div className="ad-me-h">
            <TeamBadge name={data.me.team_id} size={64} showName={false} />
            <div>
              <span className="ad-me-name">{data.me.name}</span>
              <h3>{capital(data.me.window_words)}</h3>
            </div>
          </div>
          <div className="ad-me-nums">
            <span><b><CountUp value={data.me.totals[0]} /></b>a round in {data.me.seasons[0]}</span>
            <span><b><CountUp value={data.me.totals[data.me.totals.length - 1]} /></b>a round in {later}</span>
            <span><b>{data.me.age}</b>average age of your best 23</span>
          </div>
          <div className="ad-lines">
            {(['DEF', 'MID', 'FWD', 'RUC'] as Line[]).map(l => {
              const x = data.me.lines[l]
              const tone = x.rank_now <= 2 ? 'good' : x.rank_now >= 5 ? 'bad' : ''
              return (
                <div key={l} className={`ad-line ${tone}`}>
                  <span className={`draft-pos-chip ${l.toLowerCase()}`}>{l}</span>
                  <span className="ad-line-r"><b>{ord(x.rank_now)}</b> now</span>
                  <i className={`bi ${x.rank_later < x.rank_now ? 'bi-arrow-up-right up' : x.rank_later > x.rank_now ? 'bi-arrow-down-right down' : 'bi-arrow-right'}`} />
                  <span className="ad-line-r"><b>{ord(x.rank_later)}</b> in {later}</span>
                </div>
              )
            })}
          </div>
        </div>
        <div className="ad-me-r">
          <span className="ad-me-k">Your rank, season by season</span>
          <RankPaths me={data.me} clubs={data.clubs} size={data.clubs.length + 1} big />
        </div>
      </section>

      <section className="ad-clubs">
        {data.clubs.map(c => (
          <button key={c.team_id} type="button" className={`ad-club${only === c.team_id ? ' on' : ''}`}
            style={{ ['--tc' as string]: accent(c.team_id).rgb } as React.CSSProperties} onClick={() => setOnly(only === c.team_id ? null : c.team_id)}
            aria-pressed={only === c.team_id}>
            <span className="ad-club-h"><TeamBadge name={c.team_id} size={30} /></span>
            <span className="ad-club-w">{capital(c.window_words)}</span>
            <RankPaths me={c} clubs={[]} size={data.clubs.length + 1} />
            <span className="ad-club-r">{ord(c.ranks[0])} now, {ord(c.ranks[c.ranks.length - 1])} by {later}</span>
            {c.weaknesses.length > 0 && <span className="ad-club-n bad">Short: {c.weaknesses.map(l => LINE_WORD[l]).join(', ')}</span>}
            {c.strengths.length > 0 && <span className="ad-club-n good">Deep: {c.strengths.map(l => LINE_WORD[l]).join(', ')}</span>}
          </button>
        ))}
      </section>

      {(data.learned.length > 0 || data.votes > 0) && (
        <section className="ad-panel ad-learn">
          <div>
            <h3>What it has learned from your {data.votes} {data.votes === 1 ? 'answer' : 'answers'}</h3>
            {data.learned.length ? <ul>{data.learned.map((l, i) => <li key={i}>{l}</li>)}</ul> : <p className="ad-note">Nothing certain yet. A few more answers and it will start to show what it sees.</p>}
            {data.kept.length > 0 && <p className="ad-note">No longer offering: {data.kept.join(', ')}.</p>}
          </div>
          <button type="button" className="kx-btn" onClick={startOver}>Start over</button>
        </section>
      )}

      <AnimatePresence>
        {shortlist.length > 0 && (
          <motion.section className="ad-panel ad-yes" initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0 }}>
            <h3>Your yeses</h3>
            <ul className="ad-short">
              <AnimatePresence initial={false}>
                {shortlist.map(d => (
                  <motion.li key={d.key} layout initial={{ opacity: 0, x: 40 }} animate={{ opacity: 1, x: 0 }} exit={{ opacity: 0 }}>
                    <TeamBadge name={d.partner_id} size={28} showName={false} />
                    <span>Give <b>{d.give.map(p => p.name).join(' and ')}</b> for <b>{d.get.map(p => p.name).join(' and ')}</b></span>
                    <Link className="kx-btn kx-btn-gold" to={build(d)}>Build this offer</Link>
                  </motion.li>
                ))}
              </AnimatePresence>
            </ul>
          </motion.section>
        )}
      </AnimatePresence>

      <section className="ad-deals">
        {deals.length === 0 && <p className="ad-note">{only != null ? 'Nothing with this club right now. Tap it again to see every club.' : 'No deal suits both sides right now. Lists change after the draft and every trade.'}</p>}
        <AnimatePresence mode="popLayout" custom={gone}>
          {deals.map(d => (
            <motion.article key={d.key} className="ad-deal" layout
              style={{ ['--tc' as string]: accent(d.partner_id).rgb } as React.CSSProperties}
              initial={{ opacity: 0, y: 24, scale: 0.98 }} animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, x: stamp[d.key] === 'yes' ? 420 : -420, rotate: stamp[d.key] === 'yes' ? 8 : -8, transition: { duration: 0.45, ease: [0.4, 0, 0.2, 1] } }}
              transition={{ duration: 0.4, ease: [0.16, 1, 0.3, 1] }}>
              {stamp[d.key] && <span className={`ad-stamp ${stamp[d.key]}`}>{stamp[d.key] === 'yes' ? 'Interested' : 'Pass'}</span>}
              <header>
                <TeamBadge name={d.partner_id} size={36} />
                <span className="ad-deal-v"><b>{Math.round(d.value_me)}</b> to you <b>{Math.round(d.value_them)}</b> to them</span>
              </header>
              <div className="ad-swap">
                <div className="ad-side give"><span className="ad-side-l">You give</span>{d.give.map(p => <Who key={p.id} p={p} openPlayer={openPlayer} later={later} />)}</div>
                <span className="ad-arrow"><i className="bi bi-arrow-left-right" /></span>
                <div className="ad-side get"><span className="ad-side-l">You get</span>{d.get.map(p => <Who key={p.id} p={p} openPlayer={openPlayer} later={later} />)}</div>
              </div>
              <div className="ad-gain-wrap">
                <Gains label="You, a round" v={d.mine} seasons={data.me.seasons} max={max} />
                <Gains label="Them, a round" v={d.theirs} seasons={data.me.seasons} max={max} />
              </div>
              <p className="ad-pitch">{d.pitch}</p>
              <footer>
                <button type="button" className="ad-vote no" disabled={!!stamp[d.key]} onClick={() => vote(d, false)}><i className="bi bi-x-lg" /> Pass</button>
                <button type="button" className="ad-vote yes" disabled={!!stamp[d.key]} onClick={() => vote(d, true)}><i className="bi bi-check-lg" /> Interested</button>
              </footer>
            </motion.article>
          ))}
        </AnimatePresence>
      </section>

      <section className="ad-panel ad-how">
        <h3>How the advisor works</h3>
        <p>Every player is projected for this season and the next three by the site's dynasty model: his current level, his personal ceiling and his age. Each club's best possible 23 in each season sets its rank, its window and the strength of each line.</p>
        <p>A deal's worth to a club is what it does to that best 23, season by season. A club built for now counts this season most; one built for the future counts the later seasons most. Only deals that leave both clubs better off are shown, because those are the ones that get accepted.</p>
        <p>Your answers are only seen by you. They teach it which players you will not move, what you want back, and whether you are playing for now or later.</p>
      </section>
    </div>
  )
}
