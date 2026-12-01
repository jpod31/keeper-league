import { useState } from 'react'
import { useFetch } from '../../hooks/useFetch'
import { PlayerFace } from '../ui/PlayerFace'
import { useInView } from '../fx/useInView'

// The scout's dossier on a young player's card (2026-12-01): his path to
// games at his club (models/scout_dossier.py) and the latest news, with the
// quotes and the pages they came from (models/scout_news.py). Loads on its
// own; if it fails the card simply goes without it. The gauge's needle
// swings to his score once it is on screen.

interface Row { id: number; name: string; age: number | null; games: number; career: number; rating: number | null; potential: number | null; cba: number | null; role: string | null; me: boolean; afl_team?: string; photo_url?: string | null }
interface Path {
  group: string; group_word: string; label: 'Clear' | 'Medium' | 'Hard'; score: number; reasons: string[]
  side_age: number | null; season: number; depth: { side: Row[]; waiting: Row[] }
}
interface News { summary: string; role: string; injury: string | null; quotes: { text: string; who: string; url: string; date: string | null }[]; sources: { title: string; url: string }[]; as_of: string | null }
interface Data { path: Path; news: News | null }

const host = (u: string) => { try { return new URL(u).hostname.replace(/^www\./, '') } catch { return u } }
const day = (iso: string | null) => iso ? new Date(iso).toLocaleDateString('en-AU', { day: 'numeric', month: 'short', year: 'numeric' }) : ''
const surname = (n: string) => n.split(' ').slice(1).join(' ') || n

/** A half-dial: red, amber, green bands; the needle swings to the score. */
function Gauge({ score, label }: { score: number; label: string }) {
  const [ref, seen] = useInView<HTMLDivElement>()
  const angle = -90 + (Math.max(0, Math.min(100, score)) / 100) * 180
  const arc = (a0: number, a1: number) => {
    const p = (a: number) => [60 + 48 * Math.cos((a - 180) * Math.PI / 180), 60 + 48 * Math.sin((a - 180) * Math.PI / 180)]
    const [x0, y0] = p(a0), [x1, y1] = p(a1)
    return `M${x0},${y0} A48,48 0 0 1 ${x1},${y1}`
  }
  return (
    <div ref={ref} className={`sd-gauge${seen ? ' on' : ''}`}>
      <svg viewBox="0 0 120 70" aria-label={`Path to games ${label}, ${score} of 100`}>
        <path d={arc(0, 72)} className="sd-band hard" />
        <path d={arc(72, 117)} className="sd-band medium" />
        <path d={arc(117, 180)} className="sd-band clear" />
        <g className="sd-needle" style={{ transform: `rotate(${seen ? angle : -90}deg)` }}>
          <line x1="60" y1="60" x2="60" y2="18" />
          <circle cx="60" cy="60" r="5" />
        </g>
      </svg>
      <div className="sd-g-t"><b>{label}</b><span>{score} of 100</span></div>
    </div>
  )
}

function Strip({ rows, title }: { rows: Row[]; title: string }) {
  if (!rows.length) return null
  return (
    <div className="sd-strip">
      <span className="sd-strip-h">{title}</span>
      <div className="sd-faces">
        {rows.map(r => (
          <span key={r.id} className={`sd-p${r.me ? ' me' : ''}${(r.age ?? 0) >= 30 ? ' old' : ''}`} title={`${r.name}, ${r.age}, ${r.games} games last season`}>
            <PlayerFace name={r.name} afl_team={r.afl_team} photo_url={r.photo_url} size={40} />
            <b>{surname(r.name)}</b>
            <span>{r.age ?? '?'}, {r.games}g</span>
          </span>
        ))}
      </div>
    </div>
  )
}

export function ScoutDossier({ leagueId, playerId, team }: { leagueId: string; playerId: number; team: string }) {
  const { data } = useFetch<Data>(`/api/leagues/${leagueId}/players/${playerId}/scout`)
  const [open, setOpen] = useState(false)
  if (!data?.path) return null
  const p = data.path
  const n = data.news
  return (
    <section className="pmod-sec sd">
      <header className="pmod-sec-h"><h3>Path to games</h3></header>
      <div className={`sd-top sd-${p.label.toLowerCase()}`}>
        <Gauge score={p.score} label={p.label} />
        <ul className="sd-reasons">{p.reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>
      </div>
      <button type="button" className="sd-more" onClick={() => setOpen(o => !o)} aria-expanded={open}>
        {open ? 'Hide' : 'Show'} {team}'s {p.group_word}<i className={`bi bi-chevron-${open ? 'up' : 'down'}`} />
      </button>
      {open && (
        <div className="sd-depth">
          <Strip rows={p.depth.side} title={`${p.season} regulars${p.side_age ? `, average age ${p.side_age}` : ''}`} />
          <Strip rows={p.depth.waiting} title="Waiting for a spot" />
        </div>
      )}
      {n && (
        <div className="sd-news">
          <header className="pmod-sec-h"><h3>Latest news</h3>{n.as_of && <span className="pmod-sub">Checked {day(n.as_of)}</span>}</header>
          {n.role && <p className="sd-role"><b>Expected role:</b> {n.role}</p>}
          <p className="sd-sum">{n.summary}</p>
          {n.injury && <p className="sd-inj"><i className="bi bi-bandaid" /> {n.injury}</p>}
          {n.quotes.length > 0 && (
            <ul className="sd-quotes">
              {n.quotes.map((q, i) => (
                <li key={i}><blockquote>"{q.text}"</blockquote><span>{q.who}{q.date ? `, ${day(q.date)}` : ''}, <a href={q.url} target="_blank" rel="noreferrer">{host(q.url)}</a></span></li>
              ))}
            </ul>
          )}
          {n.sources.length > 0 && (
            <p className="sd-src">Sources: {n.sources.map((s, i) => <span key={i}>{i > 0 && ', '}<a href={s.url} target="_blank" rel="noreferrer" title={s.title}>{host(s.url)}</a></span>)}</p>
          )}
        </div>
      )}
    </section>
  )
}
