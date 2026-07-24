/**
 * jsdom interaction test for citation click wiring.
 * Run: npm run test:dom  (bundles with esbuild, runs under plain node + jsdom)
 *
 * Covers:
 *  1. AnswerMarkdown inside the real DocLinkContext provider: clicking a
 *     citation marker fires the open callback with the parsed
 *     {docId, rev, locator}; repeated citations share a number; bare doc-ID
 *     links and the generated Sources list are clickable too.
 *  2. Full <App/> with mocked fetch (stats + SSE stream): clicking a citation
 *     in a streamed answer OPENS the viewer panel even though the /doc fetch
 *     rejects — the panel must appear and show the error.
 */
import { JSDOM } from 'jsdom'

const dom = new JSDOM('<!doctype html><html><body><div id="root"></div></body></html>', {
  url: 'http://localhost:3000/',
  pretendToBeVisual: true,
})

for (const key of [
  'window',
  'document',
  'HTMLElement',
  'HTMLIFrameElement',
  'Element',
  'Node',
  'Event',
  'MouseEvent',
  'KeyboardEvent',
  'CustomEvent',
  'getComputedStyle',
]) {
  Object.defineProperty(globalThis, key, {
    value: dom.window[key],
    writable: true,
    configurable: true,
  })
}
Object.defineProperty(globalThis, 'navigator', {
  value: dom.window.navigator,
  writable: true,
  configurable: true,
})
const scrollCalls = [] // records elements scrollIntoView was invoked on
dom.window.HTMLElement.prototype.scrollIntoView = function () {
  scrollCalls.push(this)
}
globalThis.IS_REACT_ACT_ENVIRONMENT = true
globalThis.requestAnimationFrame = cb => setTimeout(cb, 0)
globalThis.cancelAnimationFrame = id => clearTimeout(id)

const React = await import('react')
const act = React.act ?? (await import('react-dom/test-utils')).act
const { createRoot } = await import('react-dom/client')
const { default: AnswerMarkdown, DocLinkContext } = await import(
  '../src/components/AnswerMarkdown.jsx'
)

const sleep = ms => new Promise(r => setTimeout(r, ms))
const click = el =>
  el.dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true, cancelable: true }))
const sseResponse = events => {
  const enc = new TextEncoder()
  return {
    ok: true,
    status: 200,
    body: new ReadableStream({
      start(c) {
        for (const event of events)
          c.enqueue(enc.encode(`data: ${JSON.stringify(event)}\n\n`))
        c.close()
      },
    }),
  }
}

/**
 * Fresh per-mount storage: the sidebar's reference sections are collapsed by
 * default, so seed the UI prefs with "Example queries" open for tests that
 * drive the app through those buttons.
 */
const prepStorage = (ui = { examplesOpen: true, corpusOpen: false, railed: false }) => {
  try {
    dom.window.localStorage.clear()
    if (ui) dom.window.localStorage.setItem('medai.ui.v1', JSON.stringify(ui))
  } catch {
    /* storage unavailable */
  }
}

let failures = 0
function check(name, cond, extra = '') {
  console.log(`${cond ? 'PASS' : 'FAIL'} ${name}${cond ? '' : ' ' + extra}`)
  if (!cond) failures++
}

const container = dom.window.document.getElementById('root')

// ---------------------------------------------------------------------------
// Test 1: AnswerMarkdown inside the real provider
// ---------------------------------------------------------------------------
{
  const calls = []
  const md = [
    'Dielectric and leakage tests passed [3P-P01-33 Rev A, s:#1] and were verified',
    '[VVPR-P01-051 Rev C]. The result appears again [3P-P01-33 Rev A, s:#1].',
    'Old rev [DHF-P01-001 Rev B, Obsolete] superseded. See also RSK-P01-013 Rev C.',
  ].join(' ')

  const root = createRoot(container)
  await act(async () => {
    root.render(
      React.createElement(
        DocLinkContext.Provider,
        { value: spec => calls.push(spec) },
        React.createElement(AnswerMarkdown, null, md)
      )
    )
  })

  const refs = [...container.querySelectorAll('.cite-ref')]
  check('four in-text citation markers rendered', refs.length === 4, `got ${refs.length}`)
  check(
    'markers are numbered [1] [2] [1] [3] (dedupe by doc+rev+locator)',
    refs.map(r => r.textContent).join(' ') === '[1] [2] [1] [3]',
    `got "${refs.map(r => r.textContent).join(' ')}"`
  )
  check(
    'tooltip carries full citation text',
    refs[0]?.title === '3P-P01-33 Rev A, s:#1',
    `got "${refs[0]?.title}"`
  )
  check(
    'obsolete tooltip gets (Obsolete) suffix',
    refs[3]?.title === 'DHF-P01-001 Rev B (Obsolete)',
    `got "${refs[3]?.title}"`
  )

  await act(async () => click(refs[0]))
  check(
    'clicking marker fires callback with parsed spec',
    calls.length === 1 &&
      calls[0].docId === '3P-P01-33' &&
      calls[0].rev === 'A' &&
      calls[0].locator === 's:#1',
    JSON.stringify(calls)
  )

  const bare = container.querySelector('.doc-link')
  check('bare doc-ID link rendered', !!bare && bare.textContent === 'RSK-P01-013 Rev C')
  await act(async () => click(bare))
  check(
    'clicking bare doc-ID opens without locator',
    calls.length === 2 &&
      calls[1].docId === 'RSK-P01-013' &&
      calls[1].rev === 'C' &&
      calls[1].locator === null,
    JSON.stringify(calls[1])
  )

  const sources = [...container.querySelectorAll('.cite-source-link')]
  check('generated Sources list has 3 unique entries', sources.length === 3, `got ${sources.length}`)
  check(
    'sources list shows obsolete tag',
    container.querySelectorAll('.cite-source-obsolete').length === 1
  )
  await act(async () => click(sources[1]))
  check(
    'clicking a Sources entry opens at its locator',
    calls.length === 3 && calls[2].docId === 'VVPR-P01-051' && calls[2].rev === 'C',
    JSON.stringify(calls[2])
  )

  await act(async () => root.unmount())
}

