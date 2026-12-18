import { describe, expect, it, vi } from 'vitest'
import { flushPromises } from '@vue/test-utils'

const settle = async () => { await flushPromises(); await flushPromises() }

describe('session expiry (real router and auth store)', () => {
  // The real router, with the API client's expiry hook captured so the test can fire it.
  async function bootRouter(user) {
    vi.resetModules() // a fresh router (and Pinia) per scenario
    let expired
    vi.doMock('../api/client', async () => {
      const actual = await vi.importActual('../api/client')
      return {
        ...actual,
        default: { ...actual.default, me: async () => user },
        onSessionExpired: (fn) => { expired = fn },
      }
    })
    const { createPinia, setActivePinia } = await import('pinia')
    setActivePinia(createPinia())
    const { default: router } = await import('@/router/index')
    const store = (await import('../stores/auth')).useAuthStore()
    await router.push('/collections')
    return { router, expired: () => expired(), store }
  }

  it('sends an app page to the regular sign-in with the destination and the reason', async () => {
    const { router, expired, store } = await bootRouter({ user_id: 'u', email: 'u@x.com', role: 'user', is_admin: false })
    expired()
    // Views are loaded on demand, so wait for the navigation to land.
    await vi.waitFor(() => expect(router.currentRoute.value.path).toBe('/login'), { timeout: 10000 })
    expect(store.user).toBeNull()
    const route = router.currentRoute.value
    expect(route.path).toBe('/login')
    expect(route.query.redirect).toBe('/collections')
    expect(route.query.reason).toBe('expired')
  })

  it('sends an admin page to the admin sign-in with the reason', async () => {
    const { router, expired } = await bootRouter({ user_id: 'u', email: 'a@x.com', role: 'admin', is_admin: true })
    await router.push('/admin/users')
    expired()
    // The admin sign-in page is loaded on demand, so wait for the navigation to land.
    await vi.waitFor(() => expect(router.currentRoute.value.path).toBe('/admin/login'), { timeout: 10000 })
    const route = router.currentRoute.value
    expect(route.path).toBe('/admin/login')
    expect(route.query.redirect).toBe('/admin/users')
    expect(route.query.reason).toBe('expired')
  })
})

