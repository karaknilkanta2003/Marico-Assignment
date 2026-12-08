import { useEffect, useState } from 'react'
import { api } from '../api.js'
import { OUTCOME_TEXT } from '../callReducer.js'
import { dateTime, inr } from '../format.js'

const TABS = {
  orders: { label: 'Orders', load: () => api.orders(),
    cols: [['order_id', 'Order'], ['retailer_name', 'Retailer'], ['distributor_id', 'Distributor'],
      ['item_count', 'Items'], ['total_value_inr', 'Total', inr], ['confirmed_at', 'Confirmed', dateTime]] },
  callbacks: { label: 'Callbacks', load: () => api.callbacks(),
    cols: [['retailer_id', 'Retailer'], ['requested_time', 'Call back at', dateTime], ['reason', 'Reason'], ['status', 'Status']] },
  escalations: { label: 'Escalations', load: () => api.escalations(),
    cols: [['retailer_id', 'Retailer'], ['escalation_type', 'Type'], ['summary', 'Summary'], ['status', 'Status'], ['created_at', 'At', dateTime]] },
  complaints: { label: 'Complaints', load: () => api.complaints(),
    cols: [['retailer_id', 'Retailer'], ['issue', 'Issue'], ['order_ref', 'Order ref'], ['status', 'Status']] },
  calls: { label: 'Call logs', load: () => api.callLogs(),
    cols: [['call_id', 'Call'], ['retailer_id', 'Retailer'], ['outcome', 'Outcome', (v) => OUTCOME_TEXT[v] || v],
      ['language', 'Language'], ['started_at', 'Started', dateTime], ['cross_sell_offered', 'Offers'], ['cross_sell_accepted', 'Accepted']] },
}

export default function RecordsPanel() {
  const [tab, setTab] = useState('orders')
  const [rows, setRows] = useState([])
  const [error, setError] = useState(null)
  const [tick, setTick] = useState(0)

  useEffect(() => {
    let live = true
    setError(null)
    TABS[tab].load().then((r) => live && setRows(r)).catch((e) => live && setError(e.message))
    return () => { live = false }
  }, [tab, tick])

  return (
    <section className="panel records">
      <header className="panel-head">
        <div className="tabs">
          {Object.entries(TABS).map(([k, t]) => (
            <button key={k} className={k === tab ? 'tab active' : 'tab'} onClick={() => setTab(k)}>{t.label}</button>
          ))}
        </div>
        <button className="secondary" onClick={() => setTick((n) => n + 1)}>Refresh</button>
      </header>
      {error && <p className="error">{error}</p>}
      {!error && rows.length === 0 && <p className="muted">Nothing recorded yet.</p>}
      {rows.length > 0 && (
        <div className="scroll">
          <table>
            <thead><tr>{TABS[tab].cols.map(([, label]) => <th key={label}>{label}</th>)}</tr></thead>
            <tbody>
              {rows.map((r, i) => (
                <tr key={i}>{TABS[tab].cols.map(([key, label, fmt]) => <td key={label}>{fmt ? fmt(r[key]) : r[key]}</td>)}</tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}