// ---------------------------------------------------------------------------
// Test 2: full App — citation click must open the viewer even when /doc fails
// ---------------------------------------------------------------------------
{
  const FINAL_MD =
    'The dielectric and leakage tests passed [3P-P01-33 Rev A, s:#1].'
  // Full tool output (JSON, > 400 chars so it exceeds the old preview limit).
  const toolOutputObj = {
    rows: Array.from({ length: 40 }, (_, i) => ({ row: i, text: `electrical leakage test row ${i}` })),
  }
  const TOOL_OUTPUT = JSON.stringify(toolOutputObj)
  const sse = events => {
    const enc = new TextEncoder()
    return {
      ok: true,
      status: 200,
      body: new ReadableStream({
        start(c) {
          for (const e of events) c.enqueue(enc.encode(`data: ${JSON.stringify(e)}\n\n`))
          c.close()
        },
      }),
    }
  }
  const docCalls = []
  globalThis.fetch = (url, opts = {}) => {
    url = String(url)
    if (url.endsWith('/stats')) {
      return Promise.resolve({
        ok: true,
        json: async () => ({
          corpus_version: 'mfst-test',
          total_files: 189,
          per_type: { VVPR: { physical_files: 93 } },
          empty_files: 24,
          obsolete_files: 30,
          dangling_doc_ids: 2,
        }),
      })
    }
    if (url.includes('/chat/stream')) {
      return Promise.resolve(
        sse([
          { type: 'status', state: 'thinking' },
          { type: 'tool_call', name: 'read_document', args: { doc_id: '3P-P01-33', rev: 'A' } },
          {
            type: 'tool_result',
            name: 'read_document',
            content: TOOL_OUTPUT,
            truncated: true,
            preview: TOOL_OUTPUT.slice(0, 400),
          },
          { type: 'tool_call', name: 'list_documents', args: { doc_type: 'ECR' } },
          // Backwards-compat: old-style event with preview only, no content.
          { type: 'tool_result', name: 'list_documents', preview: 'ECR-P01-021, ECR-P01-022' },
          { type: 'status', state: 'writing' },
          { type: 'final', content: FINAL_MD },
          { type: 'done' },
        ])
      )
    }
    if (url.includes('/doc/')) {
      docCalls.push(url)
      return Promise.reject(new TypeError('Failed to fetch'))
    }
    return Promise.reject(new Error('unexpected fetch ' + url))
  }
  dom.window.fetch = globalThis.fetch

  const { default: App } = await import('../src/App.jsx')
  prepStorage()
  const root = createRoot(container)
  await act(async () => {
    root.render(React.createElement(App))
  })
  await act(async () => {
    await sleep(10)
  })

  const example = container.querySelector('.example-btn')
  check('example query button rendered', !!example)
  await act(async () => {
    click(example)
    await sleep(30)
  })

  const marker = container.querySelector('.cite-ref')
  check('streamed answer contains citation marker', !!marker)
  await act(async () => {
    click(marker)
    await sleep(30)
  })

  const viewer = container.querySelector('.viewer')
  check('viewer panel OPENED after click', !!viewer)
  check('viewer requested /doc markdown', docCalls.length >= 1, JSON.stringify(docCalls))
  check(
    'viewer requested markdown endpoint with cited rev + locator',
    !!docCalls[0] &&
      docCalls[0].includes('/doc/3P-P01-33/markdown') &&
      docCalls[0].includes('rev=A') &&
      docCalls[0].includes(encodeURIComponent('s:#1')),
    docCalls[0] || ''
  )
  check(
    'viewer shows the fetch error (never "no reaction")',
    !!viewer && viewer.textContent.includes('Could not load document'),
    viewer ? viewer.textContent.slice(0, 200) : 'no viewer'
  )
  check(
    'viewer header shows doc id',
    !!viewer && viewer.textContent.includes('3P-P01-33')
  )

  // --- Agent activity panel: foldable panel + full tool input/output ---
  const summary = container.querySelector('.activity-header')
  check(
    'panel header shows label and tool call count',
    !!summary && summary.textContent.includes('Agent activity') &&
      summary.textContent.includes('2 tool calls'),
    summary ? summary.textContent : 'no header'
  )
  check(
    'panel AUTO-COLLAPSED after final answer',
    !container.querySelector('.activity-detail') && summary.getAttribute('aria-expanded') === 'false'
  )
  await act(async () => click(summary))
  check(
    'clicking header expands the timeline',
    !!container.querySelector('.activity-detail') &&
      summary.getAttribute('aria-expanded') === 'true'
  )
  check('expanded timeline is inside a capped scroll area', !!container.querySelector('.activity-scroll'))

  const heads = [...container.querySelectorAll('.tool-head')]
  check('timeline shows both tool entries', heads.length === 2, `got ${heads.length}`)
  check(
    'collapsed entries are signature-only (no IO blocks yet)',
    container.querySelectorAll('.tool-block-body').length === 0
  )

  await act(async () => click(heads[0]))
  const blocks = [...container.querySelectorAll('.tool-block')]
  check('expanded entry shows Input and Output blocks', blocks.length === 2, `got ${blocks.length}`)

  const inputBody = blocks[0]?.querySelector('.tool-block-body')
  check(
    'Input block pretty-prints args JSON',
    !!inputBody && inputBody.textContent.includes('"doc_id": "3P-P01-33"'),
    inputBody ? inputBody.textContent.slice(0, 80) : ''
  )

  const outputBody = blocks[1]?.querySelector('.tool-block-body')
  check(
    'Output block renders FULL content (beyond 400-char preview)',
    !!outputBody && outputBody.textContent.includes('electrical leakage test row 39'),
    outputBody ? `len=${outputBody.textContent.length}` : ''
  )
  check(
    'Output block pretty-prints parsed JSON (2-space indent)',
    !!outputBody && outputBody.textContent.includes('  "rows": [')
  )
  check(
    'truncated footer shown',
    !!outputBody && outputBody.textContent.includes('… (truncated at 50k chars)')
  )
  check(
    'Output body is the scrollable container class',
    !!outputBody && outputBody.className === 'tool-block-body'
  )
  check('Copy buttons present on both blocks', container.querySelectorAll('.copy-btn').length === 2)

  // Backwards-compat: entry whose result only had `preview`.
  await act(async () => click(heads[1]))
  const allBodies = [...container.querySelectorAll('.tool-block-body')]
  const previewBody = allBodies[allBodies.length - 1]
  check(
    'preview-only event falls back to preview text',
    !!previewBody && previewBody.textContent.includes('ECR-P01-021, ECR-P01-022'),
    previewBody ? previewBody.textContent.slice(0, 80) : ''
  )
  check(
    'preview-only entry has no truncated footer',
    !!previewBody && !previewBody.textContent.includes('truncated')
  )

  // Header toggle collapses the whole panel again (entries disappear).
  await act(async () => click(container.querySelector('.activity-header')))
  check(
    'header toggle collapses the entire timeline',
    !container.querySelector('.activity-detail') &&
      container.querySelectorAll('.tool-head').length === 0
  )

  await act(async () => root.unmount())
}

// ---------------------------------------------------------------------------
// Test 2b: streaming default = expanded; manual expand survives the `final`
// event (auto-collapse must not override an explicit user choice).
// ---------------------------------------------------------------------------
{
  const enc = new TextEncoder()
  let pushEvent, closeStream
  globalThis.fetch = url => {
    url = String(url)
    if (url.endsWith('/stats')) return Promise.resolve({ ok: true, json: async () => ({ per_type: {} }) })
    if (url.includes('/chat/stream')) {
      return Promise.resolve({
        ok: true,
        status: 200,
        body: new ReadableStream({
          start(c) {
            pushEvent = e => c.enqueue(enc.encode(`data: ${JSON.stringify(e)}\n\n`))
            closeStream = () => c.close()
          },
        }),
      })
    }
    return Promise.reject(new Error('unexpected ' + url))
  }
  dom.window.fetch = globalThis.fetch

  const { default: App } = await import('../src/App.jsx')
  prepStorage()
  const root = createRoot(container)
  await act(async () => {
    root.render(React.createElement(App))
  })
  await act(async () => {
    await sleep(10)
  })
  await act(async () => {
    click(container.querySelector('.example-btn'))
    await sleep(20)
  })
  await act(async () => {
    pushEvent({ type: 'tool_call', name: 'list_documents', args: { doc_type: 'ECR' } })
    pushEvent({ type: 'tool_result', name: 'list_documents', content: '["ECR-P01-021"]' })
    await sleep(20)
  })

  check(
    'panel is EXPANDED by default while streaming',
    !!container.querySelector('.activity-detail') &&
      container.querySelector('.activity-header').getAttribute('aria-expanded') === 'true'
  )
  check('live status line shown while streaming', !!container.querySelector('.activity-status'))

  // User explicitly expands (toggle off then on) -> explicit true must stick.
  await act(async () => click(container.querySelector('.activity-header')))
  check('manual collapse while streaming works', !container.querySelector('.activity-detail'))
  await act(async () => click(container.querySelector('.activity-header')))
  check('manual re-expand while streaming works', !!container.querySelector('.activity-detail'))

  await act(async () => {
    pushEvent({ type: 'final', content: 'Answer body with no citations.' })
    pushEvent({ type: 'done' })
    closeStream()
    await sleep(40)
  })

  check(
    'MANUAL expand survives the final event (no auto-collapse override)',
    !!container.querySelector('.activity-detail') &&
      container.querySelector('.activity-header').getAttribute('aria-expanded') === 'true'
  )
  check('answer rendered alongside expanded panel', container.textContent.includes('Answer body with no citations.'))
  check('status line removed once streaming ends', !container.querySelector('.activity-status'))

  await act(async () => root.unmount())
}

