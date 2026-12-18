/**
 * Navigation guards. The checks here are UX only — the server enforces
 * authentication and the admin role on every API call.
 */
import { onSessionExpired } from '@/api/client'
import { safeRedirectPath } from '@/api/session'
import { useAdminCapsStore } from '@/stores/adminCaps'
import { useAuthStore } from '@/stores/auth'
import { accessDecision, adminLandingPath, loginPathFor } from '@/utils/routeAccess'

export function installGuards(router) {
  // Wait (once) for the startup GET /auth/me hydration, then guard.
  router.beforeEach(async (to) => {
    const auth = useAuthStore()
    await auth.initAuth()

    if (to.meta.public) {
      // Admin entrance: only an admin skips it (anyone else stays to sign in as one).
      if (to.meta.adminLogin) {
        if (auth.user?.is_admin) return adminLandingPath(safeRedirectPath(to.query.redirect, '/admin'))
        return true
      }
      // Already signed in: skip the login/register screens, honoring ?redirect=.
      if (auth.user) {
        const target = safeRedirectPath(to.query.redirect, '/chat')
        return /^\/(login|register)(\/|\?|#|$)/.test(target) ? '/chat' : target
      }
      return true
    }

    const decision = accessDecision(to.meta, auth.user)
    if (decision === 'login') {
      useAdminCapsStore().reset()
      return { path: loginPathFor(to.path), query: { redirect: to.fullPath } }
    }
    // Signed in but lacking the role is a permission problem, not an authentication
    // one: say so on a Forbidden page rather than bouncing to an unrelated screen
    // or back to /login.
    if (decision === 'forbidden') {
      return { name: 'forbidden', query: { from: to.fullPath } }
    }
    return true
  })

  // The API client reports a definitively dead session (refresh failed, e.g. the
  // refresh token was revoked or expired). Clear local state and route to /login
  // through the router so in-memory app state is not discarded by a page reload.
  onSessionExpired(() => {
    const auth = useAuthStore()
    auth.clearUser()
    useAdminCapsStore().reset()
    if (auth.loading) return // startup hydration: the first guard run redirects
    const current = router.currentRoute.value
    if (current.meta.public) return
    // reason=expired lets the sign-in page explain why the person is back there.
    router.replace({ path: loginPathFor(current.path), query: { redirect: current.fullPath, reason: 'expired' } })
  })
}
