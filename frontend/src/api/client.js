/**
 * The backend API as the app sees it: one default-exported object of endpoint
 * methods, plus the pieces components and stores need around it.
 *
 *   ./http         axios instance, cookie session, CSRF, silent refresh
 *   ./chatStream   streamChat — SSE over fetch (axios cannot stream in the browser)
 *   ./endpoints/*  the endpoint methods, grouped by domain
 */
import { analyticsApi } from './endpoints/analytics'
import { authApi } from './endpoints/auth'
import { chatApi } from './endpoints/chat'
import { collectionsApi } from './endpoints/collections'
import { guardrailsApi } from './endpoints/guardrails'
import { jobsApi } from './endpoints/jobs'
import { qualityApi } from './endpoints/quality'
import { session } from './http'

export { http, onSessionExpired } from './http'
export { streamChat } from './chatStream'

/** Called by the auth store after login/register/me succeed and after logout. */
export const sessionState = {
  signedIn: () => session.reset(),
  signedOut: () => session.markEnded(),
}

export default {
  ...collectionsApi,
  ...chatApi,
  ...jobsApi,
  ...qualityApi,
  ...analyticsApi,
  ...authApi,
  ...guardrailsApi,
}
