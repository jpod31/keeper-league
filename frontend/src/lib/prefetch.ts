import { api } from './api'

// Start a page's requests before its code has loaded (2026-11-30: My Team
// waited for sign-in, then the league, then its own code, then its data,
// then the club logos, one after another). A request started here is handed
// to the first useFetch for the same URL within a few seconds.

const started = new Map<string, { at: number; p: Promise<unknown> }>()
const FRESH_MS = 8000

export function prefetch(url: string) {
  if (started.has(url)) return
  const p = api(url)
  p.catch(() => { /* useFetch asks again and reports the error */ })
  started.set(url, { at: Date.now(), p })
}

/** The request already in flight for this URL, once. */
export function takePrefetched<T>(url: string): Promise<T> | null {
  const s = started.get(url)
  if (!s) return null
  started.delete(url)
  return Date.now() - s.at < FRESH_MS ? (s.p as Promise<T>) : null
}

/** Club logos into the browser cache as soon as the league says what they are. */
export function warmImages(urls: string[]) {
  for (const u of urls) {
    if (!u) continue
    const img = new Image()
    img.decoding = 'async'
    img.src = u
  }
}

/**
 * On the first load of a page, start what it needs straight away. My Team
 * (field view) is the one that showed the wait; its code is fetched here too.
 */
export function prefetchForPath(path: string, search: string) {
  const m = path.match(/^\/leagues\/(\d+)\/team\/(\d+)\/?$/)
  if (!m) return
  const view = new URLSearchParams(search).get('view') || 'field'
  const [, lg, team] = m
  prefetch(`/leagues/${lg}/team/${team}?format=json&view=${view}`)
  prefetch(`/leagues/${lg}/standings?format=json`)
  prefetch(`/leagues/${lg}/squad-health?format=json`)
  void import('../pages/team/SquadPage')
}
