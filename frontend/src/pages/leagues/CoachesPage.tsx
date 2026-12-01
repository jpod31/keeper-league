import { useMemo } from 'react'
import { useParams, Link } from 'react-router'
import { ResponsiveContainer, LineChart, Line, XAxis, YAxis, Tooltip, CartesianGrid, ReferenceLine } from 'recharts'
import { useKeptFetch } from '../../hooks/useFetch'
import { Spinner } from '../../components/ui/Spinner'
import { LeagueSubnav } from '../../components/nav/LeagueSubnav'
import { TeamBadge, useTeamAccent } from '../../components/ui/TeamBadge'
import { useLeague } from '../../contexts/LeagueContext'
import { usePageState } from '../../lib/pageMemory'
import './coaches.css'

// League > Coaches (2026-12-01). Two things about the people, not the players:
// Coach IQ, how close each side came to the best one its coach could have
// named every round (models/coach_iq.py), and the coaches' achievements,
// backdated over the whole history (models/coach_achievements.py).
// Lucas: "points left on the bench ... backdated ... an overall score that
// adjusts each week" and achievements "need a home to view this as a whole".

interface Swap { in: { id: number; name?: string; score: number }; out: { id: number; name?: string; score: number }; cost: number }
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

function Calls({ calls }: { calls: Swap[] }) {
  if (!calls.length) return <p className="co-none">Nothing better on the list. The best side possible.</p>
  return (
    <ul className="co-calls">
      {calls.map((c, i) => (
        <li key={i}>
          <span className="co-in"><i className="bi bi-arrow-up-circle-fill" />{c.in.name} <b>{n0(c.in.score)}</b></span>
          <span className="co-cost">{n0(c.cost)}</span>
          <span className="co-out"><i className="bi bi-arrow-down-circle-fill" />{c.out.name} <b>{n0(c.out.score)}</b></span>
        </li>
      ))}
    </ul>
  )
}

function IQView({ data, myId }: { data: IQData; myId: number | null }) {
  const accent = useTeamAccent()
  const [open, setOpen] = usePageState<number | null>('coachiq-open', myId)
  const chart = useMemo(() => {
    const rows: Record<string, number | string>[] = []
    const first = data.clubs[0]
    if (!first) return rows
    first.history.forEach((h, i) => {
      const row: Record<string, number | string> = { label: `R${h.round}${data.clubs.some(c => c.history.some(x => x.year !== h.year)) ? ` ${h.year}` : ''}` }
      data.clubs.forEach(c => { if (c.history[i]) row[String(c.team_id)] = c.history[i].iq })
      rows.push(row)
    })
    return rows
  }, [data])
  const mine = data.clubs.find(c => c.team_id === myId)

  return (
    <>
      <section className="co-board">
        {data.clubs.map(c => (
          <button key={c.team_id} type="button" className={`co-row${c.team_id === myId ? ' mine' : ''}${open === c.team_id ? ' open' : ''}`}
            style={{ ['--tc' as string]: accent(c.team_id).rgb } as React.CSSProperties} onClick={() => setOpen(open === c.team_id ? null : c.team_id)}>
            <span className="co-rank">{c.rank}</span>
            <TeamBadge name={c.team_id} size={44} showName={false} />
            <span className="co-name">{c.name}</span>
            <span className="co-iq"><b>{c.iq.toFixed(1)}</b><em className={c.change > 0 ? 'up' : c.change < 0 ? 'down' : ''}>{signed(c.change)}</em></span>
            <span className="co-stat"><b>{c.efficiency.toFixed(1)}%</b><span>Of the best side</span></span>
            <span className="co-stat"><b>{n0(c.left_per_round)}</b><span>Left a round</span></span>
            <span className="co-stat"><b>{c.perfect_rounds}</b><span>Perfect weeks</span></span>
          </button>
        ))}
      </section>

      <section className="co-panel">
        <h3>Coach IQ, round by round</h3>
        <div className="co-chart">
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={chart} margin={{ top: 8, right: 16, left: -10, bottom: 0 }}>
              <CartesianGrid stroke="rgba(255,255,255,.07)" vertical={false} />
              <XAxis dataKey="label" tick={{ fill: '#fff', fontSize: 13 }} interval="preserveStartEnd" />
              <YAxis tick={{ fill: '#fff', fontSize: 13 }} domain={['dataMin - 3', 'dataMax + 3']} tickFormatter={v => Math.round(v).toString()} />
              <ReferenceLine y={data.how.start} stroke="rgba(255,255,255,.35)" strokeDasharray="4 4" />
              <Tooltip contentStyle={{ background: '#101014', border: '1px solid rgba(255,255,255,.15)', borderRadius: 10, color: '#fff', fontSize: 13 }}
                formatter={(v, k) => [Number(v ?? 0).toFixed(1), data.clubs.find(c => String(c.team_id) === String(k))?.name ?? String(k)]} />
              {data.clubs.map(c => (
                <Line key={c.team_id} type="monotone" dataKey={String(c.team_id)} isAnimationActive={false} dot={false}
                  stroke={accent(c.team_id).hex} strokeWidth={c.team_id === myId ? 4 : 2} strokeOpacity={myId && c.team_id !== myId ? .75 : 1} />
              ))}
            </LineChart>
          </ResponsiveContainer>
        </div>
        <div className="co-key">
          {data.clubs.map(c => <span key={c.team_id}><i style={{ background: accent(c.team_id).hex, height: c.team_id === myId ? 6 : 4 }} /><TeamBadge name={c.team_id} size={22} /></span>)}
        </div>
      </section>

      {data.latest && (
        <section className="co-panel">
          <h3>Round {data.latest.round}, {data.latest.year}: the calls that cost</h3>
          <div className="co-latest">
            {data.latest_round.map(r => (
              <article key={r.team_id} className="co-lr">
                <header><TeamBadge name={r.team_id} size={30} /><span className="co-lr-num"><b>{n0(r.left)}</b> left</span></header>
                <p className="co-lr-line">Banked {n0(r.banked)} of a possible {n0(r.best)} ({r.eff.toFixed(1)}%)</p>
                <Calls calls={r.calls} />
              </article>
            ))}
          </div>
        </section>
      )}

      {open != null && (() => {
        const c = data.clubs.find(x => x.team_id === open)
        if (!c) return null
        return (
          <section className="co-panel">
            <h3><TeamBadge name={c.team_id} size={30} /> <span>Costliest rounds</span></h3>
            <div className="co-latest">
              {c.worst_rounds.map(w => (
                <article key={`${w.year}-${w.round}`} className="co-lr">
                  <header><b className="co-lr-r">Round {w.round}, {w.year}</b><span className="co-lr-num"><b>{n0(w.left)}</b> left</span></header>
                  <p className="co-lr-line">Banked {n0(w.banked)} of a possible {n0(w.best)}</p>
                  <Calls calls={w.calls} />
                </article>
              ))}
            </div>
          </section>
        )
      })()}

      <section className="co-panel co-how">
        <h3>How Coach IQ works</h3>
        <p>Every round, the site finds the best 23 your named list could have fielded ({data.how.slots.length} spots: {['DEF', 'MID', 'FWD', 'RUC'].map(p => `${data.how.slots.filter(s => s === p).length} ${p}`).join(', ')} and a flex), using the positions players held that season, and compares it with what you banked, emergencies included.</p>
        <p>A round scores 100 plus {data.how.step} for every 1% you beat the league's average that round (or minus, if you fell short). Your IQ moves {Math.round(data.how.pull * 100)}% of the way to that score each week, so recent rounds count most and one bad week does not sink you. Everyone started on {data.how.start}.</p>
        <p>Opening Round, when most clubs do not play, and the last round of a season with no finals, when sides are loaded for the 7s, are left out.{mine ? ` You have left ${n0(mine.left)} on the bench in ${mine.rounds} counted rounds.` : ''}</p>
      </section>
    </>
  )
}

