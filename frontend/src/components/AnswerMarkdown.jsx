import { createContext, useContext, useMemo } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { AbsentIdsContext, DocLinkContext } from '../lib/docLinks'

// Re-exported for existing importers; the contexts live in lib/docLinks.
export { DocLinkContext }

/** Per-message citation index (Map key -> entry), provided by AnswerMarkdown. */
const CiteIndexContext = createContext(null)

// Matches citations like [RSK-P01-010 Rev E, t:2:r:9], [3P-P01-33 Rev A],
// or [DHF-P01-001 Rev B, Obsolete]. Requires a hyphenated doc-id shape and
// ignores markdown links via the (?!\() lookahead.
const CITE_RE =
  /\[([A-Z0-9]{2,}(?:-[A-Za-z0-9]+)+(?:\s+Rev\.?\s*[A-Za-z0-9]+)?(?:\s*[,;][^\][\n]{0,80})?)\](?!\()/g

// Bare document IDs in prose (e.g. "Sources" lines like "- RSK-P01-013 Rev C — ..."),
// optionally followed by "Rev X".
const BARE_ID_RE =
  /\b((?:3P|BOM|DHF|DMR|DR|ECR|ESF|IFU|MEMO|PLN|QSR|RSK|TRA|VVAM|VVPR)(?:-(?:P01|SWV|MX1))?-(?:\d{2,3}|MX1))(\s+Rev\.?\s*[A-Z0-9]{1,3})?\b/g

// Sentinel prefixes (private-use codepoints) used to smuggle matches through
// the markdown parser as inline code, so tables/lists/headings stay intact.
const CITE_MARK = '\uE000'
const LINK_MARK = '\uE001'

/** Parse "RSK-P01-010 Rev E, t:2:r:9" -> { docId, rev, locator } (rev/locator nullable). */
export function parseCitation(text) {
  const parts = String(text).split(',').map(s => s.trim())
  const m = parts[0].match(
    /^([A-Za-z0-9]{2,}(?:-[A-Za-z0-9]+)+)(?:\s+Rev\.?\s*([A-Za-z0-9]{1,3}))?/
  )
  if (!m) return null
  const locator = parts.slice(1).find(p => /^[tsb]:/i.test(p)) || null
  return { docId: m[1], rev: m[2] || null, locator }
}

const specKey = spec => `${spec.docId}|${spec.rev || ''}|${spec.locator || ''}`

/** Drop a trailing ", Obsolete" / "(Obsolete)" tail from the citation text. */
const stripObsoleteTail = text => String(text).replace(/\s*[,;]?\s*\(?obsolete\)?\s*$/i, '')

/**
 * Single pass over the raw markdown:
 *  - wraps [citations] as CITE_MARK inline code and assigns each unique
 *    doc+rev+locator a number in order of first appearance;
 *  - wraps bare doc IDs as LINK_MARK inline code (outside code spans, so
 *    citations — already code spans by then — take precedence);
 *  - fenced code blocks are left untouched.
 * Returns { text, citations, index }.
 */
export function buildCitationModel(md) {
  const citations = [] // ordered unique entries
  const index = new Map() // key -> entry

  const register = raw => {
    const spec = parseCitation(raw) || { docId: raw.trim(), rev: null, locator: null }
    const key = specKey(spec)
    let entry = index.get(key)
    if (!entry) {
      const obsolete = /obsolete/i.test(raw)
      const display = stripObsoleteTail(raw.trim())
      entry = {
        n: citations.length + 1,
        key,
        spec,
        display,
        obsolete,
        tooltip: display + (obsolete ? ' (Obsolete)' : ''),
      }
      index.set(key, entry)
      citations.push(entry)
    }
    return entry
  }

  const fenceParts = String(md).split(/(```[\s\S]*?```|~~~[\s\S]*?~~~)/g)
  const text = fenceParts
    .map((part, i) => {
      if (i % 2 === 1) return part // inside a code fence — leave untouched
      const withCites = part.replace(CITE_RE, (_m, inner) => {
        register(inner)
        return '`' + CITE_MARK + inner + '`'
      })
      return withCites
        .split(/(`[^`\n]*`)/g)
        .map((seg, j) => {
          if (j % 2 === 1) return seg // inline code (incl. injected citations)
          return seg.replace(BARE_ID_RE, m => '`' + LINK_MARK + m + '`')
        })
        .join('')
    })
    .join('')

  return { text, citations, index }
}

/** Click handler that can never fail silently. */
function useOpenDoc() {
  const openDoc = useContext(DocLinkContext)
  return spec => {
    try {
      if (!spec) return
      if (openDoc) openDoc(spec)
      else console.warn('[citations] no DocLinkContext provider; cannot open', spec)
    } catch (err) {
      console.error('[citations] failed to open document viewer', err)
    }
  }
}

/** Numbered in-text reference marker, e.g. [1], hyperlink-styled. */
function CiteRef({ inner }) {
  const index = useContext(CiteIndexContext)
  const open = useOpenDoc()
  const spec = parseCitation(inner) || { docId: inner.trim(), rev: null, locator: null }
  const entry = index?.get(specKey(spec))
  const tooltip = entry ? entry.tooltip : inner
  return (
    <button
      type="button"
      className="cite-ref"
      title={tooltip}
      aria-label={`Open source: ${tooltip}`}
      onClick={() => open(entry ? entry.spec : spec)}
    >
      [{entry ? entry.n : '·'}]
    </button>
  )
}

/** Bare doc-ID hyperlink in prose — opens the whole-document view. */
function DocRef({ inner }) {
  const open = useOpenDoc()
  const absentIds = useContext(AbsentIdsContext)
  const spec = parseCitation(inner) || { docId: inner.trim(), rev: null, locator: null }
  const absent = !!absentIds?.has(spec.docId)
  return (
    <button
      type="button"
      className={'doc-link' + (absent ? ' doc-link-absent' : '')}
      title={absent ? 'Cited in the corpus but no file exists' : 'Open document'}
      onClick={() => open(spec)}
    >
      {inner}
    </button>
  )
}

/** Auto-generated numbered source list appended below the answer. */
function SourcesList({ citations }) {
  const open = useOpenDoc()
  if (!citations.length) return null
  return (
    <div className="cite-sources">
      <div className="cite-sources-title">Sources</div>
      {citations.map(c => (
        <div key={c.key} className="cite-source-row">
          <button
            type="button"
            className="cite-source-link"
            title={c.tooltip}
            onClick={() => open(c.spec)}
          >
            <span className="cite-source-num">[{c.n}]</span> {c.display}
          </button>
          {c.obsolete && (
            <span className="cite-source-obsolete">
              <span className="obs-dot" aria-hidden="true" /> Obsolete
            </span>
          )}
        </div>
      ))}
    </div>
  )
}

function Code({ node: _node, className, children, ...props }) {
  const text = String(children)
  if (text.startsWith(CITE_MARK)) return <CiteRef inner={text.slice(1)} />
  if (text.startsWith(LINK_MARK)) return <DocRef inner={text.slice(1)} />
  return (
    <code className={className} {...props}>
      {children}
    </code>
  )
}

const COMPONENTS = {
  code: Code,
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

export default function AnswerMarkdown({ children }) {
  const model = useMemo(() => buildCitationModel(children ?? ''), [children])
  return (
    <div className="markdown">
      <CiteIndexContext.Provider value={model.index}>
        <ReactMarkdown remarkPlugins={[remarkGfm]} components={COMPONENTS}>
          {model.text}
        </ReactMarkdown>
      </CiteIndexContext.Provider>
      <SourcesList citations={model.citations} />
    </div>
  )
}