// ---------------------------------------------------------------------------
// Test 3: DocViewer whole-document markdown view — metadata header, table_row
// anchor highlight, text-anchor fallback, truncated notice.
// ---------------------------------------------------------------------------
{
  const { default: DocViewer } = await import('../src/components/DocViewer.jsx')

  const DOC_MD = [
    '# MX1 Risk Assessment',
    '',
    'Intro paragraph with ZETA-FALLBACK-TARGET marker text for fallback search.',
    '',
    '| H1 | H2 |',
    '|---|---|',
    '| a1 | a2 |',
    '| b1 | b2 |',
    '',
    '## Results',
    '',
    '| C1 | C2 |',
    '|---|---|',
    '| r0c1 | r0c2 |',
    '| r1c1 | leakage current limit 100 uA |',
    '| r2c1 | r2c2 |',
  ].join('\n')

  const basePayload = {
    doc_id: 'RSK-P01-010',
    rev: 'E',
    title: 'MX1 Risk Assessment',
    status: 'obsolete',
    signed: true,
    word_count: 12345,
    flattened_workbook: false,
    source_file: 'RSK-P01-010 - MX1 Risk Assessment_E-Obsolete.docx',
    converted_dir: 'RSK-P01-010@E',
    resolution: { state: 'ambiguous', basis: 'filename-suffix', candidates: ['G', 'F', 'E'] },
    warnings: ['rev E is marked Obsolete in the filename'],
    markdown: DOC_MD,
    truncated: true,
    locator: 't:2:r:2',
    corpus_version: 'mfst-test',
  }
  let payload = {
    ...basePayload,
    anchor: { kind: 'table_row', table_ordinal: 2, kept_row_ordinal: 2, text: 'r1c1 | leakage' },
  }
  globalThis.fetch = () => Promise.resolve({ ok: true, json: async () => payload })

  const spec = { docId: 'RSK-P01-010', rev: 'E', locator: 't:2:r:2' }
  const root = createRoot(container)
  await act(async () => {
    root.render(React.createElement(DocViewer, { spec, onClose: () => {} }))
  })
  await act(async () => {
    await sleep(150) // fetch + docReady + 50ms anchor pass
  })

  const viewer = container.querySelector('.viewer')
  check('metadata: source_file path line renders', viewer.textContent.includes('RSK-P01-010 - MX1 Risk Assessment_E-Obsolete.docx'))
  check(
    'metadata: converted path line renders',
    viewer.textContent.includes('medAIdata/converted_md/RSK-P01-010@E/document.md')
  )
  check('metadata: copy buttons on both paths', container.querySelectorAll('.icon-copy').length === 2)
  check('metadata: obsolete rev chip', !!container.querySelector('.rev-chip-obsolete'))
  check(
    'metadata: status/signed/word_count line',
    viewer.textContent.includes('obsolete · signed · 12,345 words')
  )
  check(
    'metadata: resolution line',
    viewer.textContent.includes('ambiguous — filename-suffix — candidates G/F/E')
  )
  check('warnings banner renders', viewer.textContent.includes('rev E is marked Obsolete'))
  check(
    'truncated sticky notice renders',
    viewer.textContent.includes('Document truncated at 800k chars')
  )

  const tables = container.querySelectorAll('.viewer-markdown table')
  check('whole document rendered (2 markdown tables)', tables.length === 2, `got ${tables.length}`)
  const hl = container.querySelector('.doc-hl')
  check('anchor highlighted an element', !!hl)
  check(
    'table_row anchor highlights 2nd table tbody row 1 (kept_row_ordinal 2)',
    !!hl && hl.tagName === 'TR' && hl.textContent.includes('r1c1') &&
      hl.textContent.includes('leakage current limit 100 uA'),
    hl ? `${hl.tagName}: ${hl.textContent.slice(0, 60)}` : 'none'
  )
  check(
    'highlighted row is in the SECOND table',
    !!hl && tables[1] && tables[1].contains(hl)
  )
  await act(async () => root.unmount())

  // --- text-anchor fallback: bad table ordinal falls back to anchor.text search ---
  payload = {
    ...basePayload,
    truncated: false,
    anchor: { kind: 'table_row', table_ordinal: 99, kept_row_ordinal: 5, text: 'ZETA-FALLBACK-TARGET marker text' },
  }
  const root2 = createRoot(container)
  await act(async () => {
    root2.render(React.createElement(DocViewer, { spec, onClose: () => {} }))
  })
  await act(async () => {
    await sleep(150)
  })
  const hl2 = container.querySelector('.doc-hl')
  check(
    'bad ordinal falls back to text search (paragraph highlighted)',
    !!hl2 && hl2.tagName === 'P' && hl2.textContent.includes('ZETA-FALLBACK-TARGET'),
    hl2 ? `${hl2.tagName}: ${hl2.textContent.slice(0, 60)}` : 'none'
  )
  check('no truncated notice when truncated=false', !container.querySelector('.viewer-truncated-note'))
  await act(async () => root2.unmount())

  // --- text anchor kind ---
  payload = {
    ...basePayload,
    truncated: false,
    anchor: { kind: 'heading', text: 'Results' },
  }
  const root3 = createRoot(container)
  await act(async () => {
    root3.render(React.createElement(DocViewer, { spec: { docId: 'RSK-P01-010', rev: 'E', locator: 's:Results' }, onClose: () => {} }))
  })
  await act(async () => {
    await sleep(150)
  })
  const hl3 = container.querySelector('.doc-hl')
  check(
    'heading anchor highlights the heading',
    !!hl3 && hl3.tagName === 'H2' && hl3.textContent === 'Results',
    hl3 ? `${hl3.tagName}: ${hl3.textContent}` : 'none'
  )
  await act(async () => root3.unmount())
}

// ---------------------------------------------------------------------------
// Test 4: windowed giant-doc response — banner + paging + anchor highlight
// applies after markdown mount (no race), chars-window has no paging buttons.
// ---------------------------------------------------------------------------
{
  const { default: DocViewer } = await import('../src/components/DocViewer.jsx')

  const windowMd = (start, end) =>
    [
      `### Verification data — table 26, rows ${start}–${end} of 784 (windowed)`,
      '',
      '| Row | Result |',
      '|---|---|',
      ...Array.from({ length: 8 }, (_, i) => `| ${start + i} | pass |`),
      '| 660 | ROW-660-MARKER leakage pass |',
    ].join('\n')

  const payloadFor = start => ({
    doc_id: 'VVAM-P01-004',
    rev: 'D',
    title: 'Verification Activity Matrix',
    status: 'active',
    source_file: 'VVAM-P01-004_D.docx',
    converted_dir: 'VVAM-P01-004@D',
    warnings: [],
    windowed: true,
    window: { table: 26, start, end: start + 60, total: 784 },
    markdown: windowMd(start, start + 60),
    anchor: { kind: 'text', text: 'ROW-660-MARKER leakage pass' },
  })

  const urls = []
  globalThis.fetch = url => {
    url = String(url)
    urls.push(url)
    const m = url.match(/window_start=(\d+)/)
    return Promise.resolve({ ok: true, json: async () => payloadFor(m ? Number(m[1]) : 630) })
  }

  const root = createRoot(container)
  await act(async () => {
    root.render(
      React.createElement(DocViewer, {
        spec: { docId: 'VVAM-P01-004', rev: 'D', locator: 't:26:r:660-669' },
        onClose: () => {},
      })
    )
  })
  await act(async () => {
    await sleep(120)
  })

  const bar = container.querySelector('.viewer-window-bar')
  check('windowed banner renders', !!bar)
  check(
    'banner shows rows/total/table',
    !!bar && bar.textContent.includes('Windowed view — rows 630–690 of 784 (table 26)'),
    bar ? bar.textContent : ''
  )
  const btns = [...container.querySelectorAll('.window-btn')]
  check(
    'Earlier/Later paging buttons render',
    btns.length === 2 &&
      btns[0].textContent.includes('Earlier rows') &&
      btns[1].textContent.includes('Later rows')
  )

  const hl = container.querySelector('.doc-hl')
  check(
    'anchor row highlighted after markdown mount',
    !!hl && hl.tagName === 'TR' && hl.textContent.includes('ROW-660-MARKER'),
    hl ? `${hl.tagName}: ${hl.textContent.slice(0, 50)}` : 'none'
  )
  check('highlighted row was scrolled into view', !!hl && scrollCalls.includes(hl))
  check(
    'windowed doc rendered as normal markdown (no defer spinner)',
    !!container.querySelector('.viewer-markdown table')
  )

  await act(async () => click(btns[1])) // Later rows →
  await act(async () => {
    await sleep(60)
  })
  check(
    'Later rows refetches with window_start=<end>',
    urls.some(u => u.includes('window_start=690')),
    JSON.stringify(urls)
  )
  const bar2 = container.querySelector('.viewer-window-bar')
  check(
    'banner updates to the new window',
    !!bar2 && bar2.textContent.includes('rows 690–750 of 784'),
    bar2 ? bar2.textContent : ''
  )
  await act(async () => root.unmount())

  // chars-windowed (text docs): render only, no paging buttons
  globalThis.fetch = () =>
    Promise.resolve({
      ok: true,
      json: async () => ({
        doc_id: 'PLN-P01-001',
        rev: 'A',
        title: 'Plan',
        windowed: true,
        window: { chars: true },
        markdown: '# Plan\n\nSome prose body.',
        anchor: null,
      }),
    })
  const root2 = createRoot(container)
  await act(async () => {
    root2.render(
      React.createElement(DocViewer, {
        spec: { docId: 'PLN-P01-001', rev: 'A', locator: null },
        onClose: () => {},
      })
    )
  })
  await act(async () => {
    await sleep(60)
  })
  check(
    'chars-window shows slim banner without paging buttons',
    !!container.querySelector('.viewer-window-bar') &&
      container.querySelectorAll('.window-btn').length === 0
  )
  check(
    'chars-window body renders',
    !!container.querySelector('.viewer-markdown') &&
      container.querySelector('.viewer-markdown').textContent.includes('Some prose body.')
  )
  await act(async () => root2.unmount())
}

