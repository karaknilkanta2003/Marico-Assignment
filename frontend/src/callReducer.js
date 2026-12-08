// Call state driven by the server's WebSocket messages. Pure, so it is unit-tested.

export const initialCall = {
  status: 'idle',          // idle | connecting | in_call | ended | error
  retailerId: null,
  mode: null,
  callId: null,
  retailer: null,
  lines: [],               // final transcript lines {role, text, at}
  partial: { agent: '', retailer: '' },   // live captions still being spoken
  cart: null,
  tools: [],
  errors: [],
  end: null,               // the call_end message (outcome, order_id, full call log)
}

export function callReducer(state, action) {
  switch (action.type) {
    case 'connect':
      return { ...initialCall, status: 'connecting', retailerId: action.retailerId, mode: action.mode }
    case 'reset':
      return initialCall
    case 'local_error':
      return { ...state, errors: [...state.errors, { code: 'CLIENT', message: action.message }] }
    case 'closed':
      if (state.status === 'connecting' || state.status === 'in_call') {
        return {
          ...state,
          status: state.errors.length ? 'error' : 'ended',
          errors: state.errors.length ? state.errors
            : [{ code: 'DISCONNECTED', message: 'The connection closed before the call ended.' }],
        }
      }
      return state
    case 'message':
      return onMessage(state, action.msg)
    default:
      return state
  }
}

function onMessage(state, msg) {
  switch (msg.type) {
    case 'call_start':
      return { ...state, status: 'in_call', callId: msg.call_id, mode: msg.mode, retailer: msg.retailer }
    case 'transcript': {
      const role = msg.role === 'agent' ? 'agent' : 'retailer'
      if (msg.final) {
        return {
          ...state,
          lines: [...state.lines, { role, text: msg.text, at: msg.at }],
          partial: { ...state.partial, [role]: '' },
        }
      }
      return { ...state, partial: { ...state.partial, [role]: state.partial[role] + msg.text } }
    }
    case 'cart_update':
      return { ...state, cart: msg.order }
    case 'tool_event':
      return { ...state, tools: [...state.tools, msg] }
    case 'interrupted':
      return { ...state, partial: { ...state.partial, agent: '' } }
    case 'error':
      return {
        ...state,
        errors: [...state.errors, { code: msg.code, message: msg.message }],
        status: state.status === 'connecting' ? 'error' : state.status,
      }
    case 'call_end':
      return {
        ...state,
        status: 'ended',
        end: msg,
        cart: msg.call?.order ? { ...(state.cart || {}), ...orderAsCart(msg.call.order) } : state.cart,
        partial: { agent: '', retailer: '' },
      }
    default:
      return state
  }
}

/** The final order record uses the same item fields as the live cart. */
function orderAsCart(record) {
  return {
    order_id: record.order_id,
    status: record.confirmation_status,
    items: record.items,
    total_value_inr: record.total_value_inr,
    flags: record.flags,
  }
}

export const OUTCOME_TEXT = {
  ORDERED: 'Order confirmed',
  CALLBACK: 'Callback scheduled',
  NOT_INTERESTED: 'Not interested',
  ESCALATED: 'Escalated to sales team',
  DO_NOT_CALL: 'Do-not-call recorded',
  WRONG_PERSON: 'Wrong person',
  NO_ORDER: 'No order',
  ABANDONED: 'Call dropped',
}
