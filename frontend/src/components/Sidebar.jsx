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

function CorpusCard({ stats }) {
  if (stats === null) {
    return (
      <div className="card">
        <div className="card-title">Corpus overview</div>
        <div className="card-muted">Loading corpus stats…</div>
      </div>
    )
  }
  if (stats === false) {
    return (
      <div className="card">
        <div className="card-title">Corpus overview</div>
        <div className="offline-note">
          <span className="offline-dot" aria-hidden="true" />
          Backend offline — start the API at localhost:8000
        </div>
      </div>
    )
  }

  const topTypes = Object.entries(stats.per_type || {})
    .map(([type, v]) => [type, v?.physical_files ?? 0])
    .sort((a, b) => b[1] - a[1])
    .slice(0, 8)

  return (
    <div className="card">
      <div className="card-title">Corpus overview</div>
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
    </div>
  )
}

export default function Sidebar({ stats, onExample, busy }) {
  return (
    <aside className="sidebar">
      <div className="sidebar-header">
        <div className="brand">
          <span className="brand-mark" aria-hidden="true">
            <svg viewBox="0 0 20 20" width="16" height="16">
              <circle cx="9" cy="9" r="5.5" fill="none" stroke="currentColor" strokeWidth="2" />
              <path
                d="M13.2 13.2L17 17"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
              />
            </svg>
          </span>
          <h1>MedAI QMS Search</h1>
        </div>
        {stats && stats.corpus_version && (
          <span className="version-chip" title={stats.corpus_version}>
            {stats.corpus_version}
          </span>
        )}
        {stats === false && (
          <span className="version-chip version-chip-offline">backend offline</span>
        )}
      </div>

      <div className="sidebar-body">
        <CorpusCard stats={stats} />

        <div className="examples">
          <div className="section-label">Example queries</div>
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
        </div>
      </div>

      <div className="sidebar-footer">MedAI MX1 X-ray System · Design History File</div>
    </aside>
  )
}
