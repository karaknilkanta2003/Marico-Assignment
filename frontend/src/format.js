export const inr = (n) =>
  n === null || n === undefined ? '-' : `₹${Number(n).toLocaleString('en-IN', { maximumFractionDigits: 2 })}`

export const time = (iso) => (iso ? iso.slice(11, 16) : '')

export const dateTime = (iso) => (iso ? `${iso.slice(0, 10)} ${iso.slice(11, 16)}` : '-')
