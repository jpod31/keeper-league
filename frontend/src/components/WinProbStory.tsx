import { ResponsiveContainer, AreaChart, Area, XAxis, YAxis, Tooltip, ReferenceLine } from 'recharts'
import { useFetch } from '../hooks/useFetch'
import { TeamBadge, useTeamAccent } from './ui/TeamBadge'

// The story of a matchup: the home side's chance of winning, step by step
// through the round, and the games that swung it (models/win_prob.py).
// Completed rounds before live snapshots existed are replayed game by game
// from final scores; live rounds use the snapshots the score poll stores.

interface Pt { label: string; p: number; home: number; away: number; q?: number }
interface Swing { label: string; game: string | null; from: number; to: number; change: number; player: string | null; player_score: number | null; player_expected: number | null }
interface Data { mode: 'replay' | 'live'; home_id: number; away_id: number; points: Pt[]; swings: Swing[] }

export function WinProbStory({ leagueId, fixtureId, homeName, awayName }: { leagueId: string; fixtureId: number; homeName: string; awayName: string }) {
  const { data } = useFetch<Data>(`/api/leagues/${leagueId}/matchup/${fixtureId}/win-prob`)
  const accent = useTeamAccent()
  if (!data || !data.points || data.points.length < 2) return null
  const h = accent(data.home_id), a = accent(data.away_id)
  const start = data.points[0].p
  const chart = data.points.map((p, i) => ({ i, p: p.p, up: Math.max(p.p, 50), down: Math.min(p.p, 50), label: p.label, home: p.home, away: p.away }))

  return (
    <section className="wps">
      <header className="wps-h">
        <h3>How the match swung</h3>
        <span className="wps-mode">{data.mode === 'replay' ? 'Replayed game by game from final scores' : 'Moves every time the scores update'}</span>
      </header>
      <div className="wps-legend">
        <span><TeamBadge name={data.home_id} size={24} /> above the line</span>
        <span><TeamBadge name={data.away_id} size={24} /> below</span>
        <span>{homeName} started at {Math.round(start)}%</span>
      </div>
      <div className="wps-chart">
        <ResponsiveContainer width="100%" height="100%">
          <AreaChart data={chart} margin={{ top: 8, right: 8, left: -18, bottom: 0 }}>
            <XAxis dataKey="i" tick={false} axisLine={{ stroke: 'rgba(255,255,255,.2)' }} />
            <YAxis domain={[0, 100]} ticks={[0, 50, 100]} tick={{ fill: '#fff', fontSize: 13 }} tickFormatter={v => `${v}%`} />
            <ReferenceLine y={50} stroke="rgba(255,255,255,.45)" strokeDasharray="4 4" />
            <Tooltip contentStyle={{ background: '#101014', border: '1px solid rgba(255,255,255,.15)', borderRadius: 10, color: '#fff', fontSize: 13 }}
              labelFormatter={(_, pl) => (pl && pl[0] ? String((pl[0].payload as { label: string }).label) : '')}
              formatter={(v, _k, item) => {
                const d = item.payload as { home: number; away: number }
                return [`${homeName} ${Number(v).toFixed(0)}% (heading for ${d.home} to ${d.away})`, '']
              }} />
            <Area type="stepAfter" dataKey="up" tooltipType="none" baseValue={50} stroke="none" fill={h.hex} fillOpacity={0.45} isAnimationActive={false} />
            <Area type="stepAfter" dataKey="down" tooltipType="none" baseValue={50} stroke="none" fill={a.hex} fillOpacity={0.45} isAnimationActive={false} />
            <Area type="stepAfter" dataKey="p" baseValue={50} stroke="#ffffff" strokeWidth={2} fill="none" isAnimationActive={false} />
          </AreaChart>
        </ResponsiveContainer>
      </div>
      {data.swings.length > 0 && (
        <ul className="wps-swings">
          {data.swings.map((s, i) => {
            const forHome = s.change > 0
            return (
              <li key={i} style={{ ['--tc' as string]: (forHome ? h : a).rgb } as React.CSSProperties}>
                <b>{s.label}</b>
                <span>{forHome ? homeName : awayName} from {Math.round(forHome ? s.from : 100 - s.from)}% to {Math.round(forHome ? s.to : 100 - s.to)}%</span>
                {s.player && <span>{s.player} scored {s.player_score}, {s.player_score! - s.player_expected!} more than expected</span>}
              </li>
            )
          })}
        </ul>
      )}
    </section>
  )
}
