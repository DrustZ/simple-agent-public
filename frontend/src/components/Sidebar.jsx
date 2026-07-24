import { useEffect, useRef, useState } from 'react'
import { relativeTime, sessionTitle } from '../lib/sessions'

const PEEK_CLOSE_DELAY = 250

const EXAMPLE_GROUPS = [
  [
    'Known-item',
    [
      'Find the Bill of Materials for the MX1 system',
      'Where is the 510(k) summary for the device?',
    ],
  ],
  [
    'Exploratory',
    [
      'What verification test protocols do we have for the MX1?',
      'Show me all risk-related documents',
    ],
  ],
  [
    'Compliance',
    [
      'Does our Design History File include everything required by FDA 21 CFR 820.30?',
      'Which verification protocols trace back to the risk analysis?',
    ],
  ],
  [
    'Extraction',
    [
      'What are the acceptance criteria for the electrical safety verification test?',
      'Summarize all design review action items that are still open',
    ],
  ],
  [
    'Revision',
    [
      'What changed between Rev C and Rev D of the risk analysis?',
      'Show me all ECRs filed in the last year and their status',
    ],
  ],
  [
    'Cross-document',
    [
      'Trace the requirement for electrical leakage testing from the risk file through to the verification report',
      'Map all third-party test reports to the regulatory requirements they satisfy',
    ],
  ],
  [
    'Enumeration',
    [
      'How many engineering change requests are in the system?',
      'How many verification protocols have we completed vs. planned?',
    ],
  ],
]

const EXAMPLE_COUNT = EXAMPLE_GROUPS.reduce((n, [, qs]) => n + qs.length, 0)

/** Bucket sessions (already newest-first) under Today / Yesterday / … headers. */
function groupByDate(sorted, now = Date.now()) {
  const startOfToday = new Date(now).setHours(0, 0, 0, 0)
  const bucketOf = ts => {
    const day = new Date(ts).setHours(0, 0, 0, 0)
    const daysAgo = Math.round((startOfToday - day) / 86400000)
    if (daysAgo <= 0) return 'Today'
    if (daysAgo === 1) return 'Yesterday'
    if (daysAgo <= 7) return 'Previous 7 days'
    return 'Older'
  }
  const groups = []
  for (const s of sorted) {
    const label = bucketOf(s.updatedAt)
    const last = groups[groups.length - 1]
    if (last && last.label === label) last.items.push(s)
    else groups.push({ label, items: [s] })
  }
  return groups
}

function Chevron({ open }) {
  return (
    <svg
      viewBox="0 0 16 16"
      width="12"
      height="12"
      className={'chevron' + (open ? ' chevron-open' : '')}
      aria-hidden="true"
    >
      <path d="M5 3l5 5-5 5" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  )
}

/** Controlled document with a pulse line — same mark as public/favicon.svg. */
function BrandMark() {
  return (
    <span className="brand-mark" aria-hidden="true">
      <svg viewBox="0 0 24 24" width="18" height="18">
        <g
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          strokeLinecap="round"
          strokeLinejoin="round"
        >
          <path d="M14 3.2H7.2A1.7 1.7 0 0 0 5.5 4.9v14.2a1.7 1.7 0 0 0 1.7 1.7h9.6a1.7 1.7 0 0 0 1.7-1.7V7.6z" />
          <path d="M14 3.2v4.4h4.5" />
          <path d="M8 14h1.9l1.5-3.1 1.9 5.6 1.3-2.5H16" />
        </g>
      </svg>
    </span>
  )
}

function Section({ id, label, badge, open, onToggle, children }) {
  return (
    <div className="side-section">
      <button
        type="button"
        className="side-section-head"
        onClick={onToggle}
        aria-expanded={open}
        aria-controls={id}
      >
        <Chevron open={open} />
        <span className="side-section-label">{label}</span>
        {badge != null && <span className="side-section-badge">{badge}</span>}
      </button>
      {open && (
        <div className="side-section-body" id={id}>
          {children}
        </div>
      )}
    </div>
  )
}

