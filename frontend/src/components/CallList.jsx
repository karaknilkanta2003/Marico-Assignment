import { time } from '../format.js'

export default function CallList({ rows, loading, error, selectedId, onSelect, showAll, onShowAll, busy }) {
  return (
    <section className="panel call-list">
      <header className="panel-head">
        <h2>Today's call list</h2>
        <label className="check">
          <input type="checkbox" checked={showAll} onChange={(e) => onShowAll(e.target.checked)} />
          Show not eligible
        </label>
      </header>
      {error && <p className="error">{error}</p>}
      {loading && <p className="muted">Loading…</p>}
      <div className="scroll">
        <table>
          <thead>
            <tr><th>#</th><th>Retailer</th><th>Lang</th><th>Score</th><th>Why call</th><th>Call at</th></tr>
          </thead>
          <tbody>
            {rows.map((r) => {
              const blocked = !r.eligible
              const why = r.reasons.find((x) => !x.code.startsWith('WINDOW_')) || r.reasons[0]
              return (
                <tr key={r.retailer_id}
                    className={[r.retailer_id === selectedId ? 'selected' : '', blocked ? 'blocked' : ''].join(' ')}
                    onClick={() => !busy && onSelect(r.retailer_id)}
                    title={r.reasons.map((x) => x.text).join('\n')}>
                  <td>{r.rank ?? '–'}</td>
                  <td>
                    <strong>{r.retailer_name}</strong>
                    <div className="muted small">{r.retailer_id} · {r.city}</div>
                  </td>
                  <td>{r.language}</td>
                  <td><ScoreBar value={r.score} /></td>
                  <td className="small">
                    {r.do_not_call ? <span className="tag danger">Do not call</span> : why?.text}
                  </td>
                  <td className="small">{blocked ? '' : <>{time(r.call_at)}<div className="muted">{r.window_status.replace('_', ' ').toLowerCase()}</div></>}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </section>
  )
}

function ScoreBar({ value }) {
  return (
    <div className="score" title={value}>
      <div className="score-fill" style={{ width: `${Math.round(value * 100)}%` }} />
      <span>{value.toFixed(2)}</span>
    </div>
  )
}
