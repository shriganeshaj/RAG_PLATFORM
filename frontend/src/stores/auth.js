/**
 * Auth store — the signed-in user survives navigation between views instead of
 * being refetched per page.
 *
 * The session itself lives in HttpOnly cookies managed by the server; this store
 * holds only the user object returned by the API. Nothing is persisted in
 * localStorage, and no token is ever visible to JavaScript.
 */
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import api, { sessionState } from '@/api/client'

export const useAuthStore = defineStore('auth', () => {
  const user = ref(null)      // UserResponse from /api/auth/me, or null when signed out
  const loading = ref(true)   // true until the startup session check (initAuth) resolves

  const isAdmin = computed(() => Boolean(user.value?.is_admin))
  const isSuperAdmin = computed(() => user.value?.role === 'super_admin')

  let initPromise = null

  /**
   * Hydrate the user from GET /auth/me, once. The session cookie is sent
   * automatically; an expired access cookie is transparently refreshed by the API
   * client first. A 401 simply means "signed out" — no redirect happens here, so
   * there is no loop: the router guard sends unauthenticated visitors to /login.
   * Memoized: the router guard and main.js can both await it.
   */
  function initAuth() {
    if (!initPromise) {
      initPromise = (async () => {
        try {
          user.value = await api.me()
          sessionState.signedIn()
        } catch {
          user.value = null
        } finally {
          loading.value = false
        }
      })()
    }
    return initPromise
  }

  async function login(email, password) {
    const res = await api.login({ email, password })
    user.value = res.user
    sessionState.signedIn()
    return res.user
  }

  async function register(email, password, displayName) {
    const res = await api.register({ email, password, display_name: displayName })
    user.value = res.user
    sessionState.signedIn()
    return res.user
  }

  async function logout() {
    // Stop the client from trying to refresh the session while it is being torn
    // down (in-flight polling requests would otherwise race the logout).
    sessionState.signedOut()
    try {
      await api.logout()
    } catch {
      // The server session may already be gone (logout is idempotent); a failed
      // call (e.g. network down) must not trap the user in a signed-in UI.
    }
    user.value = null
  }

  /** The session was revoked or fully expired (refresh failed): drop local state. */
  function clearUser() {
    user.value = null
  }

  return { user, loading, isAdmin, isSuperAdmin, initAuth, login, register, logout, clearUser }
})