function Medal({ tier, icon, size = 46, shame = false, locked = false }: { tier: Tier | null; icon: string; size?: number; shame?: boolean; locked?: boolean }) {
  return (
    <span className={`co-medal ${shame ? 'shame' : tier ?? ''}${locked ? ' locked' : ''}`} style={{ width: size, height: size, fontSize: size * .44 }}>
      <i className={`bi ${icon}`} />
    </span>
  )
}

function stepText(c: Cat, v: number) {
  const unit = (x: number) => x.toLocaleString()
  return c.steps.map((s, i) => `${['Bronze', 'Silver', 'Gold'][i]} ${unit(s)}`).join(', ') + (v ? `. Yours: ${unit(v)}` : '')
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

  return (
    <>
      <section className="co-cabinets">
        {data.coaches.map((c, i) => (
          <button key={c.team_id} type="button" className={`co-cab${c.team_id === coach?.team_id ? ' on' : ''}`}
            style={{ ['--tc' as string]: accent(c.team_id).rgb } as React.CSSProperties} onClick={() => setWho(c.team_id)}>
            <span className="co-rank">{i + 1}</span>
            <TeamBadge name={c.team_id} size={40} showName={false} />
            <span className="co-name">{c.name}</span>
            <span className="co-counts">
              {(['gold', 'silver', 'bronze'] as Tier[]).map(t => <span key={t} className={`co-dot ${t}`}><b>{c.counts[t]}</b></span>)}
            </span>
            <span className="co-pts"><b>{c.points}</b><span>Points</span></span>
          </button>
        ))}
      </section>

      {data.recent.length > 0 && (
        <section className="co-panel">
          <h3>Latest earned</h3>
          <ul className="co-recent">
            {data.recent.slice(0, 8).map((r, i) => {
              const cat = data.catalogue.find(c => c.key === r.key)!
              return (
                <li key={i}>
                  <Medal tier={r.tier} icon={cat.icon} size={34} shame={r.shame} />
                  <TeamBadge name={r.team_id} size={24} showName={false} />
                  <span><b>{r.team}: {r.name}</b>{!r.shame && ` (${TIER_WORD[r.tier]})`}<span className="co-recent-t">{r.text}</span></span>
                </li>
              )
            })}
          </ul>
        </section>
      )}

      {coach && (
        <section className="co-panel">
          <h3><TeamBadge name={coach.team_id} size={30} /> <span>Trophy cabinet</span></h3>
          {Object.entries(groups).map(([g, cats]) => (
            <div key={g} className={`co-group${g === 'Shame' ? ' shame' : ''}`}>
              <h4>{g === 'Shame' ? 'Hall of shame (never scores)' : g}</h4>
              <div className="co-tiles">
                {cats.map(c => {
                  const b = mine(c.key)
                  const v = b?.value ?? 0
                  const nx = b?.next
                  const pct = nx ? Math.max(4, Math.min(100, (v / nx.need) * 100)) : 100
                  return (
                    <article key={c.key} className={`co-tile${b?.tier ? ' got' : ''}${c.shame ? ' shame' : ''}`}>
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
                          <div className="co-bar"><i style={{ width: `${pct}%` }} className={nx?.tier ?? 'gold'} /></div>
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
        </section>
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
          <h2>Coaches</h2>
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
