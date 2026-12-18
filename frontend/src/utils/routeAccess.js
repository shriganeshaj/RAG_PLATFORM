/**
 * Route access decision, kept pure so it can be tested without a router.
 *
 * This is UX only. It decides which page to show; it protects nothing. Every API
 * call behind a page is authenticated and authorized by the server, so a user who
 * bypasses this guard sees an empty shell and 401/403 responses, never data.
 *
 * @returns {'allow' | 'login' | 'forbidden'}
 *   login      not signed in (carry the destination so sign-in can return to it)
 *   forbidden  signed in, but the role does not include this area
 */
export function accessDecision(meta, user) {
  if (meta?.public) return 'allow'
  if (!user) return 'login'
  if (meta?.requiresPlatform && user.role !== 'super_admin') return 'forbidden'
  if (meta?.requiresAdmin && !user.is_admin) return 'forbidden'
  return 'allow'
}

/** True for anything inside the admin console (the /admin area and its sign-in). */
export function isAdminPath(path) {
  return path === '/admin' || String(path || '').startsWith('/admin/')
}

/**
 * Where an anonymous visitor is sent to sign in. The admin console has its own
 * entrance, so someone who types an admin URL lands on the admin sign-in and not
 * on the regular one.
 */
export function loginPathFor(path) {
  return isAdminPath(path) ? '/admin/login' : '/login'
}

/** After admin sign-in: back to the admin page they wanted, otherwise the console home. */
export function adminLandingPath(requested) {
  return isAdminPath(requested) && requested !== '/admin/login' && !String(requested).startsWith('/admin/login?')
    ? requested
    : '/admin'
}
