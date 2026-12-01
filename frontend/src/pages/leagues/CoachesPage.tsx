import { useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useParams, Link } from 'react-router'
import { AnimatePresence, motion } from 'framer-motion'
import { useKeptFetch } from '../../hooks/useFetch'
import { Spinner } from '../../components/ui/Spinner'
import { LeagueSubnav } from '../../components/nav/LeagueSubnav'
import { TeamBadge, useTeamAccent } from '../../components/ui/TeamBadge'
import { PlayerFace } from '../../components/ui/PlayerFace'
import { useLeague } from '../../contexts/LeagueContext'
import { usePageState } from '../../lib/pageMemory'
import { useOpenPlayer } from '../../components/squad/PlayerPopup'
import { CountUp } from '../../components/fx/CountUp'
import { Sparkline } from '../../components/fx/Sparkline'
import { useInView } from '../../components/fx/useInView'
import './coaches.css'

// League > Coaches (2026-12-01). Coach IQ, how close each side came to the
// best one its coach could have named every round (models/coach_iq.py), and
// the coaches' achievements, backdated over the whole history
// (models/coach_achievements.py). Lucas: "backdated ... an overall score that
// adjusts each week"; achievements "need a home"; then "beautification is
// key, we dont want static looking shit". The one moment on each view: the
// IQ race drawing itself across the season, and the medals minting.

interface PlayerRef { id: number; name?: string; afl_team?: string; photo_url?: string | null; score: number }
interface Swap { in: PlayerRef; out: PlayerRef; cost: number }
interface Hist { year: number; round: number; iq: number; eff: number | null; league_eff: number }
interface Club {
  team_id: number; name: string; rank: number; iq: number; change: number; efficiency: number
  left: number; left_per_round: number; rounds: number; perfect_rounds: number; history: Hist[]
  worst_rounds: { year: number; round: number; left: number; banked: number; best: number; calls: Swap[] }[]
}
interface IQData {
  clubs: Club[]; latest: { year: number; round: number } | null
  latest_round: { team_id: number; name: string; banked: number; best: number; left: number; eff: number; calls: Swap[] }[]
  how: { start: number; step: number; pull: number; slots: string[] }
}
type Tier = 'bronze' | 'silver' | 'gold'
interface Moment { when: { year?: number; round?: number; date?: string } | null; text: string }
interface MyBadge { key: string; tier: Tier | null; value: number; next: { tier: Tier; need: number; to_go: number } | null; moments: Moment[] }
interface Coach { team_id: number; name: string; points: number; counts: Record<Tier, number>; shame: number; badges: MyBadge[] }
interface Cat { key: string; name: string; group: string; icon: string; steps: number[]; how: string; shame: boolean; holders: { team_id: number; tier: Tier; value: number }[] }
interface AchData { coaches: Coach[]; catalogue: Cat[]; recent: { team_id: number; team: string; key: string; name: string; tier: Tier; shame: boolean; text: string }[] }

const TIER_WORD: Record<Tier, string> = { bronze: 'Bronze', silver: 'Silver', gold: 'Gold' }
const n0 = (v: number) => Math.round(v).toLocaleString()
const signed = (v: number) => `${v > 0 ? '+' : v < 0 ? '-' : ''}${Math.abs(v).toFixed(1)}`

// ── Coach IQ ─────────────────────────────────────────────────────────