// ---------------------------------------------------------------------------
// Test 5: protocol correlation — reverse-order results for two same-name calls
// must remain attached to their call_id, never to the first pending name.
// ---------------------------------------------------------------------------
{
  globalThis.fetch = (url, opts = {}) => {
    url = String(url)
    if (url.endsWith('/stats'))
      return Promise.resolve({ ok: true, json: async () => ({ per_type: {} }) })
    if (url.includes('/chat/stream'))
      return Promise.resolve(
        sseResponse([
          { type: 'tool_call', call_id: 'call-a', name: 'search_corpus', args: { query: 'alpha' } },
          { type: 'tool_call', call_id: 'call-b', name: 'search_corpus', args: { query: 'beta' } },
          { type: 'tool_result', call_id: 'call-b', name: 'search_corpus', content: 'BETA-RESULT' },
          { type: 'tool_result', call_id: 'call-a', name: 'search_corpus', content: 'ALPHA-RESULT' },
          { type: 'final', content: 'Compared.' },
          { type: 'done' },
        ])
      )
    return Promise.reject(new Error('unexpected ' + url + JSON.stringify(opts)))
  }
  dom.window.fetch = globalThis.fetch

  const { default: App } = await import('../src/App.jsx')
  prepStorage()
  const root = createRoot(container)
  await act(async () => root.render(React.createElement(App)))
  await act(async () => {
    await sleep(10)
    click(container.querySelector('.example-btn'))
    await sleep(40)
  })
  await act(async () => click(container.querySelector('.activity-header')))
  const entries = [...container.querySelectorAll('.tool-entry')]
  await act(async () => click(entries[0].querySelector('.tool-head')))
  await act(async () => click(entries[1].querySelector('.tool-head')))
  check(
    'call_id keeps reverse-order same-name result A with input A',
    entries[0].textContent.includes('query="alpha"') && entries[0].textContent.includes('ALPHA-RESULT'),
    entries[0].textContent
  )
  check(
    'call_id keeps reverse-order same-name result B with input B',
    entries[1].textContent.includes('query="beta"') && entries[1].textContent.includes('BETA-RESULT'),
    entries[1].textContent
  )
  await act(async () => root.unmount())
}

// ---------------------------------------------------------------------------
// Test 6: the browser owns session state and must resend completed history on
// every turn, including the previous assistant answer.
// ---------------------------------------------------------------------------
{
  const requests = []
  globalThis.fetch = (url, opts = {}) => {
    url = String(url)
    if (url.endsWith('/stats'))
      return Promise.resolve({ ok: true, json: async () => ({ per_type: {} }) })
    if (url.includes('/chat/stream')) {
      requests.push(JSON.parse(opts.body))
      const n = requests.length
      return Promise.resolve(
        sseResponse([
          { type: 'final', content: `ANSWER-${n}` },
          { type: 'done' },
        ])
      )
    }
    return Promise.reject(new Error('unexpected ' + url))
  }
  dom.window.fetch = globalThis.fetch

  const { default: App } = await import('../src/App.jsx')
  prepStorage()
  const root = createRoot(container)
  await act(async () => root.render(React.createElement(App)))
  await act(async () => {
    await sleep(10)
    click(container.querySelectorAll('.example-btn')[0])
    await sleep(30)
  })
  // Separate React acts so the second handler closes over committed turn state.
  await act(async () => {
    click(container.querySelectorAll('.example-btn')[1])
    await sleep(30)
  })
  check('two user turns issue two stream requests', requests.length === 2, JSON.stringify(requests))
  check(
    'second request resends exact user/assistant/user history',
    requests[1]?.messages?.length === 3 &&
      requests[1].messages[0].role === 'user' &&
      requests[1].messages[1].role === 'assistant' &&
      requests[1].messages[1].content === 'ANSWER-1' &&
      requests[1].messages[2].role === 'user',
    JSON.stringify(requests[1])
  )
  await act(async () => root.unmount())
}

// ---------------------------------------------------------------------------
// Test 7: explicit SSE error and unexpected EOF are visible; neither silently
// becomes an empty assistant turn or invokes the non-stream endpoint.
// ---------------------------------------------------------------------------
{
  let nonstreamCalls = 0
  globalThis.fetch = url => {
    url = String(url)
    if (url.endsWith('/stats'))
      return Promise.resolve({ ok: true, json: async () => ({ per_type: {} }) })
    if (url.includes('/chat/stream'))
      return Promise.resolve(
        sseResponse([
          { type: 'error', message: 'Safe structured failure.' },
          { type: 'done' },
        ])
      )
    if (url.endsWith('/chat')) {
      nonstreamCalls++
      return Promise.resolve({ ok: true, json: async () => ({ reply: 'wrong fallback' }) })
    }
    return Promise.reject(new Error('unexpected ' + url))
  }
  dom.window.fetch = globalThis.fetch
  const { default: App } = await import('../src/App.jsx')
  prepStorage()
  const root = createRoot(container)
  await act(async () => root.render(React.createElement(App)))
  await act(async () => {
    await sleep(10)
    click(container.querySelector('.example-btn'))
    await sleep(30)
  })
  check(
    'SSE error renders an accessible alert',
    container.querySelector('[role="alert"]')?.textContent.includes('Safe structured failure.')
  )
  check('SSE error never triggers non-stream fallback', nonstreamCalls === 0)
  await act(async () => root.unmount())

  globalThis.fetch = url => {
    url = String(url)
    if (url.endsWith('/stats'))
      return Promise.resolve({ ok: true, json: async () => ({ per_type: {} }) })
    if (url.includes('/chat/stream'))
      return Promise.resolve(sseResponse([{ type: 'status', state: 'thinking' }]))
    return Promise.reject(new Error('unexpected fallback ' + url))
  }
  dom.window.fetch = globalThis.fetch
  prepStorage()
  const root2 = createRoot(container)
  await act(async () => root2.render(React.createElement(App)))
  await act(async () => {
    await sleep(10)
    click(container.querySelector('.example-btn'))
    await sleep(30)
  })
  check(
    'stream ending without final/error is surfaced',
    container.querySelector('[role="alert"]')?.textContent.includes('Stream ended unexpectedly.')
  )
  await act(async () => root2.unmount())
}

