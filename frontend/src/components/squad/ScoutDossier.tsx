import { useState } from 'react'
import { useFetch } from '../../hooks/useFetch'

// The scout's dossier on a young player's card (2026-12-01): his path to
// games at his club (models/scout_dossier.py) and the latest news, with the
// quotes and the pages they came from (models/scout_news.py). Loads on its
// own; if it fails the card simply goes without it.

interface Row { id: number; name: string; age: number | null; games: number; career: number; rating: number | null; potential: number | null; cba: number | null; role: string | null; me: boolean }
interface Path {
  group: string; group_word: string; label: 'Clear' | 'Medium' | 'Hard'; score: number; reasons: string[]
  side_age: number | null; season: number; depth: { side: Row[]; waiting: Row[] }
}
interface News { summary: string; role: string; injury: string | null; quotes: { text: string; who: string; url: string; date: string | null }[]; sources: { title: string; url: string }[]; as_of: string | null }
interface Data { path: Path; news: News | null }

const host = (u: string) => { try { return new URL(u).hostname.replace(/^www\./, '') } catch { return u } }
const day = (iso: string | null) => iso ? new Date(iso).toLocaleDateString('en-AU', { day: 'numeric', month: 'short', year: 'numeric' }) : ''

export function ScoutDossier({ leagueId, playerId, team }: { leagueId: string; playerId: number; team: string }) {
  const { data } = useFetch<Data>(`/api/leagues/${leagueId}/players/${playerId}/scout`)
  const [open, setOpen] = useState(false)
  if (!data?.path) return null
  const p = data.path
  const n = data.news
  return (
    <section className="pmod-sec sd">
      <header className="pmod-sec-h"><h3>Path to games</h3></header>
      <div className={`sd-path sd-${p.label.toLowerCase()}`}>
        <span className="sd-label">{p.label}</span>
        <span className="sd-bar"><i style={{ width: `${p.score}%` }} /></span>
        <b className="sd-score">{p.score}</b>
      </div>
      <ul className="sd-reasons">{p.reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>
      <button type="button" className="sd-more" onClick={() => setOpen(o => !o)} aria-expanded={open}>
        {open ? 'Hide' : 'Show'} {team}'s {p.group_word}<i className={`bi bi-chevron-${open ? 'up' : 'down'}`} />
      </button>
      {open && (
        <table className="sd-depth">
          <thead><tr><th>{p.season} regulars{p.side_age ? `, average age ${p.side_age}` : ''}</th><th className="n">Age</th><th className="n">Games</th>{p.depth.side.some(r => r.cba != null) && <th className="n">CBA</th>}<th className="n">Pot</th></tr></thead>
          <tbody>
            {p.depth.side.map(r => <tr key={r.id}><td>{r.name}</td><td className="n">{r.age ?? '-'}</td><td className="n">{r.games}</td>{p.depth.side.some(x => x.cba != null) && <td className="n">{r.cba ? `${r.cba}%` : '-'}</td>}<td className="n">{r.potential ?? '-'}</td></tr>)}
            <tr className="sd-split"><td colSpan={5}>Waiting for a spot</td></tr>
            {p.depth.waiting.map(r => <tr key={r.id} className={r.me ? 'sd-me' : undefined}><td>{r.name}</td><td className="n">{r.age ?? '-'}</td><td className="n">{r.games}</td>{p.depth.side.some(x => x.cba != null) && <td className="n">{r.cba ? `${r.cba}%` : '-'}</td>}<td className="n">{r.potential ?? '-'}</td></tr>)}
          </tbody>
        </table>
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
