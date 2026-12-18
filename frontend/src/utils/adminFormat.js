/** Pure formatting + error helpers for the admin dashboard (unit-tested). */

const DASH = '—'

export function fmtNumber(value) {
  if (value === null || value === undefined || Number.isNaN(value)) return DASH
  return Number(value).toLocaleString()
}

export function fmtMs(value) {
  if (value === null || value === undefined || Number.isNaN(value)) return DASH
  const n = Number(value)
  return n >= 1000 ? `${(n / 1000).toFixed(n >= 10000 ? 1 : 2)} s` : `${Math.round(n)} ms`
}

/** 0.8734 -> "87.3%". Ratios only; null stays a dash, never "0%". */
export function fmtPct(value, digits = 1) {
  if (value === null || value === undefined || Number.isNaN(value)) return DASH
  return `${(Number(value) * 100).toFixed(digits)}%`
}

export function fmtScore(value) {
  if (value === null || value === undefined || Number.isNaN(value)) return DASH
  return Number(value).toFixed(3)
}

/** Accepts epoch seconds, an ISO string, or a Date. */
export function fmtDate(value) {
  if (value === null || value === undefined || value === '') return DASH
  const date = typeof value === 'number' ? new Date(value * 1000) : new Date(value)
  return Number.isNaN(date.getTime()) ? DASH : date.toLocaleString()
}

const ROLE_LABELS = {
  super_admin: 'Platform admin', admin: 'Tenant admin', manager: 'Manager', user: 'User', viewer: 'Viewer',
}
export function roleLabel(role) {
  return ROLE_LABELS[role] || role || DASH
}

export function truncate(text, max = 120) {
  const s = String(text ?? '')
  return s.length > max ? `${s.slice(0, max - 1)}…` : s
}

/**
 * One user-facing message for any failed request. The server's `detail` wins
 * when it is a string (it is written for people); validation errors (422) are
 * flattened; otherwise a status-specific sentence, never a raw stack or URL.
 */
export function describeError(err, fallback = 'Something went wrong. Please try again.') {
  const status = err?.response?.status ?? err?.status
  const detail = err?.response?.data?.detail
  if (typeof detail === 'string' && detail) return detail
  if (Array.isArray(detail) && detail.length) {
    return detail.map((d) => d?.msg).filter(Boolean).join('; ') || fallback
  }
  if (status === 401) return 'Your session has expired. Please sign in again.'
  if (status === 403) return 'You do not have permission to do that.'
  if (status === 404) return 'That item no longer exists.'
  if (status === 429) return 'Too many requests. Wait a moment and try again.'
  if (status >= 500) return 'The server hit an error. Try again, and check the server logs if it persists.'
  if (!err?.response && (err?.code === 'ERR_NETWORK' || err?.message === 'Network Error')) {
    return 'Cannot reach the server. Check your connection and retry.'
  }
  return fallback
}

/** Maps a document/ingestion status to a tag tone. */
export function statusTone(status) {
  return { ready: 'good', processing: 'warn', failed: 'bad' }[status] || 'neutral'
}
