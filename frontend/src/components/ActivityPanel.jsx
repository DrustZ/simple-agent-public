import { useEffect, useRef, useState } from 'react'
import { narrate, resultSummary } from '../lib/narration'

const MIN_PHRASE_MS = 350

/**
 * Hold a phrase on screen for a minimum time so fast event bursts don't flash.
 * The first phrase shows immediately; later changes queue behind the floor.
 */
function useStablePhrase(next, minMs = MIN_PHRASE_MS) {
  const [shown, setShown] = useState(next)
  const changedAt = useRef(Date.now())
  useEffect(() => {
    if (next === shown) return undefined
    const wait = minMs - (Date.now() - changedAt.current)
    if (wait <= 0) {
      changedAt.current = Date.now()
      setShown(next)
      return undefined
    }
    const t = setTimeout(() => {
      changedAt.current = Date.now()
      setShown(next)
    }, wait)
    return () => clearTimeout(t)
  }, [next, shown, minMs])
  return shown
}

function formatArgs(args) {
  if (!args || typeof args !== 'object') return ''
  return Object.entries(args)
    .map(([k, v]) => {
      let s
      try {
        s = JSON.stringify(v)
      } catch {
        s = String(v)
      }
      if (s && s.length > 48) s = s.slice(0, 45) + '…'
      return `${k}=${s}`
    })
    .join(', ')
}

/** Pretty-print JSON output when it parses; otherwise return the raw text. */
function prettyMaybeJson(text) {
  if (typeof text !== 'string') return String(text ?? '')
  const s = text.trim()
  if (s && (s[0] === '{' || s[0] === '[' || s[0] === '"')) {
    try {
      return JSON.stringify(JSON.parse(s), null, 2)
    } catch {
      /* not JSON — fall through to raw */
    }
  }
  return text
}

/**
 * Anthropic's SUMMARIZED reasoning (not a raw chain of thought). Shows the
 * tail while streaming; click to expand the full burst.
 */
function ReasoningBlock({ text }) {
  const [open, setOpen] = useState(false)
  const bodyRef = useRef(null)
  const lines = String(text).split('\n').filter(Boolean)
  const tail = lines.slice(-2).join('\n')
  useEffect(() => {
    const el = bodyRef.current
    if (el && !open) el.scrollTop = el.scrollHeight
  }, [text, open])
  return (
    <div className="reasoning">
      <button
        type="button"
        className="reasoning-head"
        onClick={() => setOpen(v => !v)}
        aria-expanded={open}
      >
        <Chevron open={open} />
        <span>Reasoning (summary)</span>
      </button>
      <div className={'reasoning-body' + (open ? ' reasoning-body-open' : '')} ref={bodyRef}>
        {open ? text : tail}
      </div>
    </div>
  )
}

/** Live narration line: pulsing dot + the current phrase (single line, faded). */
function NarrationLine({ turn }) {
  const phrase = useStablePhrase(narrate(turn))
  return (
    <div className="activity-status">
      <span className="live-dot" aria-hidden="true" />
      <span className="narration" title={phrase}>
        {phrase}
      </span>
    </div>
  )
}

function ToolIcon() {
  return (
    <svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true">
      <path
        d="M6.5 2.5a4 4 0 0 1 5.53 4.6l1.72 1.72a1.5 1.5 0 0 1 0 2.12l-.81.81a1.5 1.5 0 0 1-2.12 0L9.1 10.03a4 4 0 0 1-4.6-5.53l2.25 2.25 1.7-.42.43-1.71L6.5 2.5z"
        fill="currentColor"
      />
      <path d="M2.2 11.7l3.4-3.4 1.4 1.4-3.4 3.4a1 1 0 0 1-1.4-1.4z" fill="currentColor" />
    </svg>
  )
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
      <path
        d="M5 3l5 5-5 5"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  )
}

function CopyButton({ text }) {
  const [copied, setCopied] = useState(false)
  return (
    <button
      type="button"
      className="copy-btn"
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
      {copied ? 'Copied' : 'Copy'}
    </button>
  )
}

