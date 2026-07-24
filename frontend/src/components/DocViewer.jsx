import { useContext, useEffect, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { API_URL } from '../lib/api'
import { DocLinkContext } from '../lib/docLinks'

const MIN_WIDTH = 320
const DEFAULT_WIDTH = 420
const WIDTH_KEY = 'medai.viewerWidth'

function loadWidth() {
  try {
    const v = Number(window.localStorage?.getItem(WIDTH_KEY))
    if (Number.isFinite(v) && v >= MIN_WIDTH) return v
  } catch {
    /* storage unavailable */
  }
  return DEFAULT_WIDTH
}

function CopyIcon() {
  return (
    <svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true">
      <rect x="5.5" y="5.5" width="8" height="8" rx="1.5" fill="none" stroke="currentColor" strokeWidth="1.4" />
      <path d="M10.5 3.5v-1a1 1 0 0 0-1-1h-6a1 1 0 0 0-1 1v6a1 1 0 0 0 1 1h1" fill="none" stroke="currentColor" strokeWidth="1.4" />
    </svg>
  )
}

function CheckIcon() {
  return (
    <svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true">
      <path d="M3 8.5l3.2 3.2L13 5" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  )
}

/** Monospace path line with a tiny copy-to-clipboard button. */
function PathRow({ text }) {
  const [copied, setCopied] = useState(false)
  return (
    <div className="viewer-path-row">
      <code className="viewer-path" title={text}>
        {text}
      </code>
      <button
        type="button"
        className="icon-copy"
        title="Copy path"
        aria-label={`Copy path: ${text}`}
        onClick={() => {
          try {
            navigator.clipboard?.writeText(text)
            setCopied(true)
            setTimeout(() => setCopied(false), 1200)
          } catch {
            /* clipboard unavailable */
          }
        }}
      >
        {copied ? <CheckIcon /> : <CopyIcon />}
      </button>
    </div>
  )
}

/** Find the first (document-order) element whose text contains `needle`. */
function findByText(root, needle) {
  const norm = s => String(s).replace(/\s+/g, ' ').trim()
  const n = norm(needle).slice(0, 60)
  if (!n) return null
  const candidates = root.querySelectorAll('h1,h2,h3,h4,h5,h6,tr,li,p,blockquote,pre')
  for (const el of candidates) {
    if (norm(el.textContent).includes(n)) return el
  }
  return null
}

/**
 * Resolve the anchor to a DOM element inside the rendered markdown.
 *  - table_row: (table_ordinal)-th <table> (1-based), kept_row_ordinal 0 is the
 *    thead row, k>0 is tbody row k-1. Falls back to text search.
 *  - text / heading (incl. windowed docs): text search on the first ~60 chars.
 */
function resolveAnchor(root, anchor) {
  if (!anchor) return null
  if (anchor.kind === 'table_row' && anchor.table_ordinal != null) {
    const table = root.querySelectorAll('table')[anchor.table_ordinal - 1]
    if (table) {
      const k = anchor.kept_row_ordinal
      if (k === 0) {
        const head = table.querySelector('thead tr') || table.querySelector('tr')
        if (head) return head
      } else if (k > 0) {
        const row = table.querySelectorAll('tbody tr')[k - 1]
        if (row) return row
      }
    }
  }
  return anchor.text ? findByText(root, anchor.text) : null
}

function formatResolution(r) {
  if (!r || !r.state) return null
  let s = String(r.state)
  if (r.basis) s += ` — ${r.basis}`
  if (Array.isArray(r.candidates) && r.candidates.length > 1) {
    s += ` — candidates ${r.candidates.join('/')}`
  }
  return s
}

function formatMetaLine(d) {
  const parts = []
  if (d.status) parts.push(String(d.status))
  if (d.signed) parts.push('signed')
  if (typeof d.word_count === 'number') parts.push(`${d.word_count.toLocaleString()} words`)
  if (d.flattened_workbook) parts.push('flattened workbook')
  return parts.join(' · ')
}

const MD_COMPONENTS = {
  a: ({ node: _node, children, ...props }) => (
    <a target="_blank" rel="noreferrer" {...props}>
      {children}
    </a>
  ),
  table: ({ node: _node, children, ...props }) => (
    <div className="md-table-wrap">
      <table {...props}>{children}</table>
    </div>
  ),
}

/**
 * Absence dossier: the ID is cited in the corpus but has no file (or appears
 * nowhere at all). This is a finding, not a failure — every "cited by" row
 * jumps to the exact location that cites the missing document.
 */
function AbsenceDossier({ data, onOpen }) {
  const cited = Array.isArray(data.cited_by) ? data.cited_by : []
  return (
    <div className="absence">
      <p className="absence-note">{data.note || 'Not present in this corpus snapshot.'}</p>
      {typeof data.total_mentions === 'number' && (
        <div className="absence-stats">
          <span className="absence-stat-num">{data.total_mentions.toLocaleString()}</span>
          <span>{data.total_mentions === 1 ? 'mention' : 'mentions'} across the corpus</span>
        </div>
      )}
      {cited.length > 0 && (
        <>
          <div className="viewer-section-title">
            Cited by
            {typeof data.cited_by_count === 'number' && data.cited_by_count > cited.length
              ? ` (${cited.length} of ${data.cited_by_count})`
              : ''}
          </div>
          <div className="cited-list">
            {cited.map((c, i) => {
              const loc = c.evidence?.loc || null
              return (
                <button
                  key={`${c.from_doc}-${i}`}
                  type="button"
                  className="cited-row"
                  title={`Open ${c.from_doc}${loc ? ` at ${loc}` : ''}`}
                  onClick={() => onOpen({ docId: c.from_doc, rev: c.rev || null, locator: loc })}
                >
                  <span className="cited-head">
                    <code className="cited-doc">{c.from_doc}</code>
                    {c.rev && <span className="cited-rev">Rev {c.rev}</span>}
                    {typeof c.mentions === 'number' && (
                      <span className="cited-count">{c.mentions}&times;</span>
                    )}
                  </span>
                  {c.evidence && (
                    <span className="cited-evidence">
                      {loc && <code className="cited-loc">{loc}</code>}
                      {c.evidence.span && <span className="cited-span">{c.evidence.span}</span>}
                    </span>
                  )}
                </button>
              )
            })}
          </div>
        </>
      )}
    </div>
  )
}

/**
 * Whole-document viewer: renders converted_md/<dir>/document.md as markdown
 * and scrolls/highlights the cited location via the backend-provided anchor.
 * Giant docs come back windowed ({windowed, window:{table,start,end,total}})
 * and page through rows via the window_start query param, so the client never
 * has to render a multi-hundred-k body.
 * spec: { docId, rev, locator } — rev/locator optional.
 * Keyed by the parent on docId|rev|locator so state resets per navigation.
 */
export default function DocViewer({ spec, onClose, onResolved }) {
  const openDoc = useContext(DocLinkContext) || (() => {})
  const [state, setState] = useState({ loading: true, data: null, error: null })
  const [windowStart, setWindowStart] = useState(null) // null = server default window
  const [width, setWidth] = useState(loadWidth)
  const widthRef = useRef(width)
  const bodyRef = useRef(null)
  const pagedRef = useRef(false) // true after manual window paging: skip anchor scroll

  useEffect(() => {
    let cancelled = false
    setState(s => ({ ...s, loading: true, error: null }))
    const params = new URLSearchParams()
    if (spec.rev) params.set('rev', spec.rev)
    if (spec.locator) params.set('locator', spec.locator)
    if (windowStart != null) params.set('window_start', String(windowStart))
    fetch(`${API_URL}/doc/${encodeURIComponent(spec.docId)}/markdown?${params.toString()}`)
      .then(async r => {
        let json = null
        try {
          json = await r.json()
        } catch {
          /* non-JSON response */
        }
        if (!r.ok) throw new Error(json?.error || `HTTP ${r.status}`)
        if (json == null) throw new Error(`HTTP ${r.status}`)
        if (json.error) throw new Error(json.error)
        return json
      })
      .then(json => {
        if (cancelled) return
        setState({ loading: false, data: json, error: null })
        if (json?.absent === true) onResolved?.(json.doc_id || spec.docId, true)
      })
      .catch(e => {
        if (!cancelled) setState({ loading: false, data: null, error: e.message })
      })
    return () => {
      cancelled = true
    }
  }, [spec.docId, spec.rev, spec.locator, windowStart])

  const { loading, data, error } = state
  const markdown = typeof data?.markdown === 'string' ? data.markdown : null

  // Scroll to + highlight the cited location AFTER the markdown is in the DOM.
  // Effects run post-commit (markdown is rendered synchronously in the same
  // commit as `data`), and the short retry loop covers any residual timing so
  // the highlight cannot race the mount. Manual paging resets to the top.
  useEffect(() => {
    if (!data) return
    if (pagedRef.current) {
      if (bodyRef.current) bodyRef.current.scrollTop = 0
      return
    }
    let attempts = 0
    let timer = null
    const tryAnchor = () => {
      const root = bodyRef.current
      const target = root ? resolveAnchor(root, data.anchor) : null
      if (target) {
        target.classList.add('doc-hl')
        target.scrollIntoView({ block: 'center' })
        return
      }
      if (++attempts < 10) timer = setTimeout(tryAnchor, 60)
    }
    tryAnchor()
    return () => clearTimeout(timer)
  }, [data])

  // Escape closes the viewer.
  useEffect(() => {
    const onKey = e => {
      if (e.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  // Drag-resize via the left-border handle (min 320px, max 70vw, persisted).
  const startResize = e => {
    e.preventDefault()
    const startX = e.clientX
    const startW = widthRef.current
    const onMove = ev => {
      const max = Math.round(window.innerWidth * 0.7)
      const w = Math.min(Math.max(MIN_WIDTH, startW + (startX - ev.clientX)), max)
      widthRef.current = w
      setWidth(w)
    }
    const onUp = () => {
      window.removeEventListener('mousemove', onMove)
      window.removeEventListener('mouseup', onUp)
      document.body.style.userSelect = ''
      document.body.style.cursor = ''
      try {
        window.localStorage?.setItem(WIDTH_KEY, String(widthRef.current))
      } catch {
        /* storage unavailable */
      }
    }
    document.body.style.userSelect = 'none'
    document.body.style.cursor = 'col-resize'
    window.addEventListener('mousemove', onMove)
    window.addEventListener('mouseup', onUp)
  }

  // Click a table cell to toggle full-text wrap (cells are ellipsized).
  const onBodyClick = e => {
    const cell = e.target?.closest?.('td, th')
    if (cell && bodyRef.current?.contains(cell)) cell.classList.toggle('cell-expanded')
  }

  const pageWindow = start => {
    pagedRef.current = true
    setWindowStart(start)
  }

  const absent = data?.absent === true
  const docId = data?.doc_id || spec.docId
  const rev = absent ? null : data?.rev || spec.rev
  const obsolete = /obsolete/i.test(data?.status || '')
  const warnings = Array.isArray(data?.warnings) ? data.warnings : []
  const metaLine = data ? formatMetaLine(data) : ''
  const resolution = formatResolution(data?.resolution)
  const convertedPath = data?.converted_dir
    ? `medAIdata/converted_md/${data.converted_dir}/document.md`
    : null
  const win = data?.windowed ? data.window : null
  const rowWindow = !!win && !win.chars && win.start != null

  return (
    <aside className="viewer" style={{ '--viewer-w': `${width}px` }} aria-label="Document viewer">
      <div
        className="viewer-resize"
        role="separator"
        aria-orientation="vertical"
        aria-label="Resize document viewer"
        onMouseDown={startResize}
      />
      <div className="viewer-header">
        <div className="viewer-head-row">
          <code className="viewer-docid">{docId}</code>
          {rev && (
            <span className={'rev-chip' + (obsolete ? ' rev-chip-obsolete' : '')}>Rev {rev}</span>
          )}
          {absent && <span className="absent-chip">Not in this corpus snapshot</span>}
          {!absent && spec.locator && <code className="viewer-locator">{spec.locator}</code>}
          <button
            type="button"
            className="viewer-close"
            onClick={onClose}
            aria-label="Close document viewer"
          >
            &times;
          </button>
        </div>
        {data?.title && <div className="viewer-title">{data.title}</div>}
        {metaLine && <div className="viewer-meta-line">{metaLine}</div>}
        {resolution && <div className="viewer-meta-line viewer-resolution">{resolution}</div>}
        {(data?.source_file || convertedPath) && (
          <div className="viewer-paths">
            {data?.source_file && <PathRow text={data.source_file} />}
            {convertedPath && <PathRow text={convertedPath} />}
          </div>
        )}
      </div>

      {warnings.map((w, i) => (
        <div key={i} className="viewer-warning">
          {w}
        </div>
      ))}

      {data?.truncated && (
        <div className="viewer-truncated-note">
          Document truncated at 800k chars — cited location may be beyond the cut.
        </div>
      )}

      {rowWindow && (
        <div className="viewer-window-bar">
          <button
            type="button"
            className="window-btn"
            disabled={win.start <= 0}
            onClick={() => pageWindow(Math.max(0, win.start - 60))}
          >
            &larr; Earlier rows
          </button>
          <span className="viewer-window-label">
            Windowed view — rows {win.start}&ndash;{win.end} of {win.total} (table {win.table})
          </span>
          <button
            type="button"
            className="window-btn"
            disabled={win.total != null && win.end >= win.total}
            onClick={() => pageWindow(win.end)}
          >
            Later rows &rarr;
          </button>
        </div>
      )}
      {win && !rowWindow && (
        <div className="viewer-window-bar">
          <span className="viewer-window-label">Windowed view — partial document</span>
        </div>
      )}

      <div className="viewer-body" ref={bodyRef} onClick={onBodyClick}>
        {loading && (
          <div className="viewer-loading">
            <span className="spinner" /> Loading document&hellip;
          </div>
        )}

        {!loading && (error || data?.error != null) && (
          <div className="viewer-error">
            Could not load document: {error || String(data.error)}
          </div>
        )}

        {!loading && !error && absent && <AbsenceDossier data={data} onOpen={openDoc} />}

        {!loading && !error && data && data.error == null && !absent && (
          <>
            {markdown ? (
              <div className="viewer-markdown">
                <ReactMarkdown remarkPlugins={[remarkGfm]} components={MD_COMPONENTS}>
                  {markdown}
                </ReactMarkdown>
              </div>
            ) : (
              <div className="viewer-empty">Document body is empty.</div>
            )}
          </>
        )}
      </div>
    </aside>
  )
}
