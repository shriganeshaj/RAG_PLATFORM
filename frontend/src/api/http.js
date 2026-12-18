/**
 * The configured axios instance shared by every API module: cookie session, CSRF header
 * and silent refresh. Endpoint modules import `http` from here; the app imports the
 * assembled API from ./client.
 */
import axios from 'axios'
import { authHeaders, createSession, skipsRefresh, statusOf } from './session'

// Authentication is a cookie session set by the server (HttpOnly rag_session /
// rag_refresh). No token is ever read, stored or sent from JavaScript. The one
// thing this module adds is the double-submit CSRF header on unsafe requests,
// and transparent recovery when the 15-minute access cookie expires.
export const http = axios.create({
  baseURL: '/api',
  headers: { 'Content-Type': 'application/json' },
  withCredentials: true,
})

// One shared session coordinator: N concurrent 401s -> one POST /auth/refresh.
export const session = createSession({
  refresh: () => http.post('/auth/refresh', null, { _skipRefresh: true }),
  onExpired: (err) => expiredHandler?.(err),
})

let expiredHandler = null
/** Register what happens when the session is definitively over (clear user, go to /login). */
export function onSessionExpired(fn) {
  expiredHandler = fn
}
/** Called by the auth store after login/register/me succeed and after logout. */
export const sessionState = {
  signedIn: () => session.reset(),
  signedOut: () => session.markEnded(),
}

http.interceptors.request.use((config) => {
  Object.assign(config.headers, authHeaders(config.method))
  // Remember which refresh generation this request was sent under, so a 401
  // that lands after a refresh already completed just retries.
  if (config._epoch === undefined) config._epoch = session.epoch
  return config
})

// 401 on an ordinary API call => access cookie expired: refresh once (shared),
// then retry the original request once. If refresh fails the session is over;
// the registered handler clears user state and routes to /login.
http.interceptors.response.use(
  (response) => response,
  async (error) => {
    const config = error?.config
    if (
      statusOf(error) !== 401 || !config || config._retried || config._skipRefresh || skipsRefresh(config.url)
    ) {
      return Promise.reject(error)
    }
    try {
      await session.recover(config._epoch)
    } catch {
      return Promise.reject(error) // surface the original 401
    }
    config._retried = true
    config._epoch = undefined
    return http.request(config)
  },
)
