/**
 * Sign out, then leave. Every screen that signs the user out goes through here so the
 * result is the same everywhere: the session ends on the server, local state is wiped,
 * and the person lands on a sign-in page instead of being parked on a page they can no
 * longer use (every page except the sign-in ones needs a session).
 */
import { useRouter } from 'vue-router'
import { useAdminCapsStore } from '@/stores/adminCaps'
import { useAuthStore } from '@/stores/auth'
import { loginPathFor } from '@/utils/routeAccess'

export async function signOutAndLeave(router) {
  const auth = useAuthStore()
  const adminCaps = useAdminCapsStore()
  // Decide where to go BEFORE signing out: someone leaving the admin console returns to
  // the console's entrance, everyone else to the regular sign-in.
  const destination = loginPathFor(router.currentRoute.value.path)
  try {
    await auth.logout() // swallows server errors itself; the catch below is the backstop
  } catch {
    // A failed sign-out call must not trap anyone signed in: leave regardless.
  } finally {
    adminCaps.reset()
    // No ?redirect: a deliberate sign-out should not silently return to the old page
    // for whoever signs in next on this device.
    await router.replace({ path: destination })
  }
}

/** For components: a ready-to-call sign-out bound to the current router. */
export function useSignOut() {
  const router = useRouter()
  return () => signOutAndLeave(router)
}
