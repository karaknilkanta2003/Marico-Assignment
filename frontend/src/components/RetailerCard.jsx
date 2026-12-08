import { inr } from '../format.js'

export default function RetailerCard({ detail }) {
  if (!detail) return null
  const r = detail.retailer
  const plan = detail.plan
  return (
    <section className="panel retailer-card">
      <header className="panel-head">
        <h2>{r.retailer_name}</h2>
        <span className="muted">{r.retailer_id} · {r.synthetic_contact_id}</span>
      </header>
      <dl className="facts">
        <div><dt>Place</dt><dd>{r.city}, {r.state}</dd></div>
        <div><dt>Language</dt><dd>{r.preferred_language}</dd></div>
        <div><dt>Outlet</dt><dd>{r.outlet_type} · {r.retailer_segment}</dd></div>
        <div><dt>Distributor</dt><dd>{r.distributor_id}</dd></div>
        <div><dt>Window</dt><dd>{r.preferred_calling_window || '-'}</dd></div>
        <div><dt>Typical order</dt><dd>{inr(r.typical_order_value_inr)}</dd></div>
      </dl>
      {r.do_not_call && <p className="error">On the Do-Not-Call list: the call will be refused.</p>}

      <h3>Why call today <span className="muted small">score {plan.priority.score.toFixed(2)}</span></h3>
      <ul className="reasons">
        {plan.priority.reasons.map((x) => <li key={x.code}>{x.text}</li>)}
      </ul>

      <h3>Suggested order <span className="muted small">≈ {inr(plan.suggested_order_value_inr)}</span></h3>
      <table className="compact">
        <thead><tr><th>Product</th><th>Qty</th><th>Stock</th><th>Why</th></tr></thead>
        <tbody>
          {plan.core_recommendations.map((x) => (
            <tr key={x.sku_id}>
              <td>{x.display_name}</td>
              <td>{x.suggested_qty}</td>
              <td><StockTag status={x.stock_status} units={x.available_stock_units} /></td>
              <td className="small">{x.reasons[0]?.text}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {plan.unavailable_regulars.length > 0 && (
        <p className="small muted">Out of stock regulars: {plan.unavailable_regulars.map((x) => x.display_name).join(', ')}</p>
      )}

      {(plan.cross_sell.length > 0 || plan.upsell.length > 0) && (
        <>
          <h3>Possible add-ons <span className="muted small">max 2 offers, only after the main order</span></h3>
          <ul className="reasons">
            {plan.upsell.map((u) => <li key={`u${u.sku_id}`}><strong>{u.display_name}</strong>: {u.reasons[0]?.text}</li>)}
            {plan.cross_sell.map((x) => <li key={`x${x.sku_id}`}><strong>{x.display_name}</strong>: {x.reasons.map((y) => y.text).join(' ')}</li>)}
          </ul>
        </>
      )}

      <details>
        <summary>Purchase history ({detail.purchase_history.length} SKUs)</summary>
        <table className="compact">
          <thead><tr><th>Product</th><th>Last</th><th>Avg/month</th><th>Days ago</th></tr></thead>
          <tbody>
            {detail.purchase_history.map((h) => (
              <tr key={h.sku_id}>
                <td>{h.display_name}</td><td>{h.last_order_qty}</td><td>{h.avg_monthly_qty}</td><td>{h.days_since_last_order}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </section>
  )
}

function StockTag({ status, units }) {
  const cls = status === 'Available' ? 'ok' : status === 'Low stock' ? 'warn' : 'danger'
  return <span className={`tag ${cls}`}>{units}</span>
}
