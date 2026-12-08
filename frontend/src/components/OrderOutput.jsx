import { useState } from 'react'
import { api } from '../api.js'
import { OUTCOME_TEXT } from '../callReducer.js'

const RECORD_TITLES = {
  callbacks: 'Callback', escalations: 'Escalation', complaints: 'Complaint',
  market_insights: 'Market insight', dnc_requests: 'Do-not-call request',
}

export default function OrderOutput({ end }) {
  const [ack, setAck] = useState(null)
  const [err, setErr] = useState(null)
  if (!end) return null
  const log = end.call
  const order = log.order?.confirmation_status === 'CONFIRMED' ? log.order : null
  const records = Object.entries(log.records || {}).flatMap(([kind, rows]) => rows.map((row) => ({ kind, row })))

  const submit = async () => {
    setErr(null)
    try { setAck(await api.submitToOms(order)) } catch (e) { setErr(e.message) }
  }

  return (
    <section className="panel output">
      <header className="panel-head">
        <h2>Call result: {OUTCOME_TEXT[log.outcome] || log.outcome}</h2>
        <span className="muted small">{log.call_id}</span>
      </header>
      {log.summary && <p>{log.summary}</p>}
      {order && (
        <>
          <h3>Order record (sent to distributor {order.distributor_id})</h3>
          <pre>{JSON.stringify(order, null, 2)}</pre>
          <button className="secondary" onClick={submit} disabled={Boolean(ack)}>Send to distributor OMS (mock)</button>
          {ack && <p className={ack.status === 'ACCEPTED' ? 'ok-text' : 'error'}>OMS {ack.status} ({ack.ack_id}){ack.issues.length ? `: ${ack.issues.join(' ')}` : ''}</p>}
          {err && <p className="error">{err}</p>}
        </>
      )}
      {records.map(({ kind, row }, i) => (
        <div key={i}>
          <h3>{RECORD_TITLES[kind] || kind}</h3>
          <pre>{JSON.stringify(row, null, 2)}</pre>
        </div>
      ))}
      {log.cross_sell_offered?.length > 0 && (
        <p className="small">Cross-sell offered: {log.cross_sell_offered.join(', ')} · accepted: {log.cross_sell_accepted.join(', ') || 'none'}</p>
      )}
    </section>
  )
}
