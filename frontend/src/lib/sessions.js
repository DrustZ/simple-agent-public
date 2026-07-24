/**
 * Client-side conversation sessions.
 *
 * /chat/stream is stateless (the client sends full history each turn), so
 * sessions live entirely in localStorage. Tool OUTPUTS are never persisted in
 * full — only a <=500 char preview — because a single result can be 50k chars
 * and would blow the ~5MB quota within a few conversations.
 */

export const SESSIONS_KEY = 'medai.sessions.v1'
export const UI_KEY = 'medai.ui.v1'
export const MAX_SESSIONS = 50
const MAX_PREVIEW = 500

let storageDisabled = false
let warnedOnce = false

function storage() {
  if (storageDisabled) return null
  try {
    return typeof window !== 'undefined' ? window.localStorage : null
  } catch {
    return null
  }
}

function disableStorage(err) {
  storageDisabled = true
  if (!warnedOnce) {
    warnedOnce = true
    console.warn('[sessions] localStorage unavailable — sessions are in-memory only', err)
  }
}

let seq = 0
export const newId = () => `${Date.now().toString(36)}-${(seq++).toString(36)}`

export function newSession(now = Date.now()) {
  return { id: newId(), title: null, createdAt: now, updatedAt: now, turns: [] }
}

/** Display title: explicit rename, else first ~45 chars of the first user message. */
export function sessionTitle(s) {
  if (s?.title) return s.title
  const first = s?.turns?.find(t => t.role === 'user' && t.content)
  if (!first) return 'New chat'
  const text = String(first.content).replace(/\s+/g, ' ').trim()
  return text.length > 45 ? text.slice(0, 45).trimEnd() + '…' : text
}

/** Relative timestamp: 2m / 3h / Yesterday / Mar 4. */
export function relativeTime(ts, now = Date.now()) {
  if (!ts) return ''
  const diff = Math.max(0, now - ts)
  const min = Math.floor(diff / 60000)
  if (min < 1) return 'now'
  if (min < 60) return `${min}m`
  const hr = Math.floor(min / 60)
  if (hr < 24) return `${hr}h`
  const d = new Date(ts)
  const startOfToday = new Date(now)
  startOfToday.setHours(0, 0, 0, 0)
  const daysAgo = Math.floor((startOfToday.getTime() - new Date(d).setHours(0, 0, 0, 0)) / 86400000)
  if (daysAgo <= 1) return 'Yesterday'
  return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })
}

export const isStreaming = s => !!s?.turns?.some(t => t.streaming)

/** Chat history (plain role/content) for the API. */
export const toMessages = s =>
  (s?.turns || [])
    .filter(t => (t.role === 'user' || t.role === 'assistant') && t.content)
    .map(t => ({ role: t.role, content: t.content }))

/** Strip heavy fields before writing to localStorage. */
function serializeSession(s) {
  return {
    id: s.id,
    title: s.title ?? null,
    createdAt: s.createdAt,
    updatedAt: s.updatedAt,
    // messages are derived from turns on load; turns carry both the text and
    // the (preview-only) agent activity trace.
    turns: (s.turns || []).map(t =>
      t.role === 'user'
        ? { role: 'user', content: t.content }
        : {
            role: 'assistant',
            content: t.content ?? null,
            error: t.error ?? null,
            stopped: !!t.stopped,
            panelOpen: t.panelOpen ?? null,
            tools: (t.tools || []).map(x => ({
              name: x.name,
              args: x.args,
              preview: typeof x.preview === 'string' ? x.preview.slice(0, MAX_PREVIEW) : null,
              truncated: !!x.truncated,
              previewOnly: true, // full output intentionally not retained
            })),
          }
    ),
  }
}

function reviveSession(raw) {
  if (!raw || typeof raw !== 'object' || !raw.id) return null
  const turns = Array.isArray(raw.turns) ? raw.turns : []
  return {
    id: String(raw.id),
    title: raw.title ?? null,
    createdAt: Number(raw.createdAt) || Date.now(),
    updatedAt: Number(raw.updatedAt) || Number(raw.createdAt) || Date.now(),
    turns: turns.map(t =>
      t.role === 'user'
        ? { id: newId(), role: 'user', content: String(t.content ?? '') }
        : {
            id: newId(),
            role: 'assistant',
            content: t.content ?? null,
            error: t.error ?? null,
            stopped: !!t.stopped,
            status: null,
            streaming: false, // never restore mid-stream state
            panelOpen: t.panelOpen ?? null,
            tools: (Array.isArray(t.tools) ? t.tools : []).map(x => ({
              name: x.name,
              args: x.args,
              preview: x.preview ?? '',
              content: null,
              truncated: !!x.truncated,
              previewOnly: true,
              done: true,
              open: false,
            })),
          }
    ),
  }
}

/** Load persisted sessions; always returns at least one session. */
export function loadSessions() {
  const fresh = () => {
    const s = newSession()
    return { sessions: [s], activeId: s.id }
  }
  const store = storage()
  if (!store) return fresh()
  let raw
  try {
    raw = store.getItem(SESSIONS_KEY)
  } catch (err) {
    disableStorage(err)
    return fresh()
  }
  if (!raw) return fresh()
  try {
    const parsed = JSON.parse(raw)
    const list = (Array.isArray(parsed?.sessions) ? parsed.sessions : [])
      .map(reviveSession)
      .filter(Boolean)
      .sort((a, b) => b.updatedAt - a.updatedAt)
    if (!list.length) return fresh()
    const activeId = list.some(s => s.id === parsed.activeId) ? parsed.activeId : list[0].id
    return { sessions: list, activeId }
  } catch {
    return fresh() // corrupt payload — start clean rather than crash
  }
}

/**
 * Persist sessions (newest 50). On QuotaExceededError drop the oldest half and
 * retry once; if that still fails, degrade to in-memory only. Never throws.
 */
export function saveSessions(sessions, activeId) {
  const store = storage()
  if (!store) return false
  const ordered = [...sessions].sort((a, b) => b.updatedAt - a.updatedAt).slice(0, MAX_SESSIONS)
  const write = list =>
    store.setItem(
      SESSIONS_KEY,
      JSON.stringify({ v: 1, activeId, sessions: list.map(serializeSession) })
    )
  try {
    write(ordered)
    return true
  } catch (err) {
    try {
      write(ordered.slice(0, Math.max(1, Math.floor(ordered.length / 2))))
      return true
    } catch (err2) {
      disableStorage(err2)
      return false
    }
  }
}

export function loadUi() {
  const store = storage()
  const defaults = { examplesOpen: false, corpusOpen: false, railed: false }
  if (!store) return defaults
  try {
    const raw = store.getItem(UI_KEY)
    return raw ? { ...defaults, ...JSON.parse(raw) } : defaults
  } catch {
    return defaults
  }
}

export function saveUi(ui) {
  const store = storage()
  if (!store) return
  try {
    store.setItem(UI_KEY, JSON.stringify(ui))
  } catch (err) {
    disableStorage(err)
  }
}