// ---------------------------------------------------------------------------
// Test 8: compatibility fallback is limited to an unreachable/absent stream;
// HTTP policy/provider failures must not cause a duplicate non-stream run.
// ---------------------------------------------------------------------------
{
  const calls = []
  globalThis.fetch = (url, opts = {}) => {
    url = String(url)
    calls.push(url)
    if (url.endsWith('/stats'))
      return Promise.resolve({ ok: true, json: async () => ({ per_type: {} }) })
    if (url.includes('/chat/stream')) return Promise.reject(new TypeError('network unavailable'))
    if (url.endsWith('/chat'))
      return Promise.resolve({ ok: true, json: async () => ({ reply: 'FALLBACK-ANSWER' }) })
    return Promise.reject(new Error('unexpected ' + url + JSON.stringify(opts)))
  }
  dom.window.fetch = globalThis.fetch
  const { default: App } = await import('../src/App.jsx')
  prepStorage()
  const root = createRoot(container)
  await act(async () => root.render(React.createElement(App)))
  await act(async () => {
    await sleep(10)
    click(container.querySelector('.example-btn'))
    await sleep(30)
  })
  check('network-unreachable stream falls back exactly once', calls.filter(x => x.endsWith('/chat')).length === 1)
  check('fallback answer renders', container.textContent.includes('FALLBACK-ANSWER'))
  await act(async () => root.unmount())

  let forbiddenFallbacks = 0
  globalThis.fetch = url => {
    url = String(url)
    if (url.endsWith('/stats'))
      return Promise.resolve({ ok: true, json: async () => ({ per_type: {} }) })
    if (url.includes('/chat/stream'))
      return Promise.resolve({ ok: false, status: 429, body: null })
    if (url.endsWith('/chat')) {
      forbiddenFallbacks++
      return Promise.resolve({ ok: true, json: async () => ({ reply: 'duplicate' }) })
    }
    return Promise.reject(new Error('unexpected ' + url))
  }
  dom.window.fetch = globalThis.fetch
  prepStorage()
  const root2 = createRoot(container)
  await act(async () => root2.render(React.createElement(App)))
  await act(async () => {
    await sleep(10)
    click(container.querySelector('.example-btn'))
    await sleep(30)
  })
  check('HTTP 429 never triggers a duplicate fallback run', forbiddenFallbacks === 0)
  check('HTTP 429 is visible to the user', container.querySelector('[role="alert"]')?.textContent.includes('HTTP 429'))
  await act(async () => root2.unmount())
}

// ---------------------------------------------------------------------------
// Test 9: Stop aborts the active request, renders a stopped state, and does not
// invoke fallback. This is the client-side cancellation contract.
// ---------------------------------------------------------------------------
{
  let fallbackCalls = 0
  globalThis.fetch = (url, opts = {}) => {
    url = String(url)
    if (url.endsWith('/stats'))
      return Promise.resolve({ ok: true, json: async () => ({ per_type: {} }) })
    if (url.includes('/chat/stream'))
      return new Promise((resolve, reject) => {
        opts.signal.addEventListener('abort', () =>
          reject(new dom.window.DOMException('aborted', 'AbortError'))
        )
      })
    if (url.endsWith('/chat')) {
      fallbackCalls++
      return Promise.reject(new Error('must not fallback'))
    }
    return Promise.reject(new Error('unexpected ' + url))
  }
  dom.window.fetch = globalThis.fetch
  const { default: App } = await import('../src/App.jsx')
  prepStorage()
  const root = createRoot(container)
  await act(async () => root.render(React.createElement(App)))
  await act(async () => {
    await sleep(10)
    click(container.querySelector('.example-btn'))
    await sleep(10)
  })
  check('Stop button appears during the active request', !!container.querySelector('.btn-stop'))
  await act(async () => {
    click(container.querySelector('.btn-stop'))
    await sleep(30)
  })
  check('abort renders Generation stopped state', container.textContent.includes('Generation stopped.'))
  check('abort never triggers compatibility fallback', fallbackCalls === 0)
  check('Stop button disappears after abort', !container.querySelector('.btn-stop'))
  await act(async () => root.unmount())
}

// ---------------------------------------------------------------------------
// Test 10: conversation sessions — new chat, switching, delete/undo, and
// persistence across a simulated reload. Sessions are purely client-side.
// ---------------------------------------------------------------------------
{
  const answers = []
  globalThis.fetch = (url, opts = {}) => {
    url = String(url)
    if (url.endsWith('/stats'))
      return Promise.resolve({ ok: true, json: async () => ({ per_type: {}, total_files: 189, corpus_version: 'mfst-test' }) })
    if (url.includes('/chat/stream')) {
      const body = JSON.parse(opts.body)
      const answer = `REPLY-${body.messages[body.messages.length - 1].content.slice(0, 12)}`
      answers.push(answer)
      return Promise.resolve(sseResponse([{ type: 'final', content: answer }, { type: 'done' }]))
    }
    return Promise.reject(new Error('unexpected ' + url))
  }
  dom.window.fetch = globalThis.fetch

  const { default: App } = await import('../src/App.jsx')
  prepStorage()
  const root = createRoot(container)
  await act(async () => root.render(React.createElement(App)))
  await act(async () => {
    await sleep(10)
  })

  const examples = () => [...container.querySelectorAll('.example-btn')]
  const rows = () => [...container.querySelectorAll('.conv-row')]

  // First conversation
  await act(async () => {
    click(examples()[0])
    await sleep(30)
  })
  const firstText = container.querySelector('.chat-inner').textContent
  check('first session shows its answer', firstText.includes('REPLY-'), firstText.slice(0, 80))
  check('conversation row titled from first user message', rows().length === 1 &&
    rows()[0].textContent.includes('Find the Bill of Materials'), rows()[0]?.textContent)

  // New chat -> empty session, becomes active, old one kept
  await act(async () => {
    click(container.querySelector('.new-chat-btn'))
    await sleep(20)
  })
  check('new chat creates a second conversation', rows().length === 2, `rows=${rows().length}`)
  check('new chat starts empty', !!container.querySelector('.empty-state'))
  await act(async () => {
    click(examples()[1])
    await sleep(30)
  })
  check(
    'second session has its own answer',
    container.querySelector('.chat-inner').textContent.includes('REPLY-Where is the'),
    container.querySelector('.chat-inner').textContent.slice(0, 100)
  )

  // Switch back to the first conversation
  const firstRow = rows().find(r => r.textContent.includes('Find the Bill of Materials'))
  await act(async () => {
    click(firstRow.querySelector('.conv-main'))
    await sleep(20)
  })
  check(
    'switching restores the first session messages',
    container.querySelector('.chat-inner').textContent.includes('Find the Bill of Materials') &&
      !container.querySelector('.chat-inner').textContent.includes('Where is the 510'),
    container.querySelector('.chat-inner').textContent.slice(0, 120)
  )
  check(
    'active row is marked',
    container.querySelector('.conv-row-active')?.textContent.includes('Find the Bill of Materials')
  )

  // Delete the active conversation -> re-targets to the remaining one
  const activeRow = container.querySelector('.conv-row-active')
  await act(async () => click(activeRow.querySelector('.conv-menu-btn')))
  await act(async () => {
    click([...activeRow.querySelectorAll('.conv-menu button')].find(b => b.textContent === 'Delete'))
    await sleep(20)
  })
  check('delete removes the row', rows().length === 1, `rows=${rows().length}`)
  check(
    'delete re-targets to the remaining conversation',
    container.querySelector('.conv-row-active')?.textContent.includes('Where is the 510'),
    container.querySelector('.conv-row-active')?.textContent
  )
  check('undo affordance offered', !!container.querySelector('.undo-row'))

  await act(async () => {
    click(container.querySelector('.undo-row button'))
    await sleep(20)
  })
  check('undo restores the deleted conversation', rows().length === 2, `rows=${rows().length}`)

  // Rename
  const target = rows().find(r => r.textContent.includes('Find the Bill of Materials'))
  await act(async () => click(target.querySelector('.conv-menu-btn')))
  await act(async () => {
    click([...target.querySelectorAll('.conv-menu button')].find(b => b.textContent === 'Rename'))
  })
  const nameInput = container.querySelector('.conv-rename')
  check('rename shows an inline input', !!nameInput)
  await act(async () => {
    // React tracks the value node, so set through the native setter.
    const setValue = Object.getOwnPropertyDescriptor(
      dom.window.HTMLInputElement.prototype,
      'value'
    ).set
    setValue.call(nameInput, 'BOM investigation')
    nameInput.dispatchEvent(new dom.window.Event('input', { bubbles: true }))
    nameInput.dispatchEvent(
      new dom.window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true })
    )
    await sleep(20)
  })
  check(
    'rename commits on Enter',
    rows().some(r => r.textContent.includes('BOM investigation')),
    rows().map(r => r.textContent).join(' | ')
  )

  // Let the debounced save flush, then simulate a reload by re-mounting.
  await act(async () => {
    await sleep(500)
  })
  await act(async () => root.unmount())

  const root2 = createRoot(container)
  await act(async () => root2.render(React.createElement(App)))
  await act(async () => {
    await sleep(20)
  })
  check(
    'sessions survive a simulated reload',
    [...container.querySelectorAll('.conv-row')].length === 2,
    `rows=${[...container.querySelectorAll('.conv-row')].length}`
  )
  check(
    'renamed title persisted',
    container.textContent.includes('BOM investigation')
  )
  check(
    'restored session still renders its messages',
    container.querySelector('.chat-inner').textContent.includes('REPLY-')
  )
  await act(async () => root2.unmount())

  // Quota failure on write must never throw into the UI.
  const realSet = dom.window.localStorage.setItem.bind(dom.window.localStorage)
  dom.window.localStorage.setItem = () => {
    const err = new Error('quota')
    err.name = 'QuotaExceededError'
    throw err
  }
  let threw = null
  try {
    const root3 = createRoot(container)
    await act(async () => root3.render(React.createElement(App)))
    await act(async () => {
      click(container.querySelector('.new-chat-btn'))
      await sleep(500) // let the debounced save attempt run
    })
    check('app still usable when storage quota fails', !!container.querySelector('.new-chat-btn'))
    await act(async () => root3.unmount())
  } catch (e) {
    threw = e
  } finally {
    dom.window.localStorage.setItem = realSet
  }
  check('QuotaExceededError does not propagate into the UI', threw === null, String(threw))
}