/** The season as a race: each club's IQ line draws itself, crest at the end. */
function IQRace({ clubs, myId, focus, setFocus }: { clubs: Club[]; myId: number | null; focus: number | null; setFocus: (id: number | null) => void }) {
  const accent = useTeamAccent()
  const [ref, seen] = useInView<HTMLDivElement>()
  // Drawn in real pixels (no stretched viewBox), so lines keep an even
  // width and draw on to their very end.
  const box = useRef<HTMLDivElement>(null)
  const [W, setW] = useState(1000)
  useLayoutEffect(() => {
    if (!box.current) return
    const ro = new ResizeObserver(es => setW(Math.max(320, Math.round(es[0].contentRect.width))))
    ro.observe(box.current)
    return () => ro.disconnect()
  }, [])
  const H = W < 600 ? 280 : 380, L = 46, R = W < 600 ? 96 : 132, T = 18, B = 30
  const n = clubs[0]?.history.length ?? 0
  const all = clubs.flatMap(c => c.history.map(h => h.iq))
  const lo = Math.floor((Math.min(...all) - 2) / 5) * 5, hi = Math.ceil((Math.max(...all) + 2) / 5) * 5
  const x = (i: number) => L + (n > 1 ? i / (n - 1) : 0) * (W - L - R)
  const y = (v: number) => T + (1 - (v - lo) / (hi - lo)) * (H - T - B)
  const grid: number[] = []
  for (let v = lo; v <= hi; v += 5) grid.push(v)
  // crests at the line ends, pushed apart so none overlap
  const ends = clubs.map(c => ({ id: c.team_id, iq: c.iq, y: y(c.history[n - 1]?.iq ?? c.iq) })).sort((a, b) => a.y - b.y)
  const gap = 34
  for (let pass = 0; pass < 8; pass++) {
    for (let i = 1; i < ends.length; i++) {
      const d = ends[i].y - ends[i - 1].y
      if (d < gap) { const push = (gap - d) / 2; ends[i - 1].y -= push; ends[i].y += push }
    }
  }
  const step = W < 600 ? (n > 12 ? 6 : 3) : n > 16 ? 4 : n > 8 ? 2 : 1
  return (
    <div ref={box}>
    <div ref={ref} className={`co-race${seen ? ' on' : ''}${focus != null ? ' focus' : ''}`} style={{ height: H }}>
      <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} aria-label="Coach IQ through the season">
        {grid.map(v => (
          <g key={v}>
            <line x1={L} x2={W - R + 18} y1={y(v)} y2={y(v)} className={v === 100 ? 'base' : ''} />
            <text x={L - 10} y={y(v) + 4} textAnchor="end">{v}</text>
          </g>
        ))}
        {clubs[0]?.history.map((h, i) => (i % step === 0 || (i === n - 1 && (n - 1) % step >= step / 2)) && (
          <text key={i} x={x(i)} y={H - 8} textAnchor="middle">R{h.round}</text>
        ))}
        {clubs.map((c, k) => {
          const d = c.history.map((h, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)},${y(h.iq).toFixed(1)}`).join(' ')
          const on = focus === c.team_id
          return (
            <path key={c.team_id} d={d} pathLength={1} className={`co-line${on ? ' on' : ''}${c.team_id === myId ? ' mine' : ''}`}
              stroke={accent(c.team_id).hex} style={{ transitionDelay: `${k * 0.12}s` }}
              onMouseEnter={() => setFocus(c.team_id)} onMouseLeave={() => setFocus(null)} />
          )
        })}
      </svg>
      {ends.map((e, k) => (
        <button key={e.id} type="button" className={`co-end${focus === e.id ? ' on' : ''}`}
          style={{ top: e.y, transitionDelay: `${1.4 + k * 0.08}s`, ['--tc' as string]: accent(e.id).rgb } as React.CSSProperties}
          onMouseEnter={() => setFocus(e.id)} onMouseLeave={() => setFocus(null)} onFocus={() => setFocus(e.id)} onBlur={() => setFocus(null)}>
          <TeamBadge name={e.id} size={28} showName={false} /><b>{e.iq.toFixed(1)}</b>
        </button>
      ))}
    </div>
    </div>
  )
}

function Face({ p, tone, openPlayer }: { p: PlayerRef; tone: 'in' | 'out'; openPlayer: (id: number) => void }) {
  return (
    <button type="button" className={`co-face ${tone}`} onClick={() => openPlayer(p.id)} title={p.name}>
      <PlayerFace name={p.name} afl_team={p.afl_team} photo_url={p.photo_url} size={34} />
      <span className="co-face-t"><b>{p.name}</b><span>{n0(p.score)} {tone === 'in' ? 'on the bench' : 'in the side'}</span></span>
    </button>
  )
}

function Calls({ calls, openPlayer }: { calls: Swap[]; openPlayer: (id: number) => void }) {
  if (!calls.length) return <p className="co-none">Nothing better on the list. The best side possible.</p>
  return (
    <ul className="co-calls">
      {calls.map((c, i) => (
        <li key={i}>
          <Face p={c.in} tone="in" openPlayer={openPlayer} />
          <Face p={c.out} tone="out" openPlayer={openPlayer} />
          <span className="co-cost"><b>{n0(c.cost)}</b><span>points</span></span>
        </li>
      ))}
    </ul>
  )
}

function IQView({ data, myId }: { data: IQData; myId: number | null }) {
  const accent = useTeamAccent()
  const openPlayer = useOpenPlayer()
  const [focus, setFocus] = useState<number | null>(null)
  const [open, setOpen] = usePageState<number | null>('coachiq-open', myId)
  const mine = data.clubs.find(c => c.team_id === myId)
  const lo = Math.min(...data.clubs.flatMap(c => c.history.map(h => h.iq)))
  const hi = Math.max(...data.clubs.flatMap(c => c.history.map(h => h.iq)))

  return (
    <>
      <section className="co-panel co-hero">
        <IQRace clubs={data.clubs} myId={myId} focus={focus} setFocus={setFocus} />
      </section>

      <section className="co-board">
        {data.clubs.map((c, i) => (
          <motion.button key={c.team_id} type="button"
            className={`co-row${c.team_id === myId ? ' mine' : ''}${open === c.team_id ? ' open' : ''}${focus === c.team_id ? ' hot' : ''}`}
            style={{ ['--tc' as string]: accent(c.team_id).rgb } as React.CSSProperties}
            initial={{ opacity: 0, x: -12 }} animate={{ opacity: 1, x: 0 }} transition={{ delay: 0.15 + i * 0.06, duration: 0.4, ease: [0.16, 1, 0.3, 1] }}
            onMouseEnter={() => setFocus(c.team_id)} onMouseLeave={() => setFocus(null)}
            onClick={() => setOpen(open === c.team_id ? null : c.team_id)}>
            <span className="co-rank">{c.rank}</span>
            <TeamBadge name={c.team_id} size={44} showName={false} />
            <span className="co-name">{c.name}</span>
            <Sparkline values={c.history.map(h => h.iq)} color={accent(c.team_id).hex} width={130} height={34} min={lo} max={hi} />
            <span className="co-iq"><CountUp value={c.iq} decimals={1} /><em className={c.change > 0 ? 'up' : c.change < 0 ? 'down' : ''}>{signed(c.change)}</em></span>
            <span className="co-stat"><b><CountUp value={c.efficiency} decimals={1} />%</b><span>Of the best side</span></span>
            <span className="co-stat"><b><CountUp value={c.left_per_round} /></b><span>Left a round</span></span>
            <span className="co-stat"><b>{c.perfect_rounds}</b><span>Perfect weeks</span></span>
          </motion.button>
        ))}
      </section>

      <AnimatePresence mode="wait">
        {open != null && (() => {
          const c = data.clubs.find(x => x.team_id === open)
          if (!c) return null
          return (
            <motion.section key={c.team_id} className="co-panel" style={{ ['--tc' as string]: accent(c.team_id).rgb } as React.CSSProperties}
              initial={{ opacity: 0, y: 14 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -8 }} transition={{ duration: 0.3 }}>
              <h3 className="co-club-h"><TeamBadge name={c.team_id} size={32} /><span>Costliest rounds</span></h3>
              <div className="co-latest">
                {c.worst_rounds.map(w => (
                  <article key={`${w.year}-${w.round}`} className="co-lr">
                    <header><b className="co-lr-r">Round {w.round}, {w.year}</b><span className="co-lr-num"><b>{n0(w.left)}</b> left</span></header>
                    <div className="co-meter"><i style={{ width: `${(w.banked / w.best) * 100}%` }} /></div>
                    <p className="co-lr-line">Banked {n0(w.banked)} of a possible {n0(w.best)}</p>
                    <Calls calls={w.calls} openPlayer={openPlayer} />
                  </article>
                ))}
              </div>
            </motion.section>
          )
        })()}
      </AnimatePresence>

      {data.latest && (
        <section className="co-panel">
          <h3>Round {data.latest.round}, {data.latest.year}: the calls that cost</h3>
          <div className="co-latest">
            {data.latest_round.map(r => (
              <article key={r.team_id} className="co-lr" style={{ ['--tc' as string]: accent(r.team_id).rgb } as React.CSSProperties}>
                <header><TeamBadge name={r.team_id} size={30} /><span className="co-lr-num"><b>{n0(r.left)}</b> left</span></header>
                <div className="co-meter"><i style={{ width: `${r.eff}%` }} /></div>
                <p className="co-lr-line">Banked {n0(r.banked)} of a possible {n0(r.best)}, {r.eff.toFixed(1)}%</p>
                <Calls calls={r.calls} openPlayer={openPlayer} />
              </article>
            ))}
          </div>
        </section>
      )}

      <section className="co-panel co-how">
        <h3>How Coach IQ works</h3>
        <p>Every round, the site finds the best 23 your named list could have fielded ({['DEF', 'MID', 'FWD', 'RUC'].map(p => `${data.how.slots.filter(s => s === p).length} ${p}`).join(', ')} and a flex), using the positions players held that season, and compares it with what you banked, emergencies included.</p>
        <p>A round scores 100 plus {data.how.step} for every 1% you beat the league's average that round, or minus if you fell short. Your IQ moves {Math.round(data.how.pull * 100)}% of the way to that score each week, so recent rounds count most and one bad week does not sink you. Everyone started on {data.how.start}.</p>
        <p>Opening Round, when most clubs do not play, and the last round of a season with no finals, when sides are loaded for the 7s, are left out.{mine ? ` You have left ${n0(mine.left)} on the bench in ${mine.rounds} counted rounds.` : ''}</p>
      </section>
    </>
  )
}

// ── Achievements ─────────────────────────────────────────────────────

/** A minted medal: metal rim, struck face, the icon engraved; a sheen passes once. */
function Medal({ tier, icon, size = 52, shame = false, locked = false }: { tier: Tier | null; icon: string; size?: number; shame?: boolean; locked?: boolean }) {
  const [ref, seen] = useInView<HTMLSpanElement>()
  return (
    <span ref={ref} className={`co-coin ${shame ? 'shame' : tier ?? ''}${locked ? ' locked' : ''}${seen ? ' shine' : ''}`} style={{ width: size, height: size, fontSize: size * 0.42 }}>
      <span className="co-coin-face"><i className={`bi ${icon}`} /></span>
    </span>
  )
}

function Progress({ pct, tier }: { pct: number; tier: Tier }) {
  const [ref, seen] = useInView<HTMLDivElement>()
  return <div ref={ref} className="co-bar"><i style={{ width: seen ? `${pct}%` : '0%' }} className={tier} /></div>
}

function stepText(c: Cat, v: number) {
  return c.steps.map((s, i) => `${['Bronze', 'Silver', 'Gold'][i]} ${s.toLocaleString()}`).join(', ') + (v ? `. Yours: ${v.toLocaleString()}` : '')
}

function BadgesView({ data, myId }: { data: AchData; myId: number | null }) {
  const accent = useTeamAccent()
  const [who, setWho] = usePageState<number | null>('coachbadges-who', myId ?? data.coaches[0]?.team_id ?? null)
  const coach = data.coaches.find(c => c.team_id === who) ?? data.coaches[0]
  const groups = useMemo(() => {
    const out: Record<string, Cat[]> = {}
    data.catalogue.forEach(c => { (out[c.group] ||= []).push(c) })
    return out
  }, [data])
  const mine = (key: string) => coach?.badges.find(b => b.key === key)
  const top = Math.max(1, ...data.coaches.map(c => c.points))

  return (
    <>
      <section className="co-cabinets">
        {data.coaches.map((c, i) => (
          <motion.button key={c.team_id} type="button" className={`co-cab${c.team_id === coach?.team_id ? ' on' : ''}`}
            style={{ ['--tc' as string]: accent(c.team_id).rgb } as React.CSSProperties}
            initial={{ opacity: 0, x: -12 }} animate={{ opacity: 1, x: 0 }} transition={{ delay: 0.1 + i * 0.06, duration: 0.4 }}
            onClick={() => setWho(c.team_id)}>
            <span className="co-rank">{i + 1}</span>
            <TeamBadge name={c.team_id} size={40} showName={false} />
            <span className="co-name">{c.name}</span>
            <span className="co-cab-bar"><i style={{ width: `${(c.points / top) * 100}%` }} /></span>
            <span className="co-counts">
              {(['gold', 'silver', 'bronze'] as Tier[]).map(t => (
                <span key={t} className="co-count"><Medal tier={t} icon="bi-star-fill" size={26} /><b>{c.counts[t]}</b></span>
              ))}
            </span>
            <span className="co-pts"><b><CountUp value={c.points} /></b><span>Points</span></span>
          </motion.button>
        ))}
      </section>

      {data.recent.length > 0 && (
        <section className="co-panel">
          <h3>Latest earned</h3>
          <ul className="co-recent">
            {data.recent.slice(0, 8).map((r, i) => {
              const cat = data.catalogue.find(c => c.key === r.key)!
              return (
                <li key={i} style={{ ['--tc' as string]: accent(r.team_id).rgb } as React.CSSProperties}>
                  <Medal tier={r.tier} icon={cat.icon} size={44} shame={r.shame} />
                  <span><b>{r.name}</b><span className="co-recent-who"><TeamBadge name={r.team_id} size={20} />{!r.shame && <em className={`co-tw ${r.tier}`}>{TIER_WORD[r.tier]}</em>}</span><span className="co-recent-t">{r.text}</span></span>
                </li>
              )
            })}
          </ul>
        </section>
      )}

      {coach && (
        <AnimatePresence mode="wait">
          <motion.section key={coach.team_id} className="co-panel co-cabinet" style={{ ['--tc' as string]: accent(coach.team_id).rgb } as React.CSSProperties}
            initial={{ opacity: 0, y: 16 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -10 }} transition={{ duration: 0.32 }}>
            <h3 className="co-club-h"><TeamBadge name={coach.team_id} size={36} /><span>Trophy cabinet</span></h3>
            {Object.entries(groups).map(([g, cats]) => (
              <div key={g} className={`co-group${g === 'Shame' ? ' shame' : ''}`}>
                <h4>{g === 'Shame' ? 'Hall of shame, never scores' : g}</h4>
                <div className="co-tiles">
                  {cats.map(c => {
                    const b = mine(c.key)
                    const v = b?.value ?? 0
                    const nx = b?.next
                    const pct = nx ? Math.max(4, Math.min(100, (v / nx.need) * 100)) : 100
                    return (
                      <article key={c.key} className={`co-tile${b?.tier ? ' got ' + (c.shame ? 'shame' : b.tier) : ''}`}>
                        <div className="co-tile-h">
                          <Medal tier={b?.tier ?? null} icon={c.icon} shame={c.shame && !!b?.tier} locked={!b?.tier} />
                          <div>
                            <b>{c.name}</b>
                            <span className="co-tier">{b?.tier ? (c.shame ? (b.value > 1 ? `${b.value} times` : 'Once') : TIER_WORD[b.tier]) : 'Not yet'}</span>
                          </div>
                        </div>
                        <p className="co-how-t">{c.how}</p>
                        {!c.shame && (
                          <div className="co-prog">
                            <Progress pct={pct} tier={nx?.tier ?? 'gold'} />
                            <span>{nx ? `${nx.to_go.toLocaleString()} more for ${TIER_WORD[nx.tier]}` : 'Gold, the top step'}</span>
                          </div>
                        )}
                        <p className="co-steps">{stepText(c, v)}</p>
                        {b && b.moments.length > 0 && (
                          <ul className="co-moments">{b.moments.slice(0, 3).map((m, i) => <li key={i}>{m.text}</li>)}</ul>
                        )}
                        {c.holders.length > 0 && (
                          <div className="co-holders">
                            {c.holders.map(h => (
                              <span key={h.team_id} className={`co-holder ${c.shame ? 'shame' : h.tier}`} title={`${data.coaches.find(x => x.team_id === h.team_id)?.name}: ${c.shame ? h.value : TIER_WORD[h.tier]}`}>
                                <TeamBadge name={h.team_id} size={24} showName={false} />
                              </span>
                            ))}
                          </div>
                        )}
                      </article>
                    )
                  })}
                </div>
              </div>
            ))}
          </motion.section>
        </AnimatePresence>
      )}

      <section className="co-panel co-how">
        <h3>How the cabinet scores</h3>
        <p>Every badge has three steps. Bronze is worth 1 point, silver 2 and gold 4, and only your best step on each badge counts. Badges are worked out from the league's whole history, so everything already done counts. The hall of shame is for fun and never scores.</p>
      </section>
    </>
  )
}

export function CoachesPage() {
  const { leagueId } = useParams()
  const { league } = useLeague()
  const myId = league?.user_team?.id ?? null
  const [view, setView] = usePageState<'iq' | 'badges'>('coaches-view', 'iq')
  const iq = useKeptFetch<IQData>(view === 'iq' ? `/api/leagues/${leagueId}/coach-iq` : null)
  const ach = useKeptFetch<AchData>(view === 'badges' ? `/api/leagues/${leagueId}/achievements` : null)
  const loading = view === 'iq' ? iq.loading && !iq.data : ach.loading && !ach.data

  return (
    <div className="kx-page co">
      <div className="d-none d-lg-block"><LeagueSubnav active="coaches" leagueId={leagueId!} /></div>
      <div className="page-breadcrumb d-none d-lg-block"><Link to={`/leagues/${leagueId}`}>League</Link> / Coaches</div>
      <header className="rb-head">
        <div>
          <h2>{view === 'iq' ? 'Coach IQ' : 'Achievements'}</h2>
          <p>{view === 'iq' ? 'How close every side came to the best one its coach could have named, every round since the start.' : "Every coach's badges, earned from the league's whole history."}</p>
        </div>
        <div className="hb2-views" role="tablist">
          <button type="button" role="tab" aria-selected={view === 'iq'} className={view === 'iq' ? 'on' : ''} onClick={() => setView('iq')}>Coach IQ</button>
          <button type="button" role="tab" aria-selected={view === 'badges'} className={view === 'badges' ? 'on' : ''} onClick={() => setView('badges')}>Achievements</button>
        </div>
      </header>
      {loading ? <Spinner /> : view === 'iq'
        ? (iq.data && (iq.data.clubs.length ? <IQView data={iq.data} myId={myId} /> : <p className="co-none">No completed rounds yet.</p>))
        : (ach.data && <BadgesView data={ach.data} myId={myId} />)}
    </div>
  )
}
