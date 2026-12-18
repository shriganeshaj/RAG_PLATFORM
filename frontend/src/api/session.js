/**
 * Cookie-session helpers — pure, framework-free, unit-testable under plain node.
 *
 * The server owns the session via HttpOnly cookies (rag_session / rag_refresh);
 * JavaScript never sees or stores a token. The only cookie readable here is the
 * double-submit CSRF token `rag_csrf`, echoed back in `X-CSRF-Token` on unsafe
 * requests.
 */

export const CSRF_COOKIE = 'rag_csrf'
export const CSRF_HEADER = 'X-CSRF-Token'

const UNSAFE_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE'])

// Endpoints that must never trigger refresh-and-retry: a 401 from these means
// "bad credentials" / "session already over", not "access token expired".
const NO_REFRESH_PATHS = ['/auth/login', '/auth/register', '/auth/refresh', '/auth/logout']

export function isUnsafeMethod(method) {
  return UNSAFE_METHODS.has(String(method || 'GET').toUpperCase())
}

export function readCookie(name, cookieString) {
  const src = cookieString ?? (typeof document !== 'undefined' ? document.cookie : '')
  if (!src) return ''
  for (const part of src.split(';')) {
    const idx = part.indexOf('=')
    if (idx === -1) continue
    if (part.slice(0, idx).trim() === name) {
      const raw = part.slice(idx + 1).trim()
      try {
        return decodeURIComponent(raw)
      } catch {
        return raw
      }
    }
  }
  return ''
}

/**
 * Headers every API request needs on top of the browser-sent cookies. Shared by
 * the axios interceptor and the fetch-based SSE client so both authorize
 * identically. Returns {} for safe methods or when no CSRF cookie exists yet
 * (the very first login).
 */
export function authHeaders(method, cookieString) {
  if (!isUnsafeMethod(method)) return {}
  const token = readCookie(CSRF_COOKIE, cookieString)
  return token ? { [CSRF_HEADER]: token } : {}
}

export function statusOf(err) {
  return err?.response?.status ?? err?.status
}

/** True when a request URL (relative to the /api baseURL or absolute) is exempt from refresh-and-retry. */
export function skipsRefresh(url) {
  if (!url) return false
  const path = String(url).split('?')[0]
  return NO_REFRESH_PATHS.some((p) => path === p || path.endsWith(`/api${p}`))
}

/** Only same-app paths: one leading '/', never '//host' or '/\host'. */
export function safeRedirectPath(value, fallback = '/') {
  if (typeof value !== 'string') return fallback
  if (!value.startsWith('/') || value.startsWith('//') || value.startsWith('/\\')) return fallback
  // eslint-disable-next-line no-control-regex
  if (/[\u0000-\u001f\u007f\\]/.test(value)) return fallback
  return value
}

// ── Retry-After formatting ───────────────────────────────────────────────────

/** Seconds from a Retry-After header value (delta-seconds or HTTP-date), or null. */
export function parseRetryAfter(value, now = Date.now()) {
  if (value === undefined || value === null || value === '') return null
  const str = String(value).trim()
  if (/^\d+$/.test(str)) return Number(str)
  const when = Date.parse(str)
  if (Number.isNaN(when)) return null
  return Math.max(0, Math.ceil((when - now) / 1000))
}

export function humanWait(seconds) {
  const plural = (n, unit) => `${n} ${unit}${n === 1 ? '' : 's'}`
  if (seconds < 60) return plural(Math.max(1, Math.ceil(seconds)), 'second')
  if (seconds < 3600) return plural(Math.ceil(seconds / 60), 'minute')
  return plural(Math.ceil(seconds / 3600), 'hour')
}

export function retryAfterHeader(err) {
  const h = err?.response?.headers
  if (!h) return undefined
  return typeof h.get === 'function' ? h.get('retry-after') : h['retry-after']
}

/** "Too many attempts. Try again in 14 minutes." (falls back when no usable header). */
export function rateLimitMessage(err) {
  const secs = parseRetryAfter(retryAfterHeader(err))
  if (secs === null) return 'Too many attempts. Please wait a while and try again.'
  return `Too many attempts. Try again in ${humanWait(secs)}.`
}

export function isCsrfFailure(err) {
  const detail = err?.response?.data?.detail
  return statusOf(err) === 403 && typeof detail === 'string' && /csrf/i.test(detail)
}

// ── Single-flight refresh ────────────────────────────────────────────────────

/**
 * Coordinates "access token expired" recovery across concurrent requests.
 *
 *   refresh()        -> Promise; performs POST /auth/refresh. Rejects on failure.
 *   onExpired(err)   -> called at most once per failed refresh flight when the
 *                       session is definitively over (clear user, go to login).
 *   shouldExpire(err)-> optional; default: expire unless the failure looks
 *                       transient (no HTTP response / 5xx), so a network blip
 *                       does not sign the user out.
 *
 * recover(sentEpoch) is what a request that got a 401 awaits:
 *   - resolves  => cookies were refreshed; retry the original request once.
 *   - rejects   => give up (caller surfaces its original 401).
 * N concurrent callers share one refresh() call. A request that was sent
 * before the latest successful refresh (sentEpoch < epoch) just retries without
 * refreshing again. After a definitive failure the session is "ended" and later
 * 401s reject immediately (no refresh storm) until reset() is called by a
 * successful login/register/me.
 */
export function createSession({ refresh, onExpired, shouldExpire } = {}) {
  let inflight = null
  let epoch = 0
  let ended = false

  const defaultShouldExpire = (err) => {
    const s = statusOf(err)
    return s !== undefined && s < 500
  }
  const expire = shouldExpire || defaultShouldExpire

  function recover(sentEpoch = epoch) {
    if (ended) return Promise.reject(new Error('session-ended'))
    if (sentEpoch < epoch) return Promise.resolve()
    if (!inflight) {
      inflight = (async () => {
        try {
          await null // always yield once so `inflight` is assigned before finally can clear it
          await refresh()
          epoch += 1
        } catch (err) {
          if (expire(err)) {
            ended = true
            try {
              onExpired?.(err)
            } catch {
              // a faulty handler must not mask the refresh failure
            }
          }
          throw err
        } finally {
          inflight = null
        }
      })()
    }
    return inflight
  }

  return {
    recover,
    get epoch() {
      return epoch
    },
    get ended() {
      return ended
    },
    /** A fresh session exists (login/register/me succeeded). */
    reset() {
      ended = false
    },
    /** The session was ended deliberately (logout): stop trying to refresh. */
    markEnded() {
      ended = true
    },
  }
}
