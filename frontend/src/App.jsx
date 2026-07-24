import { useCallback, useEffect, useRef, useState } from 'react'
import Sidebar from './components/Sidebar'
import ActivityPanel from './components/ActivityPanel'
import AnswerMarkdown, { DocLinkContext } from './components/AnswerMarkdown'
import DocViewer from './components/DocViewer'
import { API_URL } from './lib/api'
import './App.css'

let nextId = 1
const uid = () => nextId++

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
  const [turns, setTurns] = useState([])
  const [input, setInput] = useState('')
  const [stats, setStats] = useState(null) // null = loading, false = offline, object = ok
  const [streaming, setStreaming] = useState(false)
  const [viewer, setViewer] = useState(null) // { docId, rev, locator } | null

  const abortRef = useRef(null)
  const scrollRef = useRef(null)
  const stickToBottomRef = useRef(true)
  const textareaRef = useRef(null)

  useEffect(() => {
    fetch(`${API_URL}/stats`)
      .then(r => (r.ok ? r.json() : Promise.reject(new Error(`HTTP ${r.status}`))))
      .then(setStats)
      .catch(() => setStats(false))
  }, [])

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

  const updateTurn = useCallback((id, fn) => {
    setTurns(ts => ts.map(t => (t.id === id ? fn(t) : t)))
  }, [])

  const sendMessage = useCallback(
    async text => {
      const content = text.trim()
      if (!content || streaming) return

      setInput('')
      if (textareaRef.current) textareaRef.current.style.height = 'auto'
      stickToBottomRef.current = true

      // History: prior finished user/assistant messages, plus the new user turn.
      const history = [
        ...turns
          .filter(t => t.role === 'user' || (t.role === 'assistant' && t.content))
          .map(t => ({ role: t.role, content: t.content })),
        { role: 'user', content },
      ]

      const assistantId = uid()
      setTurns(ts => [
        ...ts,
        { id: uid(), role: 'user', content },
        {
          id: assistantId,
          role: 'assistant',
          content: null,
          tools: [],
          status: 'thinking',
          streaming: true,
          stopped: false,
          error: null,
          panelOpen: false,
        },
      ])
      setStreaming(true)

      const controller = new AbortController()
      abortRef.current = controller
      let receivedAny = false

      const onEvent = ev => {
        receivedAny = true
        switch (ev.type) {
          case 'status':
            updateTurn(assistantId, t => ({ ...t, status: ev.state }))
            break
          case 'tool_call':
            updateTurn(assistantId, t => ({
              ...t,
              tools: [
                ...t.tools,
                {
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
            updateTurn(assistantId, t => {
              const tools = [...t.tools]
              let i = tools.findIndex(x => !x.done && x.name === ev.name)
              if (i === -1) i = tools.findIndex(x => !x.done)
              if (i !== -1)
                tools[i] = {
                  ...tools[i],
                  done: true,
                  preview: ev.preview ?? '',
                  content: ev.content ?? null, // full output (new backend); preview-only events fall back
                  truncated: !!ev.truncated,
                }
              return { ...t, tools }
            })
            break
          case 'final':
            updateTurn(assistantId, t => ({
              ...t,
              content: ev.content,
              streaming: false,
              status: null,
              tools: t.tools.map(x => (x.done ? x : { ...x, done: true, preview: x.preview ?? '' })),
            }))
            break
          case 'error':
            updateTurn(assistantId, t => ({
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
        if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`)
        await readSseStream(res, onEvent)
        // Stream ended without a final/error event: surface it.
        updateTurn(assistantId, t =>
          t.streaming
            ? { ...t, streaming: false, status: null, error: t.error || 'Stream ended unexpectedly.' }
            : t
        )
      } catch (err) {
        if (err.name === 'AbortError') {
          updateTurn(assistantId, t => ({
            ...t,
            streaming: false,
            status: null,
            stopped: true,
            tools: t.tools.map(x => (x.done ? x : { ...x, done: true, preview: x.preview ?? '' })),
          }))
        } else if (!receivedAny) {
          // Streaming endpoint unreachable — try the non-streaming fallback.
          try {
            const res = await fetch(`${API_URL}/chat`, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ messages: history }),
            })
            if (!res.ok) throw new Error(`HTTP ${res.status}`)
            const data = await res.json()
            updateTurn(assistantId, t => ({
              ...t,
              content: data.reply,
              streaming: false,
              status: null,
            }))
          } catch (err2) {
            updateTurn(assistantId, t => ({
              ...t,
              streaming: false,
              status: null,
              error: `Could not reach the agent backend (${err2.message}). Is it running on localhost:8000?`,
            }))
          }
        } else {
          updateTurn(assistantId, t => ({
            ...t,
            streaming: false,
            status: null,
            error: t.error || `Connection lost: ${err.message}`,
          }))
        }
      } finally {
        setStreaming(false)
        abortRef.current = null
      }
    },
    [streaming, turns, updateTurn]
  )

  const stop = useCallback(() => abortRef.current?.abort(), [])

  const openDoc = useCallback(spec => setViewer(spec), [])
  const closeViewer = useCallback(() => setViewer(null), [])

  const handleKeyDown = e => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      sendMessage(input)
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
    <div className="app">
      <Sidebar stats={stats} onExample={q => sendMessage(q)} busy={streaming} />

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
                        updateTurn(t.id, x => ({ ...x, panelOpen: !x.panelOpen }))
                      }
                      onToggleTool={i =>
                        updateTurn(t.id, x => ({
                          ...x,
                          tools: x.tools.map((tool, j) =>
                            j === i ? { ...tool, open: !tool.open } : tool
                          ),
                        }))
                      }
                    />
                    {t.content && (
                      <div className="bubble bubble-assistant">
                        <AnswerMarkdown>{t.content}</AnswerMarkdown>
                      </div>
                    )}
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
              onClick={() => sendMessage(input)}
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
        />
      )}
    </div>
    </DocLinkContext.Provider>
  )
}
