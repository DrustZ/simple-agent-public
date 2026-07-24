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
    'Leakage limit is 100 uA [RSK-P01-010 Rev E, t:2:r:9] and was verified',
    '[VVPR-P01-051 Rev C]. The limit appears again [RSK-P01-010 Rev E, t:2:r:9].',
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
    refs[0]?.title === 'RSK-P01-010 Rev E, t:2:r:9',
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
      calls[0].docId === 'RSK-P01-010' &&
      calls[0].rev === 'E' &&
      calls[0].locator === 't:2:r:9',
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
    'The leakage limit is defined in the risk file [RSK-P01-010 Rev E, t:2:r:9].'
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
          { type: 'tool_call', name: 'read_document', args: { doc_id: 'RSK-P01-010', rev: 'E' } },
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
      docCalls[0].includes('/doc/RSK-P01-010/markdown') &&
      docCalls[0].includes('rev=E') &&
      docCalls[0].includes(encodeURIComponent('t:2:r:9')),
    docCalls[0] || ''
  )
  check(
    'viewer shows the fetch error (never "no reaction")',
    !!viewer && viewer.textContent.includes('Could not load document'),
    viewer ? viewer.textContent.slice(0, 200) : 'no viewer'
  )
  check(
    'viewer header shows doc id',
    !!viewer && viewer.textContent.includes('RSK-P01-010')
  )

  // --- Agent activity panel: full tool input/output ---
  const summary = container.querySelector('.activity-summary')
  check(
    'post-answer summary shows tool call count',
    !!summary && summary.textContent.includes('2 tool calls'),
    summary ? summary.textContent : 'no summary'
  )
  await act(async () => click(summary))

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
    !!inputBody && inputBody.textContent.includes('"doc_id": "RSK-P01-010"'),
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

console.log(failures === 0 ? 'ALL TESTS PASSED' : `${failures} FAILURE(S)`)
process.exit(failures === 0 ? 0 : 1)
