/**
 * Live citation round-trip: React parser -> click -> real FastAPI -> real
 * CorpusStore markdown projection -> DOM anchor highlight.
 *
 * The pytest wrapper starts uvicorn on an ephemeral port and supplies
 * MEDAI_E2E_API_URL. No LLM or provider call is involved.
 */
import { JSDOM } from 'jsdom'

const apiUrl = process.env.MEDAI_E2E_API_URL
if (!apiUrl) throw new Error('MEDAI_E2E_API_URL is required')
globalThis.__MEDAI_API_URL__ = apiUrl

const dom = new JSDOM('<!doctype html><html><body><div id="root"></div></body></html>', {
  url: 'http://localhost:3000/',
  pretendToBeVisual: true,
})
for (const key of [
  'window', 'document', 'HTMLElement', 'HTMLIFrameElement', 'Element', 'Node',
  'Event', 'MouseEvent', 'KeyboardEvent', 'CustomEvent', 'getComputedStyle',
]) {
  Object.defineProperty(globalThis, key, {
    value: dom.window[key], writable: true, configurable: true,
  })
}
Object.defineProperty(globalThis, 'navigator', {
  value: dom.window.navigator, writable: true, configurable: true,
})
dom.window.HTMLElement.prototype.scrollIntoView = function () {}
globalThis.IS_REACT_ACT_ENVIRONMENT = true
globalThis.requestAnimationFrame = cb => setTimeout(cb, 0)
globalThis.cancelAnimationFrame = id => clearTimeout(id)

const React = await import('react')
const act = React.act ?? (await import('react-dom/test-utils')).act
const { createRoot } = await import('react-dom/client')
const { default: AnswerMarkdown, DocLinkContext } = await import(
  '../src/components/AnswerMarkdown.jsx'
)
const { default: DocViewer } = await import('../src/components/DocViewer.jsx')

function Harness() {
  const [spec, setSpec] = React.useState(null)
  return (
    <DocLinkContext.Provider value={setSpec}>
      <AnswerMarkdown>
        At 80 kV and 0.04 mAs, the measured radiation-output CV was 0.012366083
        and passed [VVPR-P01-156 Rev B, t:10:r:4].
      </AnswerMarkdown>
      {spec && <DocViewer spec={spec} onClose={() => setSpec(null)} />}
    </DocLinkContext.Provider>
  )
}

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms))
const container = document.getElementById('root')
const root = createRoot(container)
await act(async () => root.render(<Harness />))
const marker = container.querySelector('.cite-ref')
if (!marker) throw new Error('citation marker was not rendered')
await act(async () =>
  marker.dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true }))
)
// Let each fetch/effect update commit; one long act would batch the state and
// prevent the DOM-based anchor poll from observing intermediate renders.
for (let i = 0; i < 30 && !container.querySelector('.doc-hl'); i++)
  await act(async () => await sleep(50))

const viewer = container.querySelector('.viewer')
const highlighted = container.querySelector('.doc-hl')
const checks = {
  viewer_open: !!viewer,
  exact_identity:
    viewer?.textContent.includes('VVPR-P01-156') &&
    viewer?.textContent.includes('Rev B') &&
    viewer?.textContent.includes('t:10:r:4'),
  real_title: viewer?.textContent.includes('Radiation Output Reproducibility'),
  anchor_highlighted: !!highlighted,
  evidence_supports_claim:
    highlighted?.textContent.includes('80') &&
    highlighted?.textContent.includes('0.04') &&
    highlighted?.textContent.includes('0.012366083') &&
    highlighted?.textContent.includes('Pass'),
}
for (const [name, passed] of Object.entries(checks))
  console.log(`${passed ? 'PASS' : 'FAIL'} ${name}`)
if (Object.values(checks).some(value => !value))
  console.log('VIEWER DEBUG', viewer?.textContent.slice(0, 600))

await act(async () => root.unmount())
if (Object.values(checks).some(value => !value)) process.exit(1)
console.log('ALL LIVE CITATION CHECKS PASSED')
// Explicit exit: undici keeps the HTTP connection to the live uvicorn server
// alive, so the event loop never drains and the process would hang forever on
// the success path (the failure path already exits via process.exit(1)).
process.exit(0)