// ---------------------------------------------------------------------------
// Test 11: sidebar drawer — pin/rail toggle, hover peek + delayed retract,
// persistence of the pinned state, and select-while-peeked retracting.
// ---------------------------------------------------------------------------
{
  globalThis.fetch = url => {
    url = String(url)
    if (String(url).endsWith('/stats'))
      return Promise.resolve({ ok: true, json: async () => ({ per_type: {}, total_files: 189 }) })
    if (String(url).includes('/chat/stream'))
      return Promise.resolve(sseResponse([{ type: 'final', content: 'ok' }, { type: 'done' }]))
    return Promise.reject(new Error('unexpected ' + url))
  }
  dom.window.fetch = globalThis.fetch

  const { default: App } = await import('../src/App.jsx')
  prepStorage()
  const root = createRoot(container)
  await act(async () => root.render(React.createElement(App)))
  await act(async () => {
    await sleep(10)
  })

  const sidebar = () => container.querySelector('[data-testid="sidebar"]')
  // React synthesizes onMouseEnter/onMouseLeave from delegated mouseover/mouseout.
  const outside = dom.window.document.body
  const mouse = (el, kind) =>
    el.dispatchEvent(
      new dom.window.MouseEvent(kind === 'mouseenter' ? 'mouseover' : 'mouseout', {
        bubbles: true,
        cancelable: true,
        relatedTarget: outside,
      })
    )

  check('sidebar starts expanded (pinned)', !sidebar().classList.contains('sidebar-railed'))
  check('no rail icons while expanded', !container.querySelector('.rail'))

  await act(async () => click(container.querySelector('.pin-btn')))
  check('toggle collapses to rail', sidebar().classList.contains('sidebar-railed'))
  check('rail icon strip renders', !!container.querySelector('.rail'))
  check(
    'rail exposes new-chat and section icons with tooltips',
    [...container.querySelectorAll('.rail-btn')].map(b => b.title).join('|') ===
      'New chat|Example queries|Corpus overview',
    [...container.querySelectorAll('.rail-btn')].map(b => b.title).join('|')
  )

  // Hover peek: overlay opens with no layout change, retracts after a delay.
  await act(async () => mouse(sidebar(), 'mouseenter'))
  check('hover on rail peeks the full panel open', sidebar().classList.contains('sidebar-peeked'))
  check('peeked panel is still railed (overlay, no reflow)', sidebar().classList.contains('sidebar-railed'))

  await act(async () => mouse(sidebar(), 'mouseleave'))
  check('peek does not retract immediately (delay protects diagonal paths)',
    sidebar().classList.contains('sidebar-peeked'))
  await act(async () => {
    await sleep(320)
  })
  check('peek retracts after the delay', !sidebar().classList.contains('sidebar-peeked'))

  // Clicking a conversation while peeked switches and retracts.
  await act(async () => {
    click(container.querySelector('.example-btn'))
    await sleep(30)
  })
  await act(async () => {
    click(container.querySelector('.new-chat-btn'))
    await sleep(20)
  })
  await act(async () => mouse(sidebar(), 'mouseenter'))
  check('peeked again before selecting', sidebar().classList.contains('sidebar-peeked'))
  const targetRow = [...container.querySelectorAll('.conv-row')].find(r =>
    r.textContent.includes('Find the Bill of Materials')
  )
  await act(async () => {
    click(targetRow.querySelector('.conv-main'))
    await sleep(10)
  })
  check(
    'selecting while peeked switches session',
    container.querySelector('.chat-inner').textContent.includes('Find the Bill of Materials')
  )
  check('selecting while peeked retracts the peek', !sidebar().classList.contains('sidebar-peeked'))

  // Pinned state persists across a remount.
  await act(async () => {
    await sleep(50)
  })
  await act(async () => root.unmount())
  const root2 = createRoot(container)
  await act(async () => root2.render(React.createElement(App)))
  await act(async () => {
    await sleep(20)
  })
  check(
    'railed (unpinned) state persists across a remount',
    container.querySelector('[data-testid="sidebar"]').classList.contains('sidebar-railed')
  )
  await act(async () => click(container.querySelector('.pin-btn')))
  check(
    'toggle re-pins to full width',
    !container.querySelector('[data-testid="sidebar"]').classList.contains('sidebar-railed')
  )
  await act(async () => root2.unmount())
}

