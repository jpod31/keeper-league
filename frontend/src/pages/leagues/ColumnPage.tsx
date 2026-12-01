import { useParams, Link, useNavigate } from 'react-router'
import { useKeptFetch } from '../../hooks/useFetch'
import { Spinner } from '../../components/ui/Spinner'
import { LeagueSubnav } from '../../components/nav/LeagueSubnav'
import { TeamBadge } from '../../components/ui/TeamBadge'
import './column.css'

// League > The Column (2026-12-01): a Monday column on every round, written
// from the round's facts by the site's columnist (models/columnist.py).

interface Item { year: number; round: number; headline: string; standfirst: string }
interface Result { winner: string; loser: string; winner_score: number; loser_score: number; margin: number; draw: boolean }
interface Ladder { pos: number; club: string; wins: number; losses: number; draws: number; points: number; percentage: number; moved: number }
interface Col { year: number; round: number; headline: string; standfirst: string; pull_quote: string; sections: { heading: string; body: string }[]; results: Result[]; ladder: Ladder[]; written: string | null }

const roundName = (r: number) => (r === 0 ? 'Opening Round' : `Round ${r}`)

export function ColumnPage() {
  const { leagueId, year, round } = useParams()
  const navigate = useNavigate()
  const list = useKeptFetch<{ columns: Item[] }>(`/api/leagues/${leagueId}/columns`)
  const items = list.data?.columns ?? []
  const cur = year && round ? { year: Number(year), round: Number(round) } : items[0] ? { year: items[0].year, round: items[0].round } : null
  const col = useKeptFetch<Col>(cur ? `/api/leagues/${leagueId}/columns/${cur.year}/${cur.round}` : null)
  const idx = cur ? items.findIndex(i => i.year === cur.year && i.round === cur.round) : -1
  const older = idx >= 0 ? items[idx + 1] : undefined
  const newer = idx > 0 ? items[idx - 1] : undefined
  const go = (i?: Item) => i && navigate(`/leagues/${leagueId}/column/${i.year}/${i.round}`)

  return (
    <div className="kx-page cl">
      <div className="d-none d-lg-block"><LeagueSubnav active="column" leagueId={leagueId!} /></div>
      <div className="page-breadcrumb d-none d-lg-block"><Link to={`/leagues/${leagueId}`}>League</Link> / The Column</div>
      {list.loading && !list.data ? <Spinner /> : items.length === 0 ? (
        <p className="cl-none">No columns yet. One is written after every round once the season starts.</p>
      ) : (
        <div className="cl-grid">
          <article className="cl-article">
            {!col.data ? <Spinner /> : (
              <>
                <div className="cl-kicker">The Column, {roundName(col.data.round)}, {col.data.year}</div>
                <h1>{col.data.headline}</h1>
                <p className="cl-stand">{col.data.standfirst}</p>
                {col.data.sections.map((s, i) => (
                  <section key={i}>
                    <h2>{s.heading}</h2>
                    {s.body.split(/\n+/).map((para, j) => <p key={j}>{para}</p>)}
                    {i === 1 && col.data!.pull_quote && <blockquote className="cl-pull">{col.data!.pull_quote}</blockquote>}
                  </section>
                ))}
                <nav className="cl-nav">
                  <button type="button" className="kx-btn" disabled={!older} onClick={() => go(older)}><i className="bi bi-arrow-left" /> {older ? roundName(older.round) : 'Older'}</button>
                  <button type="button" className="kx-btn" disabled={!newer} onClick={() => go(newer)}>{newer ? roundName(newer.round) : 'Newer'} <i className="bi bi-arrow-right" /></button>
                </nav>
              </>
            )}
          </article>
          <aside className="cl-side">
            {col.data && col.data.results.length > 0 && (
              <section className="cl-box">
                <h3>Results</h3>
                {col.data.results.map((r, i) => (
                  <div key={i} className="cl-res">
                    <span className="cl-team win"><TeamBadge name={r.winner} size={24} /><b>{r.winner_score}</b></span>
                    <span className="cl-team"><TeamBadge name={r.loser} size={24} /><b>{r.loser_score}</b></span>
                    <span className="cl-margin">{r.draw ? 'Draw' : `By ${r.margin}`}</span>
                  </div>
                ))}
              </section>
            )}
            {col.data && col.data.ladder.length > 0 && (
              <section className="cl-box">
                <h3>Ladder after {roundName(col.data.round).toLowerCase()}</h3>
                <table className="cl-ladder">
                  <tbody>
                    {col.data.ladder.map(l => (
                      <tr key={l.club}>
                        <td className="n">{l.pos}</td>
                        <td><TeamBadge name={l.club} size={22} /></td>
                        <td className="n">{l.wins}-{l.losses}{l.draws ? `-${l.draws}` : ''}</td>
                        <td className="n">{l.percentage}%</td>
                        <td className={`n mv ${l.moved > 0 ? 'up' : l.moved < 0 ? 'down' : ''}`}>{l.moved > 0 ? <><i className="bi bi-caret-up-fill" />{l.moved}</> : l.moved < 0 ? <><i className="bi bi-caret-down-fill" />{-l.moved}</> : ''}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </section>
            )}
            <section className="cl-box">
              <h3>Every column</h3>
              <ul className="cl-list">
                {items.map(i => (
                  <li key={`${i.year}-${i.round}`} className={cur && i.year === cur.year && i.round === cur.round ? 'on' : ''}>
                    <Link to={`/leagues/${leagueId}/column/${i.year}/${i.round}`}><span>{roundName(i.round)}, {i.year}</span><b>{i.headline}</b></Link>
                  </li>
                ))}
              </ul>
            </section>
          </aside>
        </div>
      )}
    </div>
  )
}