function CorpusCard({ stats }) {
  if (stats === null) return <div className="card-muted">Loading corpus stats…</div>
  if (stats === false) {
    return (
      <div className="offline-note">
        <span className="offline-dot" aria-hidden="true" />
        Backend offline — start the API at localhost:8000
      </div>
    )
  }

  const topTypes = Object.entries(stats.per_type || {})
    .map(([type, v]) => [type, v?.physical_files ?? 0])
    .sort((a, b) => b[1] - a[1])
    .slice(0, 8)

  return (
    <>
      <div className="stat-hero">
        <span className="stat-hero-num">{stats.total_files}</span>
        <span className="stat-hero-label">controlled documents</span>
      </div>
      <table className="type-table">
        <thead>
          <tr>
            <th>Type</th>
            <th>Files</th>
          </tr>
        </thead>
        <tbody>
          {topTypes.map(([type, count]) => (
            <tr key={type}>
              <td>
                <code>{type}</code>
              </td>
              <td>{count}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="stat-footnote">
        {stats.empty_files} empty · {stats.obsolete_files} obsolete
        {Number.isFinite(stats.dangling_doc_ids) ? ` · ${stats.dangling_doc_ids} dangling refs` : ''}
      </div>
    </>
  )
}

function ConversationRow({ session, active, streaming, onSelect, onRename, onDelete }) {
  const [menuOpen, setMenuOpen] = useState(false)
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState('')
  const inputRef = useRef(null)

  useEffect(() => {
    if (editing) inputRef.current?.focus()
  }, [editing])

  const startRename = () => {
    setDraft(sessionTitle(session))
    setEditing(true)
    setMenuOpen(false)
  }

  const commit = () => {
    onRename(session.id, draft)
    setEditing(false)
  }

  if (editing) {
    return (
      <div className={'conv-row' + (active ? ' conv-row-active' : '')}>
        <input
          ref={inputRef}
          className="conv-rename"
          value={draft}
          onChange={e => setDraft(e.target.value)}
          onBlur={commit}
          onKeyDown={e => {
            if (e.key === 'Enter') {
              e.preventDefault()
              commit()
            } else if (e.key === 'Escape') {
              e.preventDefault()
              setEditing(false)
            }
          }}
          aria-label="Rename conversation"
        />
      </div>
    )
  }

  return (
    <div
      className={'conv-row' + (active ? ' conv-row-active' : '')}
      onMouseLeave={() => setMenuOpen(false)}
    >
      <button
        type="button"
        className="conv-main"
        onClick={() => onSelect(session.id)}
        title={`${sessionTitle(session)} · ${relativeTime(session.updatedAt)}`}
      >
        {streaming && <span className="conv-live" aria-label="working" />}
        <span className="conv-title">{sessionTitle(session)}</span>
      </button>
      <button
        type="button"
        className="conv-menu-btn"
        title="Conversation options"
        aria-label="Conversation options"
        onClick={e => {
          e.stopPropagation()
          setMenuOpen(v => !v)
        }}
      >
        ⋯
      </button>
      {menuOpen && (
        <div className="conv-menu" role="menu">
          <button type="button" role="menuitem" onClick={startRename}>
            Rename
          </button>
          <button
            type="button"
            role="menuitem"
            className="danger"
            onClick={() => {
              setMenuOpen(false)
              onDelete(session.id)
            }}
          >
            Delete
          </button>
        </div>
      )}
    </div>
  )
}

export default function Sidebar({
  stats,
  sessions,
  activeId,
  streamingIds = [],
  ui,
  setUiKey,
  onExample,
  onNewChat,
  onSelect,
  onRename,
  onDelete,
  pendingDelete,
  onUndoDelete,
  busy,
}) {
  const [peeked, setPeeked] = useState(false)
  const closeTimer = useRef(null)
  const railed = !!ui.railed

  useEffect(() => () => clearTimeout(closeTimer.current), [])
  useEffect(() => {
    if (!railed) setPeeked(false)
  }, [railed])

  const openPeek = () => {
    clearTimeout(closeTimer.current)
    if (railed) setPeeked(true)
  }
  // Small delay so a diagonal path toward a conversation row doesn't close it.
  const closePeek = () => {
    clearTimeout(closeTimer.current)
    closeTimer.current = setTimeout(() => setPeeked(false), PEEK_CLOSE_DELAY)
  }

  const sorted = [...sessions].sort((a, b) => b.updatedAt - a.updatedAt)
  const streamingSet = new Set(streamingIds)

  const selectAndRetract = id => {
    onSelect(id)
    clearTimeout(closeTimer.current)
    setPeeked(false)
  }

  const railClass = railed ? (peeked ? ' sidebar-railed sidebar-peeked' : ' sidebar-railed') : ''

  return (
    <aside
      className={'sidebar' + railClass}
      onMouseEnter={openPeek}
      onMouseLeave={closePeek}
      data-testid="sidebar"
    >
      {/* Icon rail shown when collapsed (hidden behind the panel while peeked) */}
      {railed && (
        <div className="rail">
          <BrandMark />
          <button type="button" className="rail-btn" title="New chat" aria-label="New chat" onClick={onNewChat}>
            +
          </button>
          <button
            type="button"
            className="rail-btn"
            title="Example queries"
            aria-label="Example queries"
            onClick={() => {
              setUiKey('railed', false)
              setUiKey('examplesOpen', true)
            }}
          >
            💬
          </button>
          <button
            type="button"
            className="rail-btn"
            title="Corpus overview"
            aria-label="Corpus overview"
            onClick={() => {
              setUiKey('railed', false)
              setUiKey('corpusOpen', true)
            }}
          >
            ▣
          </button>
        </div>
      )}

      <div className="sidebar-panel">
        <div className="sidebar-header">
          <div className="brand">
            <BrandMark />
            <h1>MedAI QMS Search</h1>
            <button
              type="button"
              className="pin-btn"
              title={railed ? 'Pin sidebar open (Cmd/Ctrl+B)' : 'Collapse sidebar (Cmd/Ctrl+B)'}
              aria-label={railed ? 'Pin sidebar open' : 'Collapse sidebar'}
              onClick={() => setUiKey('railed', v => !v)}
            >
              {railed ? '»' : '«'}
            </button>
          </div>
          <button type="button" className="new-chat-btn" onClick={onNewChat}>
            <span aria-hidden="true">+</span> New chat
          </button>
        </div>

        <div className="conv-list">
          <div className="section-label">Conversations</div>
          {sorted.length === 0 && (
            <div className="conv-empty">No conversations yet — pick an example query to start.</div>
          )}
          {groupByDate(sorted).map(({ label, items }) => (
            <div key={label} className="conv-group" role="group" aria-label={label}>
              <div className="conv-group-label">{label}</div>
              {items.map(s => (
                <ConversationRow
                  key={s.id}
                  session={s}
                  active={s.id === activeId}
                  streaming={streamingSet.has(s.id)}
                  onSelect={selectAndRetract}
                  onRename={onRename}
                  onDelete={onDelete}
                />
              ))}
            </div>
          ))}
          {pendingDelete && (
            <div className="undo-row">
              <span>Conversation deleted</span>
              <button type="button" onClick={onUndoDelete}>
                Undo
              </button>
            </div>
          )}
        </div>

        <div className="sidebar-sections">
          <Section
            id="sec-examples"
            label="Example queries"
            badge={EXAMPLE_COUNT}
            open={!!ui.examplesOpen}
            onToggle={() => setUiKey('examplesOpen', v => !v)}
          >
            {EXAMPLE_GROUPS.map(([group, queries]) => (
              <div key={group} className="example-group">
                <div className="example-group-label">{group}</div>
                {queries.map(q => (
                  <button
                    key={q}
                    type="button"
                    className="example-btn"
                    onClick={() => onExample(q)}
                    disabled={busy}
                  >
                    {q}
                  </button>
                ))}
              </div>
            ))}
          </Section>

          <Section
            id="sec-corpus"
            label="Corpus overview"
            open={!!ui.corpusOpen}
            onToggle={() => setUiKey('corpusOpen', v => !v)}
          >
            <CorpusCard stats={stats} />
          </Section>
        </div>

        <div className="sidebar-footer">
          {stats === false ? (
            <span className="version-chip version-chip-offline">backend offline</span>
          ) : stats ? (
            <span className="version-chip" title={stats.corpus_version}>
              {stats.corpus_version} · {stats.total_files} docs
            </span>
          ) : (
            <span className="version-chip">connecting…</span>
          )}
        </div>
      </div>
    </aside>
  )
}
