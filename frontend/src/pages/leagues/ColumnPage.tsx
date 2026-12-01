import { useParams, Link, useNavigate } from 'react-router'
import { AnimatePresence, motion } from 'framer-motion'
import { useKeptFetch } from '../../hooks/useFetch'
import { Spinner } from '../../components/ui/Spinner'
import { LeagueSubnav } from '../../components/nav/LeagueSubnav'
import { TeamBadge, useTeamCard, useTeamAccent } from '../../components/ui/TeamBadge'
import { TeamCrest } from '../../components/draft/TeamCrest'
import './column.css'

// League > The Column (2026-12-01): a Monday column on every round, written
// from the round's facts by the site's columnist (models/columnist.py).
// The masthead wears the colour and crest of the round's top-scoring club;
// changing round turns the page.

interface Item { year: number; round: number; headline: string; standfirst: string }
interface Result { winner: string; loser: string; winner_score: number; loser_score: number; margin: number; draw: boolean }
interface Ladder { pos: number; club: string; wins: number; losses: number; draws: number; points: number; percentage: number; moved: number }
interface Col {
  year: number; round: number; headline: string; standfirst: string; pull_quote: string; sections: { heading: string; body: string }[]
  results: Result[]; ladder: Ladder[]; written: string | null; top_club: string | null; top_score: number | null
  top_players: { player: string; club: string; score: number }[]
}

const roundName = (r: number) => (r === 0 ? 'Opening Round' : `Round ${r}`)

export function ColumnPage() {
  const { leagueId, year, round } = useParams()
  const navigate = useNavigate()
  const card = useTeamCard()
  const accent = useTeamAccent()
  const list = useKeptFetch<{ columns: Item[] }>(`/api/leagues/${leagueId}/columns`)
  const items = list.data?.columns ?? []
  const cur = year && round ? { year: Number(year), round: Number(round) } : items[0] ? { year: items[0].year, round: items[0].round } : null
  const col = useKeptFetch<Col>(cur ? `/api/leagues/${leagueId}/columns/${cur.year}/${cur.round}` : null)
  const idx = cur ? items.findIndex(i => i.year === cur.year && i.round === cur.round) : -1
  const older = idx >= 0 ? items[idx + 1] : undefined
  const newer = idx > 0 ? items[idx - 1] : undefined
  const go = (i?: Item) => i && navigate(`/leagues/${leagueId}/column/${i.year}/${i.round}`)
  const c = col.data
  const top = c?.top_club ? card(c.top_club) : undefined
  const tc = top ? accent(top.id).rgb : '255,255,255'
  const maxMargin = Math.max(1, ...(c?.results ?? []).map(r => r.margin))

  return (
    <div className="kx-page cl" style={{ ['--tc' as string]: tc } as React.CSSProperties}>
      <div className="d-none d-lg-block"><LeagueSubnav active="column" leagueId={leagueId!} /></div>
      <div className="page-breadcrumb d-none d-lg-block"><Link to={`/leagues/${leagueId}`}>League</Link> / The Column</div>
      {list.loading && !list.data ? <Spinner /> : items.length === 0 ? (
        <p className="cl-none">No columns yet. One is written after every round once the season starts.</p>
      ) : !c ? <Spinner /> : (
        <AnimatePresence mode="wait">
          <motion.div key={`${c.year}-${c.round}`} initial={{ opacity: 0, x: 24 }} animate={{ opacity: 1, x: 0 }} exit={{ opacity: 0, x: -24 }} transition={{ duration: 0.28, ease: [0.16, 1, 0.3, 1] }}>
            <header className="cl-mast">
              {top && <span className="cl-crest" aria-hidden="true"><TeamCrest team={top} size={260} /></span>}
              <div className="cl-mast-top">
                <span className="cl-word">The Column</span>
                <span className="cl-when">{roundName(c.round)}, {c.year}</span>
              </div>
              <motion.h1 initial={{ opacity: 0, y: 18 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: 0.12, duration: 0.5, ease: [0.16, 1, 0.3, 1] }}>{c.headline}</motion.h1>
              <motion.p className="cl-stand" initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: 0.3, duration: 0.5 }}>{c.standfirst}</motion.p>
              {top && c.top_score != null && (
                <div className="cl-top"><TeamBadge name={c.top_club} size={26} /><span>topped the round with <b>{c.top_score.toLocaleString()}</b></span></div>
              )}
            </header>
            <div className="cl-grid">
              <article className="cl-article">
                {c.sections.map((s, i) => (
                  <section key={i} className={i === 0 ? 'cl-first' : undefined}>
                    <h2>{s.heading}</h2>
                    {s.body.split(/\n+/).map((para, j) => <p key={j}>{para}</p>)}
                    {i === 1 && c.pull_quote && <blockquote className="cl-pull"><span>{c.pull_quote}</span></blockquote>}
                  </section>
                ))}
                <nav className="cl-nav">
                  <button type="button" className="cl-turn" disabled={!older} onClick={() => go(older)}>
                    <i className="bi bi-arrow-left" /><span><b>{older ? roundName(older.round) : 'No earlier column'}</b>{older && <span>{older.headline}</span>}</span>
                  </button>
                  <button type="button" className="cl-turn next" disabled={!newer} onClick={() => go(newer)}>
                    <span><b>{newer ? roundName(newer.round) : 'This is the latest'}</b>{newer && <span>{newer.headline}</span>}</span><i className="bi bi-arrow-right" />
                  </button>
                </nav>
              </article>
              <aside className="cl-side">
                {c.results.length > 0 && (
                  <section className="cl-box">
                    <h3>Results</h3>
                    {c.results.map((r, i) => (
                      <div key={i} className="cl-res">
                        <span className="cl-team win"><TeamBadge name={r.winner} size={26} /><b>{r.winner_score.toLocaleString()}</b></span>
                        <span className="cl-team"><TeamBadge name={r.loser} size={26} /><b>{r.loser_score.toLocaleString()}</b></span>
                        <span className="cl-margin"><span className="cl-mbar"><i style={{ width: `${(r.margin / maxMargin) * 100}%`, background: `rgb(${accent(card(r.winner)?.id).rgb})` }} /></span>{r.draw ? 'Draw' : `By ${r.margin}`}</span>
                      </div>
                    ))}
                  </section>
                )}
                {c.top_players?.length > 0 && (
                  <section className="cl-box">
                    <h3>Best on ground</h3>
                    <ol className="cl-best">
                      {c.top_players.map((p, i) => <li key={i}><b>{p.score}</b><span>{p.player.replace(/ \(.+\)$/, '')}</span><TeamBadge name={p.club} size={20} showName={false} /></li>)}
                    </ol>
                  </section>
                )}
                {c.ladder.length > 0 && (
                  <section className="cl-box">
                    <h3>Ladder after {roundName(c.round).toLowerCase()}</h3>
                    <table className="cl-ladder">
                      <tbody>
                        {c.ladder.map(l => (
                          <tr key={l.club}>
                            <td className="n">{l.pos}</td>
                            <td><TeamBadge name={l.club} size={22} /></td>
                            <td className="n">{l.wins}-{l.losses}{l.draws ? `-${l.draws}` : ''}</td>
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
          </motion.div>
        </AnimatePresence>
      )}
    </div>
  )
}
