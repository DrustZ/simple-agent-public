import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import Sidebar from './components/Sidebar'
import ActivityPanel from './components/ActivityPanel'
import AnswerMarkdown from './components/AnswerMarkdown'
import { AbsentIdsContext, DocLinkContext } from './lib/docLinks'
import DocViewer from './components/DocViewer'
import { API_URL } from './lib/api'
import {
  isStreaming as sessionStreaming,
  loadSessions,
  loadUi,
  newId,
  newSession,
  saveSessions,
  saveUi,
  toMessages,
} from './lib/sessions'
import './App.css'

/** Read a POST SSE stream and invoke onEvent for each `data: {json}` payload. */
async function readSseStream(res, onEvent) {
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buf = ''
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buf += decoder.decode(value, { stream: true })
    let sep
    while ((sep = buf.indexOf('\n\n')) !== -1) {
      const chunk = buf.slice(0, sep)
      buf = buf.slice(sep + 2)
      for (const line of chunk.split('\n')) {
        const m = line.match(/^data:\s?(.*)$/)
        if (!m) continue
        try {
          onEvent(JSON.parse(m[1]))
        } catch {
          /* ignore malformed event */
        }
      }
    }
  }
}

export default function App() {
  const initial = useRef(null)
  if (initial.current == null) initial.current = loadSessions()

  const [sessions, setSessions] = useState(initial.current.sessions)
  const [activeId, setActiveId] = useState(initial.current.activeId)
  const [input, setInput] = useState('')
  const [stats, setStats] = useState(null) // null = loading, false = offline, object = ok
  const [viewer, setViewer] = useState(null) // { docId, rev, locator } | null
  const [absentIds, setAbsentIds] = useState(() => new Set()) // resolved lazily
  const [ui, setUi] = useState(loadUi)
  const [pendingDelete, setPendingDelete] = useState(null) // { session, timer }

  // In-flight streams keyed by session id: switching sessions never kills them.
  const abortMapRef = useRef(new Map())
  const sessionsRef = useRef(sessions)
  const scrollRef = useRef(null)
  const stickToBottomRef = useRef(true)
  const textareaRef = useRef(null)
  const saveTimerRef = useRef(null)

  sessionsRef.current = sessions

  const active = useMemo(
    () => sessions.find(s => s.id === activeId) || sessions[0],
    [sessions, activeId]
  )
  const turns = active?.turns || []
  const streaming = sessionStreaming(active)

  useEffect(() => {
    fetch(`${API_URL}/stats`)
      .then(r => (r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`))))
      .then(setStats)
      .catch(() => setStats(false))
  }, [])

  // Debounced persistence (SSE bursts would otherwise write on every event).
  useEffect(() => {
    clearTimeout(saveTimerRef.current)
    saveTimerRef.current = setTimeout(() => saveSessions(sessions, activeId), 400)
    return () => clearTimeout(saveTimerRef.current)
  }, [sessions, activeId])

  useEffect(() => saveUi(ui), [ui])

  // Auto-scroll while the user is near the bottom.
  useEffect(() => {
    const el = scrollRef.current
    if (el && stickToBottomRef.current) el.scrollTop = el.scrollHeight
  }, [turns])

  const handleScroll = useCallback(() => {
    const el = scrollRef.current
    if (!el) return
    stickToBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 96
  }, [])

  /** Update one turn of one session (never "the visible one"). */
  const updateTurn = useCallback((sessionId, turnId, fn) => {
    setSessions(ss =>
      ss.map(s =>
        s.id === sessionId
          ? {
              ...s,
              updatedAt: Date.now(),
              turns: s.turns.map(t => (t.id === turnId ? fn(t) : t)),
            }
          : s
      )
    )
  }, [])

  const sendMessage = useCallback(
    async (text, targetId) => {
      const content = String(text ?? '').trim()
      const sessionId = targetId || activeId
      const session = sessionsRef.current.find(s => s.id === sessionId)
      if (!content || !session || sessionStreaming(session)) return

      setInput('')
      if (textareaRef.current) textareaRef.current.style.height = 'auto'
      stickToBottomRef.current = true

      const history = [...toMessages(session), { role: 'user', content }]
      const assistantId = newId()

      setSessions(ss =>
        ss.map(s =>
          s.id === sessionId
            ? {
                ...s,
                updatedAt: Date.now(),
                turns: [
                  ...s.turns,
                  { id: newId(), role: 'user', content },
                  {
                    id: assistantId,
                    role: 'assistant',
                    content: null,
                    tools: [],
                    status: 'thinking',
                    streaming: true,
                    stopped: false,
                    error: null,
                    reasoning: '',
                    reasoningClosed: false,
                    streamedText: '',
                    panelOpen: null, // auto: open while streaming, collapse on final
                  },
                ],
              }
            : s
        )
      )

      const controller = new AbortController()
      abortMapRef.current.set(sessionId, controller)
      let receivedAny = false
      let responseReceived = false // an HTTP response arrived (even a 4xx/5xx)

      const onEvent = ev => {
        receivedAny = true
        switch (ev.type) {
          case 'status':
            updateTurn(sessionId, assistantId, t => ({ ...t, status: ev.state }))
            break
          case 'reasoning':
            updateTurn(sessionId, assistantId, t => ({
              ...t,
              // A delta after tool activity begins a fresh burst.
              reasoning: (t.reasoningClosed ? '' : t.reasoning || '') + (ev.delta || ''),
              reasoningClosed: false,
            }))
            break
          case 'token':
            updateTurn(sessionId, assistantId, t => ({
              ...t,
              streamedText: (t.streamedText || '') + (ev.delta || ''),
            }))
            break
          case 'tool_call':
            updateTurn(sessionId, assistantId, t => ({
              ...t,
              reasoningClosed: true,
              tools: [
                ...t.tools,
                {
                  callId: ev.call_id ?? null,
                  name: ev.name,
                  args: ev.args,
                  preview: null,
                  content: null,
                  truncated: false,
                  done: false,
                  open: false,
                },
              ],
            }))
            break
          case 'tool_result':
            updateTurn(sessionId, assistantId, t => {
              const tools = [...t.tools]
              // Correlate by call_id when present: parallel same-name calls can
              // return out of order, and name matching would cross the wires.
              let i = ev.call_id != null ? tools.findIndex(x => x.callId === ev.call_id) : -1
              if (i === -1) i = tools.findIndex(x => !x.done && x.name === ev.name)
              if (i === -1) i = tools.findIndex(x => !x.done)
              if (i !== -1)
                tools[i] = {
                  ...tools[i],
                  done: true,
                  preview: ev.preview ?? '',
                  content: ev.content ?? null,
                  truncated: !!ev.truncated,
                }
              return { ...t, tools, reasoningClosed: true }
            })
            break
          case 'final':
            updateTurn(sessionId, assistantId, t => ({
              ...t,
              content: ev.content,
              streamedText: '',
              streaming: false,
              status: null,
              tools: t.tools.map(x => (x.done ? x : { ...x, done: true, preview: x.preview ?? '' })),
            }))
            break
          case 'error':
            updateTurn(sessionId, assistantId, t => ({
              ...t,
              error: ev.message || 'Unknown error',
              streaming: false,
              status: null,
            }))
            break
          case 'done':
          default:
            break
        }
      }

      try {
        const res = await fetch(`${API_URL}/chat/stream`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ messages: history }),
          signal: controller.signal,
        })
        responseReceived = true
        if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`)
        await readSseStream(res, onEvent)
        updateTurn(sessionId, assistantId, t =>
          t.streaming
            ? {
                ...t,
                streaming: false,
                status: null,
                error: t.error || 'Stream ended unexpectedly.',
              }
            : t
        )
      } catch (err) {
        if (err.name === 'AbortError') {
          updateTurn(sessionId, assistantId, t => ({
            ...t,
            streaming: false,
            status: null,
            stopped: true,
            tools: t.tools.map(x => (x.done ? x : { ...x, done: true, preview: x.preview ?? '' })),
          }))
        } else if (!receivedAny && !responseReceived) {
          // Compatibility fallback only when the stream endpoint is truly
          // unreachable; an HTTP error response must surface, not re-run.
          try {
            const res = await fetch(`${API_URL}/chat`, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ messages: history }),
            })
            if (!res.ok) throw new Error(`HTTP ${res.status}`)
            const data = await res.json()
            updateTurn(sessionId, assistantId, t => ({
              ...t,
              content: data.reply,
              streaming: false,
              status: null,
            }))
          } catch (err2) {
            updateTurn(sessionId, assistantId, t => ({
              ...t,
              streaming: false,
              status: null,
              error: `Could not reach the agent backend (${err2.message}). Is it running on localhost:8000?`,
            }))
          }
        } else {
          updateTurn(sessionId, assistantId, t => ({
            ...t,
            streaming: false,
            status: null,
            error: t.error || `Connection lost: ${err.message}`,
          }))
        }
      } finally {
        abortMapRef.current.delete(sessionId)
      }
    },
    [activeId, updateTurn]
  )

  const stop = useCallback(() => abortMapRef.current.get(activeId)?.abort(), [activeId])

  // --- session management -------------------------------------------------
  const focusComposer = () => setTimeout(() => textareaRef.current?.focus(), 0)

  const newChat = useCallback(() => {
    setSessions(ss => {
      const empty = ss.find(s => s.turns.length === 0)
      if (empty) {
        setActiveId(empty.id)
        return ss
      }
      const s = newSession()
      setActiveId(s.id)
      return [s, ...ss]
    })
    setViewer(null)
    focusComposer()
  }, [])

  const selectSession = useCallback(id => {
    setActiveId(id)
    setViewer(null)
    stickToBottomRef.current = true
  }, [])

  const renameSession = useCallback((id, title) => {
    const clean = String(title ?? '').trim()
    setSessions(ss => ss.map(s => (s.id === id ? { ...s, title: clean || null } : s)))
  }, [])

  const deleteSession = useCallback(
    id => {
      abortMapRef.current.get(id)?.abort()
      abortMapRef.current.delete(id)
      const removed = sessionsRef.current.find(s => s.id === id)
      setSessions(ss => {
        const rest = ss.filter(s => s.id !== id)
        if (rest.length === 0) {
          const s = newSession()
          setActiveId(s.id)
          return [s]
        }
        setActiveId(cur => {
          if (cur !== id) return cur
          const newest = [...rest].sort((a, b) => b.updatedAt - a.updatedAt)[0]
          return newest.id
        })
        return rest
      })
      if (removed) {
        setPendingDelete(prev => {
          clearTimeout(prev?.timer)
          const timer = setTimeout(() => setPendingDelete(null), 5000)
          return { session: removed, timer }
        })
      }
    },
    []
  )

  const undoDelete = useCallback(() => {
    setPendingDelete(prev => {
      if (!prev) return null
      clearTimeout(prev.timer)
      setSessions(ss => (ss.some(s => s.id === prev.session.id) ? ss : [prev.session, ...ss]))
      setActiveId(prev.session.id)
      return null
    })
  }, [])

  const setUiKey = useCallback((key, value) => {
    setUi(u => ({ ...u, [key]: typeof value === 'function' ? value(u[key]) : value }))
  }, [])

  // Cmd/Ctrl+K new chat, Cmd/Ctrl+B toggle sidebar pin.
  useEffect(() => {
    const onKey = e => {
      if (!(e.metaKey || e.ctrlKey)) return
      const k = e.key?.toLowerCase()
      if (k === 'k') {
        e.preventDefault()
        newChat()
      } else if (k === 'b') {
        e.preventDefault()
        setUiKey('railed', v => !v)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [newChat, setUiKey])

  const openDoc = useCallback(spec => setViewer(spec), [])
  const markAbsent = useCallback(docId => {
    setAbsentIds(prev => (prev.has(docId) ? prev : new Set(prev).add(docId)))
  }, [])
  const closeViewer = useCallback(() => setViewer(null), [])

  const handleKeyDown = e => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      sendMessage(input, activeId)
    }
  }

  const handleInput = e => {
    setInput(e.target.value)
    const el = e.target
    el.style.height = 'auto'
    el.style.height = Math.min(el.scrollHeight, 160) + 'px'
  }

  return (
    <DocLinkContext.Provider value={openDoc}>
      <AbsentIdsContext.Provider value={absentIds}>
      <div className="app">
        <Sidebar
          stats={stats}
          sessions={sessions}
          activeId={active?.id}
          streamingIds={sessions.filter(sessionStreaming).map(s => s.id)}
          ui={ui}
          setUiKey={setUiKey}
          onExample={q => sendMessage(q, activeId)}
          onNewChat={newChat}
          onSelect={selectSession}
          onRename={renameSession}
          onDelete={deleteSession}
          pendingDelete={pendingDelete}
          onUndoDelete={undoDelete}
          busy={streaming}
        />

        <main className="main">
          <div className="chat-scroll" ref={scrollRef} onScroll={handleScroll}>
            <div className="chat-inner">
              {turns.length === 0 && (
                <div className="empty-state">
                  <div className="empty-icon" aria-hidden="true">
                    <svg viewBox="0 0 24 24" width="26" height="26">
                      <circle cx="10.5" cy="10.5" r="6.5" fill="none" stroke="currentColor" strokeWidth="2" />
                      <path d="M15.5 15.5L21 21" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
                    </svg>
                  </div>
                  <h2>Search the MedAI MX1 QMS corpus</h2>
                  <p>
                    Ask about documents, revisions, traceability, and DHF compliance across 189
                    controlled documents. Try an example query from the sidebar.
                  </p>
                </div>
              )}

              {turns.map(t => {
                if (t.role === 'user') {
                  return (
                    <div key={t.id} className="row row-user">
                      <div className="bubble bubble-user">{t.content}</div>
                    </div>
                  )
                }
                return (
                  <div key={t.id} className="row row-assistant">
                    <div className="assistant-turn">
                      <ActivityPanel
                        turn={t}
                        onTogglePanel={() =>
                          updateTurn(active.id, t.id, x => ({
                            // From auto, flip away from what auto currently shows;
                            // afterwards the explicit choice sticks across `final`.
                            ...x,
                            panelOpen: x.panelOpen == null ? !x.streaming : !x.panelOpen,
                          }))
                        }
                        onToggleTool={i =>
                          updateTurn(active.id, t.id, x => ({
                            ...x,
                            tools: x.tools.map((tool, j) =>
                              j === i ? { ...tool, open: !tool.open } : tool
                            ),
                          }))
                        }
                      />
                      {t.content ? (
                        <div className="bubble bubble-assistant">
                          <AnswerMarkdown>{t.content}</AnswerMarkdown>
                        </div>
                      ) : t.streamedText ? (
                        <div className="bubble bubble-assistant">
                          <div className="streaming-text">
                            {t.streamedText}
                            <span className="stream-caret" aria-hidden="true" />
                          </div>
                        </div>
                      ) : null}
                      {t.error && (
                        <div className="bubble bubble-error" role="alert">
                          <strong>Error</strong> {t.error}
                        </div>
                      )}
                      {t.stopped && !t.content && !t.error && (
                        <div className="bubble bubble-stopped">Generation stopped.</div>
                      )}
                    </div>
                  </div>
                )
              })}
            </div>
          </div>

          <div className="composer">
            <div className="composer-inner">
              <textarea
                ref={textareaRef}
                rows={1}
                value={input}
                onChange={handleInput}
                onKeyDown={handleKeyDown}
                placeholder="Ask about the MX1 document corpus…  (Enter to send, Shift+Enter for newline)"
                aria-label="Message"
              />
              {streaming && (
                <button type="button" className="btn btn-stop" onClick={stop}>
                  <span className="stop-square" aria-hidden="true" />
                  Stop
                </button>
              )}
              <button
                type="button"
                className="btn btn-send"
                onClick={() => sendMessage(input, activeId)}
                disabled={streaming || !input.trim()}
              >
                Send
              </button>
            </div>
          </div>
        </main>

        {viewer && (
          <DocViewer
            key={`${viewer.docId}|${viewer.rev || ''}|${viewer.locator || ''}`}
            spec={viewer}
            onClose={closeViewer}
            onResolved={markAbsent}
          />
        )}
      </div>
      </AbsentIdsContext.Provider>
    </DocLinkContext.Provider>
  )
}
