// REST calls to the FastAPI backend.
export const API_URL = (import.meta.env.VITE_API_URL || 'http://localhost:8000').replace(/\/$/, '')
export const WS_URL = API_URL.replace(/^http/, 'ws')

async function get(path, params) {
  const qs = params ? '?' + new URLSearchParams(Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== '')) : ''
  const res = await fetch(`${API_URL}${path}${qs}`)
  if (!res.ok) throw new Error(`${path}: ${res.status} ${await res.text()}`)
  return res.json()
}

export const api = {
  health: () => get('/health'),
  callList: (daysElapsed = 0, includeIneligible = false) =>
    get('/call-list', { days_elapsed: daysElapsed, include_ineligible: includeIneligible }),
  retailer: (id, daysElapsed = 0) => get(`/retailers/${id}`, { days_elapsed: daysElapsed }),
  orders: (retailerId) => get('/orders', { retailer_id: retailerId }),
  order: (id) => get(`/orders/${id}`),
  callbacks: () => get('/callbacks'),
  escalations: () => get('/escalations'),
  complaints: () => get('/complaints'),
  callLogs: () => get('/call-logs'),
  callLog: (id) => get(`/call-logs/${id}`),
  async submitToOms(record) {
    const res = await fetch(`${API_URL}/orders`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(record),
    })
    if (!res.ok) throw new Error(`POST /orders: ${res.status} ${await res.text()}`)
    return res.json()
  },
}

export function callSocketUrl(retailerId, mode = 'auto', daysElapsed = 0) {
  return `${WS_URL}/ws/call/${encodeURIComponent(retailerId)}?mode=${mode}&days_elapsed=${daysElapsed}`
}