function IOBlock({ label, text, truncated = false }) {
  return (
    <div className="tool-block">
      <div className="tool-block-head">
        <span className="tool-block-label">{label}</span>
        <CopyButton text={text} />
      </div>
      <div className="tool-block-body">
        {text}
        {truncated && <div className="tool-truncated">… (truncated at 50k chars)</div>}
      </div>
    </div>
  )
}

function ToolEntry({ tool, onToggle }) {
  const output = tool.content ?? tool.preview // backwards-compat: preview-only events
  const summary = tool.done ? resultSummary(tool.name, output) : null
  return (
    <li className="tool-entry">
      <span className={'tool-node' + (tool.done ? ' tool-node-done' : '')}>
        <ToolIcon />
      </span>
      <div className="tool-body">
        <button type="button" className="tool-head" onClick={onToggle}>
          <code className="tool-sig">
            <span className="tool-name">{tool.name}</span>({formatArgs(tool.args)})
          </code>
          {summary && (
            <span className={'tool-summary' + (summary.error ? ' tool-summary-error' : '')}>
              {summary.text}
            </span>
          )}
          {!tool.done ? (
            <span className="spinner" aria-label="running" />
          ) : (
            <Chevron open={tool.open} />
          )}
        </button>
        {tool.open && (
          <div className="tool-io">
            <IOBlock
              label="Input"
              text={tool.args != null ? JSON.stringify(tool.args, null, 2) : '(no input)'}
            />
            {tool.done && (
              <IOBlock
                label="Output"
                text={prettyMaybeJson(output ?? '')}
                truncated={!!tool.truncated}
              />
            )}
          </div>
        )}
      </div>
    </li>
  )
}

export default function ActivityPanel({ turn, onTogglePanel, onToggleTool }) {
  const { tools, streaming, panelOpen } = turn
  const scrollRef = useRef(null)
  const stickRef = useRef(true)
  // Kept warm while streaming so collapsing the panel surfaces the phrase
  // immediately, but only RENDERED when collapsed — the expanded panel's
  // narration line owns the status, and it must never appear in both.
  const headerPhrase = useStablePhrase(streaming ? narrate(turn) : '')

  // panelOpen is tri-state: null = auto (expanded while streaming, collapsed
  // once the answer lands); true/false = explicit user choice, which sticks.
  const expanded = panelOpen == null ? streaming : panelOpen
  const n = tools.length

  // While streaming, follow the newest entry only if already at the bottom.
  useEffect(() => {
    if (!expanded || !streaming) return
    const el = scrollRef.current
    if (el && stickRef.current) el.scrollTop = el.scrollHeight
  }, [expanded, streaming, tools])

  if (!streaming && tools.length === 0) return null

  const onScroll = () => {
    const el = scrollRef.current
    if (el) stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40
  }

  return (
    <div className={'activity' + (expanded ? ' activity-expanded' : '')}>
      <button
        type="button"
        className="activity-header"
        onClick={onTogglePanel}
        aria-expanded={expanded}
      >
        <Chevron open={expanded} />
        {streaming ? (
          <span className="live-dot" aria-hidden="true" />
        ) : (
          <span className="activity-summary-icon" aria-hidden="true">
            🔧
          </span>
        )}
        <span className="activity-header-label">
          {streaming && !expanded && headerPhrase ? (
            <span className="narration">{headerPhrase}</span>
          ) : (
            <>
              Agent activity
              {n > 0 && (
                <span className="activity-count">
                  {' '}
                  — {n} tool call{n === 1 ? '' : 's'}
                </span>
              )}
            </>
          )}
        </span>
      </button>
      {expanded && (
        <div className="activity-detail">
          <div className="activity-scroll" ref={scrollRef} onScroll={onScroll}>
            {tools.length > 0 && (
              <ol className="tool-timeline">
                {tools.map((t, i) => (
                  <ToolEntry key={i} tool={t} onToggle={() => onToggleTool(i)} />
                ))}
              </ol>
            )}
          </div>
          {turn.reasoning ? <ReasoningBlock text={turn.reasoning} /> : null}
          {streaming && <NarrationLine turn={turn} />}
        </div>
      )}
    </div>
  )
}