// ---------------------------------------------------------------------------
// Test 12: live narration derived from the tool trace + result summary chips.
// ---------------------------------------------------------------------------
{
  const { toolPhrase, narrate, resultSummary } = await import('../src/lib/narration.js')

  // --- pure phrase mapping ---
  const phrases = [
    [['list_documents', { doc_type: 'ECR' }], 'Querying the catalog for ECR documents…'],
    [['list_documents', { title_query: 'risk' }], 'Querying the catalog matching "risk"…'],
    [['list_documents', {}], 'Listing the corpus catalog…'],
    [['search_corpus', { query: 'leakage' }], 'Searching the corpus for "leakage"…'],
    [
      ['search_corpus', { query: 'K241567', mode: 'exact', doc_type: '3P' }],
      'Searching the corpus for "K241567" in 3P (exact match)…',
    ],
    [['read_passages', { doc_id: 'RSK-P01-010' }], 'Reading RSK-P01-010…'],
    [
      ['read_passages', { doc_id: 'RSK-P01-010', rev: 'E', locator: 't:2' }],
      'Reading RSK-P01-010 §t:2 Rev E…',
    ],
    [
      ['get_revision_history', { doc_id: 'RSK-P01-013' }],
      'Tracing the revision history of RSK-P01-013…',
    ],
    [['trace_references', { id: 'RSK-P01-010' }], 'Following references from RSK-P01-010…'],
    [['trace_references', { id: 'ECR-*' }], 'Taking a census of ECR references…'],
    [['write_todos', {}], 'Planning the approach…'],
    [['task', {}], 'Delegating a sub-task…'],
    [['mystery_tool', {}], 'Running mystery_tool…'],
  ]
  let phraseOk = true
  for (const [[name, args], want] of phrases) {
    const got = toolPhrase(name, args)
    if (got !== want) {
      phraseOk = false
      console.log(`   phrase mismatch ${name}: got "${got}" want "${want}"`)
    }
  }
  check('tool phrases map name+args to honest sentences', phraseOk)

  check('no tools yet narrates Thinking', narrate({ tools: [] }) === 'Thinking…')
  check(
    'all tools done narrates Writing the answer',
    narrate({ tools: [{ name: 'x', done: true }] }) === 'Writing the answer…'
  )
  check(
    'parallel calls narrate a stable combined phrase',
    narrate({
      tools: [
        { name: 'get_revision_history', args: { doc_id: 'A' }, done: false },
        { name: 'get_revision_history', args: { doc_id: 'B' }, done: false },
      ],
    }) === 'Doing 2 things · Tracing the revision history of A…'
  )

  // --- pure result summaries ---
  const summaries = [
    [
      'list_documents',
      JSON.stringify({ counts: { physical_files: 3, logical_ids: 3 }, is_exhaustive: true }),
      '3 documents · 3 logical IDs · exhaustive',
    ],
    ['search_corpus', JSON.stringify({ total: 12, obsolete_hits_hidden: 2 }), '12 passages · 2 obsolete hidden'],
    [
      'read_passages',
      JSON.stringify({ items: [1, 2], status: 'obsolete', warnings: ['body is EMPTY'] }),
      '2 passages · Obsolete · EMPTY',
    ],
    [
      'get_revision_history',
      JSON.stringify({ files_on_disk: [1, 2, 3], revisions_only_in_history: ['C'] }),
      '3 revisions on disk · 1 only in history',
    ],
    [
      'trace_references',
      JSON.stringify({ incoming: [1], outgoing: [1, 2], dangling: 1 }),
      '1 incoming · 2 outgoing · 1 dangling',
    ],
    [
      'trace_references',
      JSON.stringify({ kind: 'referenced_id_census', distinct_referenced: 40, with_file: 31, dangling: 9 }),
      '40 referenced · 31 with files · 9 dangling',
    ],
  ]
  let sumOk = true
  for (const [name, payload, want] of summaries) {
    const got = resultSummary(name, payload)?.text
    if (got !== want) {
      sumOk = false
      console.log(`   summary mismatch ${name}: got "${got}" want "${want}"`)
    }
  }
  check('result summaries read the real payload shapes', sumOk)
  check(
    'error payload yields a red error chip',
    resultSummary('list_documents', JSON.stringify({ error: 'bad locator' }))?.error === true
  )
  check(
    'non-JSON result yields no chip and does not throw',
    resultSummary('list_documents', 'totally not json {[') === null
  )
  check(
    'unknown payload shape yields no chip',
    resultSummary('list_documents', JSON.stringify({ surprise: 1 })) === null
  )

  // --- integration: narration in the live panel ---
  const enc = new TextEncoder()
  let push, close
  globalThis.fetch = url => {
    url = String(url)
    if (url.endsWith('/stats'))
      return Promise.resolve({ ok: true, json: async () => ({ per_type: {} }) })
    if (url.includes('/chat/stream'))
      return Promise.resolve({
        ok: true,
        status: 200,
        body: new ReadableStream({
          start(c) {
            push = e => c.enqueue(enc.encode(`data: ${JSON.stringify(e)}\n\n`))
            close = () => c.close()
          },
        }),
      })
    return Promise.reject(new Error('unexpected ' + url))
  }
  dom.window.fetch = globalThis.fetch

  const { default: App } = await import('../src/App.jsx')
  prepStorage()
  const root = createRoot(container)
  await act(async () => root.render(React.createElement(App)))
  await act(async () => {
    await sleep(10)
    click(container.querySelector('.example-btn'))
    await sleep(20)
  })
  const statusText = () => container.querySelector('.activity-status')?.textContent || ''
  check('narration starts at Thinking before any tool call', statusText().includes('Thinking…'))

  await act(async () => {
    push({ type: 'tool_call', call_id: 'c1', name: 'list_documents', args: { doc_type: 'ECR' } })
    await sleep(420) // clear the 350ms anti-flicker floor
  })
  check(
    'list_documents call narrates the catalog phrase',
    statusText().includes('Querying the catalog for ECR documents…'),
    statusText()
  )
  // The status must live in exactly one place at a time.
  check(
    'expanded: exactly one status phrase in the DOM',
    container.querySelectorAll('.narration').length === 1,
    `narration nodes=${container.querySelectorAll('.narration').length}`
  )
  check(
    'expanded: header shows the static label + count, no phrase',
    container.querySelector('.activity-header').textContent.includes('Agent activity') &&
      !container.querySelector('.activity-header').textContent.includes('Querying the catalog'),
    container.querySelector('.activity-header').textContent
  )
  check(
    'expanded: header keeps the pulsing dot as the working indicator',
    !!container.querySelector('.activity-header .live-dot')
  )

  await act(async () => {
    push({
      type: 'tool_result',
      call_id: 'c1',
      name: 'list_documents',
      content: JSON.stringify({ counts: { physical_files: 3, logical_ids: 3 }, is_exhaustive: true }),
    })
    push({ type: 'tool_call', call_id: 'c2', name: 'search_corpus', args: { query: 'leakage' } })
    await sleep(420)
  })
  check(
    'search_corpus call narrates the query phrase',
    statusText().includes('Searching the corpus for "leakage"…'),
    statusText()
  )
  const chip = container.querySelector('.tool-summary')
  check(
    'completed call shows its result summary chip',
    !!chip && chip.textContent === '3 documents · 3 logical IDs · exhaustive',
    chip ? chip.textContent : 'none'
  )

  // Collapsed panel still narrates.
  await act(async () => click(container.querySelector('.activity-header')))
  check('panel collapsed', !container.querySelector('.activity-detail'))
  check(
    'collapsed header shows the live phrase while streaming',
    container.querySelector('.activity-header').textContent.includes('Searching the corpus for "leakage"'),
    container.querySelector('.activity-header').textContent
  )
  check(
    'collapsed: still exactly one status phrase in the DOM',
    container.querySelectorAll('.narration').length === 1,
    `narration nodes=${container.querySelectorAll('.narration').length}`
  )
  check(
    'collapsed: the inner narration line is not rendered',
    !container.querySelector('.activity-status')
  )
  check(
    'collapsed: header keeps the pulsing dot',
    !!container.querySelector('.activity-header .live-dot')
  )

  // Malformed result must not throw and must render no chip for that entry.
  await act(async () => {
    push({ type: 'tool_result', call_id: 'c2', name: 'search_corpus', content: 'NOT JSON <<<' })
    await sleep(420)
  })
  await act(async () => click(container.querySelector('.activity-header')))
  const chips = [...container.querySelectorAll('.tool-summary')]
  check('malformed result renders no chip (and did not throw)', chips.length === 1, `chips=${chips.length}`)

  await act(async () => {
    push({ type: 'final', content: 'Done.' })
    push({ type: 'done' })
    close()
    await sleep(60)
  })
  check(
    'header reverts to the tool-call count once finished',
    container.querySelector('.activity-header').textContent.includes('2 tool calls'),
    container.querySelector('.activity-header').textContent
  )
  check('narration line removed when not streaming', !container.querySelector('.activity-status'))
  await act(async () => root.unmount())
}

// ---------------------------------------------------------------------------
// Test 13: absence dossier — a referenced-but-missing ID is a finding, not an
// error, and each "cited by" row jumps to the citing location.
// ---------------------------------------------------------------------------
{
  const { default: DocViewer } = await import('../src/components/DocViewer.jsx')
  const { DocLinkContext } = await import('../src/lib/docLinks.js')

  const dossier = {
    doc_id: 'ECR-007',
    absent: true,
    kind: 'referenced_but_missing',
    title: null,
    status: null,
    total_mentions: 1023,
    cited_by: [
      { from_doc: 'BOM-079', rev: 'M', mentions: 341, evidence: { loc: 't:2:r:9', span: 'ECR-007 approved' } },
      { from_doc: 'DMR-P01-004', rev: 'C', mentions: 12, evidence: null },
    ],
    cited_by_count: 3,
    note: 'cited in the corpus but no file exists',
    corpus_version: 'mfst-test',
  }
  globalThis.fetch = () => Promise.resolve({ ok: true, json: async () => dossier })

  const opened = []
  const root = createRoot(container)
  await act(async () => {
    root.render(
      React.createElement(
        DocLinkContext.Provider,
        { value: s => opened.push(s) },
        React.createElement(DocViewer, {
          spec: { docId: 'ECR-007', rev: null, locator: null },
          onClose: () => {},
        })
      )
    )
  })
  await act(async () => {
    await sleep(60)
  })

  const viewer = container.querySelector('.viewer')
  check('absence: dossier renders instead of an error', !container.querySelector('.viewer-error'))
  check('absence: amber not-in-snapshot chip (not red error style)', !!container.querySelector('.absent-chip'))
  check('absence: no rev chip', !container.querySelector('.rev-chip'))
  check('absence: no file paths shown', !container.querySelector('.viewer-path-row'))
  check('absence: note rendered', viewer.textContent.includes('cited in the corpus but no file exists'))
  check('absence: total mentions rendered', viewer.textContent.includes('1,023'))
  const rows = [...container.querySelectorAll('.cited-row')]
  check('absence: cited-by list rendered', rows.length === 2, `rows=${rows.length}`)
  check(
    'absence: partial list discloses the true count',
    viewer.textContent.includes('Cited by (2 of 3)'),
    viewer.textContent.slice(0, 400)
  )
  check(
    'absence: evidence locator + span shown',
    rows[0].textContent.includes('t:2:r:9') && rows[0].textContent.includes('ECR-007 approved')
  )
  await act(async () => click(rows[0]))
  check(
    'absence: clicking a citation opens that doc at the citing locator',
    opened.length === 1 && opened[0].docId === 'BOM-079' && opened[0].rev === 'M' &&
      opened[0].locator === 't:2:r:9',
    JSON.stringify(opened)
  )
  await act(async () => root.unmount())

  // kind: "unseen" — note only, nothing to list.
  globalThis.fetch = () =>
    Promise.resolve({
      ok: true,
      json: async () => ({
        doc_id: 'ZZZ-999',
        absent: true,
        kind: 'unseen',
        total_mentions: 0,
        cited_by: [],
        cited_by_count: 0,
        note: 'this ID appears NOWHERE in the corpus — neither as a file nor as a reference',
      }),
    })
  const root2 = createRoot(container)
  await act(async () => {
    root2.render(
      React.createElement(DocViewer, {
        spec: { docId: 'ZZZ-999', rev: null, locator: null },
        onClose: () => {},
      })
    )
  })
  await act(async () => {
    await sleep(60)
  })
  check('unseen: note rendered', container.textContent.includes('appears NOWHERE in the corpus'))
  check('unseen: no cited-by list', container.querySelectorAll('.cited-row').length === 0)
  check('unseen: still not an error panel', !container.querySelector('.viewer-error'))
  await act(async () => root2.unmount())
}

