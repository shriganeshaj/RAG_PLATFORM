/** Pure formatting helpers for the analytics dashboard. */

export function fmtNum(v) {
  if (typeof v !== 'number') return v
  if (!Number.isInteger(v)) return v.toFixed(2)
  return v >= 10000 ? v.toLocaleString() : String(v)
}

export function fmtDuration(seconds) {
  if (!seconds) return '0s'
  const s = Math.round(seconds)
  if (s < 60) return `${s}s`
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`
}

export function fmtDate(iso) {
  return iso ? new Date(iso).toLocaleDateString() : '—'
}

export function fmtDateTime(iso) {
  return iso ? new Date(iso).toLocaleString([], { dateStyle: 'short', timeStyle: 'medium' }) : '—'
}

export function isoDay(d) {
  return d.toISOString().slice(0, 10)
}
