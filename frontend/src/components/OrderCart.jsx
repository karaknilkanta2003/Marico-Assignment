import { inr } from '../format.js'

const SOURCE = { REPLENISHMENT: 'Regular', CROSS_SELL: 'Cross-sell', UPSELL: 'Upsell', RETAILER_REQUEST: 'Asked' }

export default function OrderCart({ cart }) {
  const items = cart?.items || []
  return (
    <section className="panel cart">
      <header className="panel-head">
        <h2>Order cart</h2>
        {cart && <span className={`tag ${cart.status === 'CONFIRMED' ? 'ok' : cart.status === 'CANCELLED' ? 'danger' : ''}`}>{cart.status}</span>}
      </header>
      {items.length === 0 ? <p className="muted">No items yet.</p> : (
        <table className="compact">
          <thead><tr><th>Product</th><th className="num">Qty</th><th className="num">Price</th><th className="num">Value</th></tr></thead>
          <tbody>
            {items.map((i) => (
              <tr key={i.sku_id}>
                <td>
                  {i.display_name}
                  <div className="small muted">{i.sku_id} · {SOURCE[i.source] || i.source}
                    {i.flags?.map((f) => <span key={f} className="tag warn">{f}</span>)}</div>
                </td>
                <td className="num">{i.quantity_units}</td>
                <td className="num">{inr(i.unit_price_inr)}</td>
                <td className="num">{inr(i.line_value_inr)}</td>
              </tr>
            ))}
          </tbody>
          <tfoot>
            <tr><td colSpan={3}>Total</td><td className="num"><strong>{inr(cart.total_value_inr)}</strong></td></tr>
          </tfoot>
        </table>
      )}
      {cart?.order_id && <p className="small">Order <strong>{cart.order_id}</strong></p>}
    </section>
  )
}