// ---------------------------------------------------------------------------
// Test 14: live reasoning + token streaming.
// ---------------------------------------------------------------------------
{
  const enc = new TextEncoder()
  let push, close
  globalThis.fetch = url => {
    url = String(url)
    if (url.endsWith('/stats'))
      return Promise.resolve({ ok: true, json: async () => ({ per_type: {} }) })
    if (url.includes('/chat/stream'))
      return Promise.resolve({
        ok: true,
        status: 200,
        body: new ReadableStream({
          start(c) {
            push = e => c.enqueue(enc.encode(`data: ${JSON.stringify(e)}\n\n`))
            close = () => c.close()
          },
        }),
      })
    if (url.includes('/doc/')) return Promise.reject(new TypeError('offline'))
    return Promise.reject(new Error('unexpected ' + url))
  }
  dom.window.fetch = globalThis.fetch

  const { default: App } = await import('../src/App.jsx')
  prepStorage()
  const root = createRoot(container)
  await act(async () => root.render(React.createElement(App)))
  await act(async () => {
    await sleep(10)
    click(container.querySelector('.example-btn'))
    await sleep(20)
  })

  // Reasoning deltas accumulate into one burst.
  await act(async () => {
    push({ type: 'reasoning', delta: 'I should first ' })
    push({ type: 'reasoning', delta: 'enumerate the ECR documents.' })
    await sleep(40)
  })
  const reasoning = () => container.querySelector('.reasoning-body')?.textContent || ''
  check(
    'reasoning deltas accumulate',
    reasoning().includes('I should first enumerate the ECR documents.'),
    reasoning()
  )
  check(
    'reasoning is labelled as a summary, not raw chain of thought',
    container.querySelector('.reasoning-head')?.textContent.includes('Reasoning (summary)')
  )

  // A tool call closes the burst; the next delta starts a fresh one.
  await act(async () => {
    push({ type: 'tool_call', call_id: 'r1', name: 'list_documents', args: { doc_type: 'ECR' } })
    push({ type: 'tool_result', call_id: 'r1', name: 'list_documents', content: JSON.stringify({ counts: { physical_files: 3, logical_ids: 3 } }) })
    push({ type: 'reasoning', delta: 'Now I can count them.' })
    await sleep(40)
  })
  check(
    'a new burst after tool activity resets the accumulator',
    reasoning().includes('Now I can count them.') && !reasoning().includes('I should first'),
    reasoning()
  )

  // Token deltas stream into the bubble before `final`.
  await act(async () => {
    push({ type: 'token', delta: 'There are ' })
    push({ type: 'token', delta: '3 ECRs' })
    await sleep(40)
  })
  const streamed = container.querySelector('.streaming-text')
  check('token deltas stream into the answer bubble', !!streamed && streamed.textContent.includes('There are 3 ECRs'), streamed?.textContent)
  check('no markdown renderer yet while streaming tokens', !container.querySelector('.bubble-assistant .markdown'))
  await act(async () => {
    await sleep(400)
  })
  check(
    'narration says Writing the answer while tokens stream',
    (container.querySelector('.activity-status')?.textContent || '').includes('Writing the answer'),
    container.querySelector('.activity-status')?.textContent
  )

  // `final` is authoritative: it replaces the accumulated token text.
  await act(async () => {
    push({
      type: 'final',
      content: 'There are **3** ECR documents [ECR-P01-021 Rev B, t:1:r:2].',
    })
    push({ type: 'done' })
    close()
    await sleep(60)
  })
  check('streamed placeholder replaced by final content', !container.querySelector('.streaming-text'))
  check('final answer renders as markdown', !!container.querySelector('.bubble-assistant .markdown strong'))
  check(
    'citation chips are correct in the final state',
    container.querySelector('.cite-ref')?.textContent === '[1]',
    container.querySelector('.cite-ref')?.textContent
  )
  check(
    'final content wins over token text',
    container.querySelector('.bubble-assistant').textContent.includes('3 ECR documents') &&
      !container.querySelector('.bubble-assistant').textContent.includes('There are 3 ECRsThere')
  )
  await act(async () => root.unmount())
}


// ---------------------------------------------------------------------------
// Test 15: once an ID resolves as absent, its prose links render muted/dashed
// (lazily learned — never pre-fetched).
// ---------------------------------------------------------------------------
{
  let docCalls = 0
  const enc = new TextEncoder()
  globalThis.fetch = url => {
    url = String(url)
    if (url.endsWith('/stats'))
      return Promise.resolve({ ok: true, json: async () => ({ per_type: {} }) })
    if (url.includes('/chat/stream'))
      return Promise.resolve({
        ok: true,
        status: 200,
        body: new ReadableStream({
          start(c) {
            c.enqueue(enc.encode(`data: ${JSON.stringify({ type: 'final', content: 'See ECR-007 and ECR-577 for details.' })}\n\n`))
            c.enqueue(enc.encode(`data: ${JSON.stringify({ type: 'done' })}\n\n`))
            c.close()
          },
        }),
      })
    if (url.includes('/doc/ECR-007/markdown')) {
      docCalls++
      return Promise.resolve({
        ok: true,
        json: async () => ({ doc_id: 'ECR-007', absent: true, kind: 'referenced_but_missing', total_mentions: 5, cited_by: [], note: 'cited in the corpus but no file exists' }),
      })
    }
    return Promise.reject(new Error('unexpected ' + url))
  }
  dom.window.fetch = globalThis.fetch

  const { default: App } = await import('../src/App.jsx')
  prepStorage()
  const root = createRoot(container)
  await act(async () => root.render(React.createElement(App)))
  await act(async () => {
    await sleep(10)
    click(container.querySelector('.example-btn'))
    await sleep(40)
  })
  const links = () => [...container.querySelectorAll('.doc-link')]
  check('both bare IDs linkified', links().length === 2, `links=${links().length}`)
  check('no absent styling before any click (nothing pre-fetched)',
    links().every(l => !l.classList.contains('doc-link-absent')) && docCalls === 0)

  await act(async () => {
    click(links().find(l => l.textContent.includes('ECR-007')))
    await sleep(60)
  })
  check('absent link becomes muted/dashed after resolving',
    links().find(l => l.textContent.includes('ECR-007'))?.classList.contains('doc-link-absent'))
  check('the other ID is untouched',
    !links().find(l => l.textContent.includes('ECR-577'))?.classList.contains('doc-link-absent'))
  check('only the clicked ID was fetched', docCalls === 1, `docCalls=${docCalls}`)
  await act(async () => root.unmount())
}

console.log(failures === 0 ? 'ALL TESTS PASSED' : `${failures} FAILURE(S)`)
process.exit(failures === 0 ? 0 : 1)
