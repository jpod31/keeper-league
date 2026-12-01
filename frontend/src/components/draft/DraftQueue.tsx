import { useRef, useState, type PointerEvent as RPointerEvent, type KeyboardEvent as RKeyboardEvent } from 'react'
import { ratingTier as rtBand } from '../../lib/clubs'

export interface QueueEntry {
  player_id: number
  player_name: string | null
  priority: number
  position?: string | null
  position_expected?: boolean
  afl_team?: string | null
  age?: number | null
  rating?: number | null
  potential?: number | null
}

interface Props {
  queue: QueueEntry[]
  clubLogos: Record<string, string>
  canPick: boolean
  onReorder: (ids: number[]) => void
  onRemove: (id: number) => void
  onPick: (id: number) => void
  onOpen: (id: number) => void
}

interface Drag { from: number; over: number; startY: number; startScroll: number; dy: number; tops: number[]; heights: number[] }

/** The coach's queue, best first. The grip (three bars) on each row drags it
 *  above or below the others; arrow keys on the grip move it one place. The
 *  order is what auto-pick drafts from if the timer runs out. */
export function DraftQueue({ queue, clubLogos, canPick, onReorder, onRemove, onPick, onOpen }: Props) {
  const listRef = useRef<HTMLOListElement>(null)
  const [drag, setDrag] = useState<Drag | null>(null)
  const dragRef = useRef<Drag | null>(null)
  const scrollTimer = useRef<number | null>(null)
  const lastY = useRef(0)

  const commit = (from: number, to: number) => {
    if (from === to || to < 0 || to >= queue.length) return
    const ids = queue.map(q => q.player_id)
    const [moved] = ids.splice(from, 1)
    ids.splice(to, 0, moved)
    onReorder(ids)
  }

  const overFor = (d: Drag, clientY: number) => {
    const scroller = listRef.current?.parentElement
    const scrollDelta = (scroller?.scrollTop ?? 0) - d.startScroll
    const dy = clientY - d.startY + scrollDelta
    const centre = d.tops[d.from] + d.heights[d.from] / 2 + dy
    // The dragged row takes the place of every row whose middle it has passed.
    let over = d.from
    if (dy < 0) {
      for (let i = d.from - 1; i >= 0; i--) if (centre < d.tops[i] + d.heights[i] / 2) over = i
    } else {
      for (let i = d.from + 1; i < d.tops.length; i++) if (centre > d.tops[i] + d.heights[i] / 2) over = i
    }
    return { dy, over }
  }

  const stopScroll = () => { if (scrollTimer.current) { window.clearInterval(scrollTimer.current); scrollTimer.current = null } }

  const onDown = (e: RPointerEvent<HTMLButtonElement>, index: number) => {
    if (e.button !== 0 && e.pointerType === 'mouse') return
    const list = listRef.current
    if (!list) return
    e.preventDefault()
    e.currentTarget.setPointerCapture(e.pointerId)
    const rows = [...list.children] as HTMLElement[]
    const d: Drag = {
      from: index, over: index, startY: e.clientY, dy: 0,
      startScroll: list.parentElement?.scrollTop ?? 0,
      tops: rows.map(r => r.offsetTop), heights: rows.map(r => r.offsetHeight),
    }
    dragRef.current = d; lastY.current = e.clientY
    setDrag(d)
    // Near the top or bottom edge of the box, keep scrolling while held.
    stopScroll()
    scrollTimer.current = window.setInterval(() => {
      const cur = dragRef.current; const sc = list.parentElement
      if (!cur || !sc) return
      const box = sc.getBoundingClientRect()
      const edge = 36
      let step = 0
      if (lastY.current < box.top + edge) step = -8
      else if (lastY.current > box.bottom - edge) step = 8
      if (!step) return
      sc.scrollTop += step
      const next = { ...cur, ...overFor(cur, lastY.current) }
      dragRef.current = next; setDrag(next)
    }, 30)
  }

  const onMove = (e: RPointerEvent<HTMLButtonElement>) => {
    const cur = dragRef.current
    if (!cur) return
    lastY.current = e.clientY
    const next = { ...cur, ...overFor(cur, e.clientY) }
    dragRef.current = next
    setDrag(next)
  }

  const onUp = () => {
    const cur = dragRef.current
    stopScroll()
    dragRef.current = null
    setDrag(null)
    if (cur) commit(cur.from, cur.over)
  }

  const onKey = (e: RKeyboardEvent<HTMLButtonElement>, index: number) => {
    let to = index
    if (e.key === 'ArrowUp') to = index - 1
    else if (e.key === 'ArrowDown') to = index + 1
    else if (e.key === 'Home') to = 0
    else if (e.key === 'End') to = queue.length - 1
    else return
    e.preventDefault()
    commit(index, to)
    // Keep focus on the same player's grip after the list re-renders.
    const id = queue[index].player_id
    window.setTimeout(() => listRef.current?.querySelector<HTMLButtonElement>(`[data-grip="${id}"]`)?.focus(), 0)
  }

  const shiftFor = (i: number): number => {
    if (!drag || i === drag.from) return 0
    const h = drag.heights[drag.from]
    if (drag.from < drag.over && i > drag.from && i <= drag.over) return -h
    if (drag.from > drag.over && i >= drag.over && i < drag.from) return h
    return 0
  }

  return (
    <ol ref={listRef} className={`drq${drag ? ' is-dragging' : ''}`}>
      {queue.map((q, i) => {
        const pos = (q.position || '').split('/')
        const logo = q.afl_team ? clubLogos[q.afl_team] : undefined
        const lifted = drag?.from === i
        const shown = drag ? (lifted ? drag.over : i + (shiftFor(i) > 0 ? 1 : shiftFor(i) < 0 ? -1 : 0)) : i
        return (
          <li key={q.player_id}
            className={`drq-row${lifted ? ' lifted' : ''}`}
            style={{ transform: lifted ? `translateY(${drag!.dy}px)` : shiftFor(i) ? `translateY(${shiftFor(i)}px)` : undefined }}>
            <span className="drq-rank">{shown + 1}</span>
            <button type="button" className="drq-grip" data-grip={q.player_id}
              aria-label={`Move ${q.player_name ?? 'player'}, number ${i + 1} of ${queue.length}. Drag, or use the arrow keys.`}
              title="Drag to reorder"
              onPointerDown={e => onDown(e, i)} onPointerMove={onMove} onPointerUp={onUp} onPointerCancel={onUp}
              onKeyDown={e => onKey(e, i)}>
              <svg viewBox="0 0 16 16" aria-hidden="true"><rect x="2" y="3.5" width="12" height="1.6" rx=".8" /><rect x="2" y="7.2" width="12" height="1.6" rx=".8" /><rect x="2" y="10.9" width="12" height="1.6" rx=".8" /></svg>
            </button>
            <button type="button" className="drq-who" onClick={() => onOpen(q.player_id)} title={`Open ${q.player_name ?? ''}'s card`}>
              {logo ? <img src={logo} alt="" /> : <span className="drq-nologo" />}
              <span className="drq-name">{q.player_name}</span>
            </button>
            <span className="drq-pos">
              {pos[0] && <span className={`draft-pos-chip ${pos[0].toLowerCase()}${q.position_expected ? ' pos-expected' : ''}`}>{pos[0]}</span>}
            </span>
            <span className={`rt ${rtBand(q.rating ?? null)}`}>{q.rating ?? '-'}</span>
            <span className={`rt rt-line ${rtBand(q.potential ?? null)}`}>{q.potential ?? '-'}</span>
            {canPick ? (
              <button type="button" className="drq-pick" onClick={() => onPick(q.player_id)}>Pick</button>
            ) : (
              <button type="button" className="drq-x" onClick={() => onRemove(q.player_id)} aria-label={`Take ${q.player_name ?? 'player'} out of your queue`} title="Remove">
                <i className="bi bi-x-lg"></i>
              </button>
            )}
          </li>
        )
      })}
    </ol>
  )
}
