import { ResponsiveContainer, ComposedChart, Area, Line, XAxis, YAxis, Tooltip, ReferenceLine, ReferenceDot } from 'recharts'
import { useFetch } from '../hooks/useFetch'
import { TeamBadge, useTeamAccent } from './ui/TeamBadge'
import { PlayerFace } from './ui/PlayerFace'
import { useInView } from './fx/useInView'

// The story of a matchup: the home side's chance of winning, step by step
// through the round, and the games that swung it (models/win_prob.py).
// Completed rounds before live snapshots existed are replayed game by game
// from final scores; live rounds use the snapshots the score poll stores.
// The moment: the line draws itself across the round once it is on screen;
// each swing is marked on it and numbered in the order it happened.

interface Pt { label: string; p: number; home: number; away: number; q?: number }
interface Swing {
  label: string; game: string | null; from: number; to: number; change: number; i?: number
  player: string | null; player_team?: string | null; photo_url?: string | null; player_score: number | null; player_expected: number | null
}
interface Data { mode: 'replay' | 'live'; home_id: number; away_id: number; points: Pt[]; swings: Swing[] }

export function WinProbStory({ leagueId, fixtureId, homeName, awayName }: { leagueId: string; fixtureId: number; homeName: string; awayName: string }) {
  const { data } = useFetch<Data>(`/api/leagues/${leagueId}/matchup/${fixtureId}/win-prob`)
  const accent = useTeamAccent()
  const [ref, seen] = useInView<HTMLDivElement>()
  if (!data || !data.points || data.points.length < 2) return null
  const h = accent(data.home_id), a = accent(data.away_id)
  const start = data.points[0].p
  const end = data.points[data.points.length - 1].p
  const chart = data.points.map((p, i) => ({ i, p: p.p, up: Math.max(p.p, 50), down: Math.min(p.p, 50), label: p.label, home: p.home, away: p.away }))
  const swings = [...data.swings].sort((x, y) => (x.i ?? 0) - (y.i ?? 0))
  const lowest = Math.min(...data.points.map(p => p.p)), highest = Math.max(...data.points.map(p => p.p))
  const homeWon = end > 50

  return (
    <section className="wps" ref={ref}>
      <header className="wps-h">
        <h3>How the match swung</h3>
        <span className="wps-mode">{data.mode === 'replay' ? 'Replayed game by game from final scores' : 'Moves every time the scores update'}</span>
      </header>
      <div className="wps-legend">
        <span className="wps-side" style={{ ['--tc' as string]: h.rgb } as React.CSSProperties}><TeamBadge name={data.home_id} size={26} /><b>{Math.round(start)}%</b><span>at the start</span></span>
        <span className="wps-side" style={{ ['--tc' as string]: a.rgb } as React.CSSProperties}><TeamBadge name={data.away_id} size={26} /><b>{Math.round(100 - start)}%</b><span>at the start</span></span>
        <span className="wps-range">{homeWon ? homeName : awayName} won after being as low as {Math.round(homeWon ? lowest : 100 - highest)}%</span>
      </div>
      <div className="wps-chart">
        {seen && (
          <ResponsiveContainer width="100%" height="100%">
            <ComposedChart data={chart} margin={{ top: 14, right: 14, left: -18, bottom: 0 }}>
              <defs>
                <linearGradient id={`wpu-${fixtureId}`} x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stopColor={h.hex} stopOpacity={0.7} /><stop offset="100%" stopColor={h.hex} stopOpacity={0.15} /></linearGradient>
                <linearGradient id={`wpd-${fixtureId}`} x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stopColor={a.hex} stopOpacity={0.15} /><stop offset="100%" stopColor={a.hex} stopOpacity={0.7} /></linearGradient>
              </defs>
              <XAxis dataKey="i" tick={false} axisLine={{ stroke: 'rgba(255,255,255,.2)' }} />
              <YAxis domain={[0, 100]} ticks={[0, 50, 100]} tick={{ fill: '#fff', fontSize: 13 }} tickFormatter={v => `${v}%`} />
              <ReferenceLine y={50} stroke="rgba(255,255,255,.45)" strokeDasharray="4 4" />
              <Tooltip cursor={{ stroke: 'rgba(255,255,255,.35)' }} contentStyle={{ background: '#101014', border: '1px solid rgba(255,255,255,.15)', borderRadius: 10, color: '#fff', fontSize: 13 }}
                labelFormatter={(_, pl) => (pl && pl[0] ? String((pl[0].payload as { label: string }).label) : '')}
                formatter={(v, _k, item) => {
                  const d = item.payload as { home: number; away: number }
                  return [`${homeName} ${Number(v).toFixed(0)}%, heading for ${d.home} to ${d.away}`, '']
                }} />
              <Area type="stepAfter" dataKey="up" tooltipType="none" baseValue={50} stroke="none" fill={`url(#wpu-${fixtureId})`} animationDuration={1500} animationEasing="ease-out" />
              <Area type="stepAfter" dataKey="down" tooltipType="none" baseValue={50} stroke="none" fill={`url(#wpd-${fixtureId})`} animationDuration={1500} animationEasing="ease-out" />
              <Line type="stepAfter" dataKey="p" stroke="#ffffff" strokeWidth={2.5} dot={false} activeDot={{ r: 5, fill: '#fff' }} animationDuration={1800} animationEasing="ease-in-out" />
              {swings.map((s, n) => s.i != null && (
                <ReferenceDot key={n} x={s.i} y={data.points[s.i]?.p ?? s.to} r={11} fill="#ffffff" stroke={s.change > 0 ? h.hex : a.hex} strokeWidth={3}
                  label={{ value: String(n + 1), fill: '#050506', fontSize: 13, fontWeight: 900 }} className="wps-dot" />
              ))}
            </ComposedChart>
          </ResponsiveContainer>
        )}
      </div>
      {swings.length > 0 && (
        <ol className="wps-swings">
          {swings.map((s, n) => {
            const forHome = s.change > 0
            return (
              <li key={n} style={{ ['--tc' as string]: (forHome ? h : a).rgb, animationDelay: `${1.8 + n * 0.12}s` } as React.CSSProperties}>
                <span className="wps-n">{n + 1}</span>
                <div className="wps-body">
                  <b>{s.label}</b>
                  <span className="wps-move">{forHome ? homeName : awayName} <em>{Math.round(forHome ? s.from : 100 - s.from)}%</em><i className="bi bi-arrow-right" /><em>{Math.round(forHome ? s.to : 100 - s.to)}%</em></span>
                  {s.player && (
                    <span className="wps-who">
                      <PlayerFace name={s.player} afl_team={s.player_team ?? undefined} photo_url={s.photo_url} size={30} />
                      <span>{s.player} scored <b>{s.player_score}</b>, {s.player_score! - s.player_expected!} more than expected</span>
                    </span>
                  )}
                </div>
              </li>
            )
          })}
        </ol>
      )}
    </section>
  )
}
