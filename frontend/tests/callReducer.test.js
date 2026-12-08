import { describe, expect, it } from 'vitest'
import { callReducer, initialCall } from '../src/callReducer.js'

const run = (actions, state = initialCall) => actions.reduce(callReducer, state)
const msg = (m) => ({ type: 'message', msg: m })

describe('callReducer', () => {
  it('starts a call', () => {
    const s = run([{ type: 'connect', retailerId: 'R002', mode: 'mock' },
      msg({ type: 'call_start', call_id: 'CALL-1', mode: 'mock', retailer: { retailer_id: 'R002' } })])
    expect(s.status).toBe('in_call')
    expect(s.callId).toBe('CALL-1')
  })

  it('streams partial captions and replaces them with the final line', () => {
    const s1 = run([msg({ type: 'transcript', role: 'agent', text: 'Namas', final: false }),
      msg({ type: 'transcript', role: 'agent', text: 'te ji', final: false })])
    expect(s1.partial.agent).toBe('Namaste ji')
    const s2 = callReducer(s1, msg({ type: 'transcript', role: 'agent', text: 'Namaste ji', final: true }))
    expect(s2.partial.agent).toBe('')
    expect(s2.lines).toEqual([{ role: 'agent', text: 'Namaste ji', at: undefined }])
  })

  it('barge-in clears the agent caption', () => {
    const s = run([msg({ type: 'transcript', role: 'agent', text: 'Aapka order', final: false }), msg({ type: 'interrupted' })])
    expect(s.partial.agent).toBe('')
  })

  it('tracks the cart and tool calls', () => {
    const s = run([msg({ type: 'cart_update', order: { status: 'DRAFT', items: [{ sku_id: 'P004' }], total_value_inr: 960 } }),
      msg({ type: 'tool_event', name: 'add_to_order', ok: true, status: 'OK' })])
    expect(s.cart.total_value_inr).toBe(960)
    expect(s.tools).toHaveLength(1)
  })

  it('call_end shows the final confirmed order', () => {
    const order = { order_id: 'ORD-1', confirmation_status: 'CONFIRMED', items: [], total_value_inr: 5, flags: [] }
    const s = run([{ type: 'connect' }, msg({ type: 'call_start', call_id: 'C' }),
      msg({ type: 'call_end', outcome: 'ORDERED', order_id: 'ORD-1', call: { order } })])
    expect(s.status).toBe('ended')
    expect(s.cart.status).toBe('CONFIRMED')
    expect(s.cart.order_id).toBe('ORD-1')
  })

  it('a refusal before the call starts is an error', () => {
    const s = run([{ type: 'connect' }, msg({ type: 'error', code: 'DO_NOT_CALL', message: 'no' }), { type: 'closed' }])
    expect(s.status).toBe('error')
    expect(s.errors[0].code).toBe('DO_NOT_CALL')
  })

  it('an unexpected close during a call is reported', () => {
    const s = run([{ type: 'connect' }, msg({ type: 'call_start', call_id: 'C' }), { type: 'closed' }])
    expect(s.status).toBe('ended')
    expect(s.errors[0].code).toBe('DISCONNECTED')
  })

  it('closing after call_end changes nothing', () => {
    const ended = run([{ type: 'connect' }, msg({ type: 'call_end', outcome: 'NO_ORDER', call: {} })])
    expect(callReducer(ended, { type: 'closed' })).toBe(ended)
  })
})
