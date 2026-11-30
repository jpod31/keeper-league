import { useEffect, useRef, useState } from 'react'
import { api, patch, post } from '../../lib/api'

interface Note { id: number; player_id: number; body: string; created_at: string; edited_at?: string | null }

/** "Mon 23 Nov 2026, 5:14 pm" in the reader's own time zone. */
export function noteStamp(iso: string): string {
  const d = new Date(iso)
  const date = d.toLocaleDateString('en-AU', { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' })
  const time = d.toLocaleTimeString('en-AU', { hour: 'numeric', minute: '2-digit' })
  return `${date}, ${time}`
}

const MAX = 2000

/**
 * A note open for editing, in place of its text: the text box grows with
 * the note, Save (or Ctrl/Cmd+Enter) keeps it, Cancel (or Esc) puts it back.
 * Used by the card's notes and the notes panel; `cls` is their prefix
 * (.pn-edit / .nd-edit in static/style.css).
 */
export function NoteEdit({ body, onSave, onCancel, cls }: {
  body: string; onSave: (body: string) => Promise<void>; onCancel: () => void; cls: 'pn' | 'nd'
}) {
  const [text, setText] = useState(body)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const ref = useRef<HTMLTextAreaElement>(null)
  useEffect(() => {
    const t = ref.current
    if (!t) return
    t.focus()
    t.setSelectionRange(t.value.length, t.value.length)
  }, [])
  useEffect(() => { const t = ref.current; if (t) { t.style.height = 'auto'; t.style.height = Math.min(320, t.scrollHeight) + 'px' } }, [text])
  const changed = text.trim() !== body.trim()
  async function save() {
    const b = text.trim()
    if (!b || saving) return
    if (!changed) { onCancel(); return }
    setSaving(true); setError(null)
    try { await onSave(b) } catch { setError('That change was not saved. Try again.'); setSaving(false) }
  }
  return (
    <div className={`${cls}-edit`}>
      <textarea ref={ref} value={text} rows={2} aria-label="Edit note"
        onChange={e => setText(e.target.value.slice(0, MAX))}
        onKeyDown={e => {
          if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') save()
          if (e.key === 'Escape') { e.stopPropagation(); onCancel() }
        }} />
      <div className={`${cls}-edit-acts`}>
        <button type="button" className={`${cls}-edit-save`} onClick={save} disabled={!text.trim() || saving}>{saving ? 'Saving' : 'Save'}</button>
        <button type="button" className={`${cls}-edit-cancel`} onClick={onCancel}>Cancel</button>
      </div>
      {error && <div className={`${cls}-error`} role="alert">{error}</div>}
    </div>
  )
}

/** "Mon 23 Nov 2026, 5:14 pm", plus "edited" when the text was changed. */
export function editedMark(n: { edited_at?: string | null }) {
  return n.edited_at ? <span className="note-edited" title={`Edited ${noteStamp(n.edited_at)}`}>edited</span> : null
}

/**
 * A manager's private notes on one player: add as many as you like, each
 * stamped with when it was written, each editable and deletable. Nobody else sees them,
 * and they follow the player across every league you are in.
 * Styles: .pn-* in static/style.css.
 */
export function PlayerNotes({ playerId, onCount }: { playerId: number; onCount?: (n: number) => void }) {
  const [notes, setNotes] = useState<Note[] | null>(null)
  const [draft, setDraft] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [confirmId, setConfirmId] = useState<number | null>(null)
  const [editId, setEditId] = useState<number | null>(null)

  useEffect(() => {
    let live = true
    setNotes(null)
    api<{ notes: Note[] }>(`/api/players/${playerId}/notes`)
      .then(d => { if (live) setNotes(d.notes) })
      .catch(() => { if (live) { setNotes([]); setError('Your notes could not be loaded.') } })
    return () => { live = false }
  }, [playerId])

  useEffect(() => { if (notes) onCount?.(notes.length) }, [notes])

  async function add() {
    const body = draft.trim()
    if (!body || saving) return
    setSaving(true); setError(null)
    try {
      const d = await post<{ note: Note }>(`/api/players/${playerId}/notes`, { body })
      setNotes(n => [d.note, ...(n || [])])
      setDraft('')
    } catch {
      setError('That note was not saved. Try again.')
    } finally {
      setSaving(false)
    }
  }

  async function remove(id: number) {
    const before = notes
    setNotes(n => (n || []).filter(x => x.id !== id))
    setConfirmId(null)
    try {
      await api(`/api/players/notes/${id}`, { method: 'DELETE' })
    } catch {
      setNotes(before)
      setError('That note was not deleted. Try again.')
    }
  }

  async function edit(id: number, body: string) {
    const d = await patch<{ note: Note }>(`/api/players/notes/${id}`, { body })
    setNotes(n => (n || []).map(x => x.id === id ? d.note : x))
    setEditId(null)
  }

  return (
    <section className="pn">
      <div className="pn-head">
        <h3>My notes</h3>
        {notes && notes.length > 0 && <span className="pn-count">{notes.length}</span>}
        <span className="pn-private"><i className="bi bi-lock-fill"></i> Only you see these</span>
      </div>

      <div className="pn-add">
        <textarea
          value={draft}
          onChange={e => setDraft(e.target.value.slice(0, MAX))}
          onKeyDown={e => { if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') add() }}
          placeholder="Write a note on this player"
          rows={2}
          aria-label="New note"
        />
        <button type="button" className="pn-save" onClick={add} disabled={!draft.trim() || saving}>
          {saving ? 'Saving' : 'Add note'}
        </button>
      </div>
      {error && <div className="pn-error" role="alert">{error}</div>}

      {notes === null ? (
        <div className="pn-empty">Loading notes</div>
      ) : notes.length === 0 ? (
        <div className="pn-empty">No notes yet.</div>
      ) : (
        <ul className="pn-list">
          {notes.map(n => (
            <li key={n.id} className="pn-note">
              <div className="pn-note-top">
                <time dateTime={n.created_at}>{noteStamp(n.created_at)}</time>
                {editedMark(n)}
                {editId !== n.id && confirmId !== n.id && (
                  <button type="button" className="pn-pencil" onClick={() => { setEditId(n.id); setConfirmId(null) }} aria-label="Edit this note">
                    <i className="bi bi-pencil"></i>
                  </button>
                )}
                {confirmId === n.id ? (
                  <span className="pn-confirm">
                    <button type="button" className="pn-del-yes" onClick={() => remove(n.id)}>Delete</button>
                    <button type="button" className="pn-del-no" onClick={() => setConfirmId(null)}>Keep</button>
                  </span>
                ) : (
                  <button type="button" className="pn-del" onClick={() => setConfirmId(n.id)} aria-label="Delete this note">
                    <i className="bi bi-trash3"></i>
                  </button>
                )}
              </div>
              {editId === n.id
                ? <NoteEdit cls="pn" body={n.body} onSave={b => edit(n.id, b)} onCancel={() => setEditId(null)} />
                : <p className="pn-text" onClick={() => setEditId(n.id)} title="Click to edit">{n.body}</p>}
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
