/**
 * Honest narration of agent activity, derived entirely from the tool trace.
 *
 * The model's reasoning text is not exposed in the stream (only a signature),
 * and this model emits no interstitial prose alongside tool calls — so we
 * narrate what it actually DID rather than inventing an inner monologue.
 * Arg and payload names mirror src/agent/tools.py + corpus/store.py.
 */

const q = s => `"${String(s)}"`

/** One sentence describing an in-flight tool call. Never throws. */
export function toolPhrase(name, args) {
  const a = args && typeof args === 'object' ? args : {}
  try {
    switch (name) {
      case 'list_documents': {
        const parts = []
        if (a.doc_type) parts.push(`for ${a.doc_type} documents`)
        if (a.title_query) parts.push(`matching ${q(a.title_query)}`)
        if (!parts.length) {
          // No filters at all is the corpus-overview call; other flags stay generic.
          return Object.keys(a).length ? 'Querying the catalog…' : 'Listing the corpus catalog…'
        }
        return `Querying the catalog ${parts.join(' ')}…`
      }
      case 'search_corpus': {
        let s = `Searching the corpus for ${q(a.query ?? '')}`
        if (a.doc_type) s += ` in ${a.doc_type}`
        if (a.mode === 'exact') s += ' (exact match)'
        return s + '…'
      }
      case 'read_passages': {
        let s = `Reading ${a.doc_id ?? 'a document'}`
        if (a.locator) s += ` §${a.locator}`
        if (a.rev) s += ` Rev ${a.rev}`
        return s + '…'
      }
      case 'get_revision_history':
        return `Tracing the revision history of ${a.doc_id ?? 'a document'}…`
      case 'trace_references': {
        const id = String(a.id ?? '')
        if (id.endsWith('-*')) return `Taking a census of ${id.slice(0, -2)} references…`
        return `Following references from ${id || 'a document'}…`
      }
      case 'write_todos':
        return 'Planning the approach…'
      case 'task':
        return 'Delegating a sub-task…'
      default:
        return `Running ${name}…`
    }
  } catch {
    return `Running ${name}…`
  }
}

/** Phrase for the whole turn: pending calls win, else thinking/writing. */
export function narrate(turn) {
  const tools = turn?.tools || []
  const pending = tools.filter(t => !t.done)
  if (pending.length === 1) return toolPhrase(pending[0].name, pending[0].args)
  if (pending.length > 1) {
    const first = toolPhrase(pending[0].name, pending[0].args).replace(/…$/, '')
    return `Doing ${pending.length} things · ${first}…`
  }
  if (turn?.streamedText) return 'Writing the answer…'
  if (tools.length === 0) return 'Thinking…'
  return 'Writing the answer…'
}

const n = v => (Array.isArray(v) ? v.length : typeof v === 'number' ? v : null)

/**
 * One-line summary of a tool result.
 * Returns { text, error } or null when the shape is unknown — never guesses.
 */
export function resultSummary(name, raw) {
  if (typeof raw !== 'string' || !raw.trim()) return null
  let d
  try {
    d = JSON.parse(raw)
  } catch {
    return null // non-JSON payload: say nothing rather than guess
  }
  if (!d || typeof d !== 'object') return null

  if (d.error != null) {
    const msg = typeof d.error === 'string' ? d.error : JSON.stringify(d.error)
    return { text: msg.length > 90 ? msg.slice(0, 87) + '…' : msg, error: true }
  }

  const parts = []
  try {
    switch (name) {
      case 'list_documents': {
        const c = d.counts
        if (!c || typeof c !== 'object') return null
        if (c.physical_files != null) parts.push(`${c.physical_files} documents`)
        if (c.logical_ids != null) parts.push(`${c.logical_ids} logical IDs`)
        if (d.is_exhaustive) parts.push('exhaustive')
        break
      }
      case 'search_corpus': {
        if (d.total == null) return null
        parts.push(`${d.total} passages`)
        if (d.obsolete_hits_hidden) parts.push(`${d.obsolete_hits_hidden} obsolete hidden`)
        break
      }
      case 'read_passages': {
        if (!Array.isArray(d.items)) return null
        parts.push(`${d.items.length} passages`)
        if (d.status === 'obsolete') parts.push('Obsolete')
        if (
          Array.isArray(d.warnings) &&
          d.warnings.some(w => /empty/i.test(String(w)))
        )
          parts.push('EMPTY')
        break
      }
      case 'get_revision_history': {
        if (!Array.isArray(d.files_on_disk)) return null
        parts.push(`${d.files_on_disk.length} revisions on disk`)
        const ghost = n(d.revisions_only_in_history)
        if (ghost) parts.push(`${ghost} only in history`)
        break
      }
      case 'trace_references': {
        if (d.kind === 'referenced_id_census') {
          if (d.distinct_referenced == null) return null
          parts.push(`${d.distinct_referenced} referenced`)
          const wf = n(d.with_file)
          const dg = n(d.dangling)
          if (wf != null) parts.push(`${wf} with files`)
          if (dg != null) parts.push(`${dg} dangling`)
          break
        }
        if (!Array.isArray(d.incoming) && !Array.isArray(d.outgoing)) return null
        parts.push(`${(d.incoming || []).length} incoming`)
        parts.push(`${(d.outgoing || []).length} outgoing`)
        const dang = n(d.dangling)
        if (dang) parts.push(`${dang} dangling`)
        break
      }
      default:
        return null
    }
  } catch {
    return null
  }
  return parts.length ? { text: parts.join(' · '), error: false } : null
}
