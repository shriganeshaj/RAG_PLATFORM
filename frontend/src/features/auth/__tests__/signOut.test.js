import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'

vi.mock('@/api/client', () => ({
  default: { listProgress: vi.fn(), cancelJob: vi.fn() }, http: {}, sessionState: {}, onSessionExpired: vi.fn(),
}))

import api from '@/api/client'
import ProgressPanel from '@/features/collections/components/ProgressPanel.vue'
import { signOutAndLeave } from '@/composables/useSignOut'
import { useAdminCapsStore } from '@/stores/adminCaps'
import { useAuthStore } from '@/stores/auth'
import AdminLoginView from '@/features/admin/views/AdminLoginView.vue'
import LoginView from '@/features/auth/views/LoginView.vue'
import { PLATFORM_CAPS, settle, signInAs, stubAuthActions } from '@/__tests__/helpers'

const blank = { template: '<div />' }
function makeRouter(start) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/login', component: LoginView }, { path: '/admin/login', component: AdminLoginView },
      { path: '/chat', component: blank }, { path: '/account', component: blank }, { path: '/admin/users', component: blank },
    ],
  })
  return router.push(start).then(() => router)
}

let logout
beforeEach(() => {
  vi.clearAllMocks()
  ;({ logout } = stubAuthActions())
})

describe('signing out always leaves the page', () => {
  it.each(['/chat', '/account'])('from %s (a page with no special route marker) goes to the sign-in', async (start) => {
    signInAs(PLATFORM_CAPS, { user_id: 'u', email: 'a@x.com', role: 'user', is_admin: false })
    logout.mockResolvedValue()
    const router = await makeRouter(start)
    await signOutAndLeave(router)
    expect(logout).toHaveBeenCalledTimes(1)
    expect(router.currentRoute.value.path).toBe('/login')
  })

  it('from the admin console goes to the admin sign-in, not the regular one', async () => {
    logout.mockResolvedValue()
    const router = await makeRouter('/admin/users')
    await signOutAndLeave(router)
    expect(router.currentRoute.value.path).toBe('/admin/login')
  })

  it('does not carry a ?redirect, so the next person signing in is not sent back to the old page', async () => {
    logout.mockResolvedValue()
    const router = await makeRouter('/chat')
    await signOutAndLeave(router)
    expect(router.currentRoute.value.query.redirect).toBeUndefined()
  })

  it('forgets the admin permissions it had loaded', async () => {
    signInAs(PLATFORM_CAPS)
    logout.mockResolvedValue()
    const router = await makeRouter('/admin/users')
    const adminCaps = useAdminCapsStore()
    expect(adminCaps.loaded).toBe(true)
    await signOutAndLeave(router)
    expect(adminCaps.loaded).toBe(false)
    expect(adminCaps.permissions).toEqual({})
  })

  it('still leaves the page if ending the session throws', async () => {
    logout.mockRejectedValue(new Error('offline'))
    const router = await makeRouter('/chat')
    await signOutAndLeave(router).catch(() => {})
    expect(router.currentRoute.value.path).toBe('/login')
  })
})

describe('the expiry explanation', () => {
  async function mountLogin(component, path) {
    const router = await makeRouter(path)
    const w = mount(component, { global: { plugins: [router] } })
    await settle()
    return w
  }

  it('is shown on the regular sign-in when the session expired, and not otherwise', async () => {
    const expired = await mountLogin(LoginView, '/login?reason=expired&redirect=/chat')
    expect(expired.get('[data-test=expired-note]').text()).toMatch(/session expired/i)
    const plain = await mountLogin(LoginView, '/login')
    expect(plain.find('[data-test=expired-note]').exists()).toBe(false)
  })

  it('is shown on the admin sign-in too', async () => {
    const expired = await mountLogin(AdminLoginView, '/admin/login?reason=expired')
    expect(expired.get('[data-test=expired-note]').text()).toMatch(/session expired/i)
    const plain = await mountLogin(AdminLoginView, '/admin/login')
    expect(plain.find('[data-test=expired-note]').exists()).toBe(false)
  })
})

describe('background polling after sign-out', () => {
  async function mountPanel() {
    const router = await makeRouter('/chat')
    const w = mount(ProgressPanel, { global: { plugins: [router], stubs: { transition: false } } })
    await settle()
    return w
  }

  it('does not ask the server for jobs when nobody is signed in', async () => {
    useAuthStore().user = null
    api.listProgress.mockResolvedValue({ jobs: [] })
    const w = await mountPanel()
    expect(api.listProgress).not.toHaveBeenCalled()
    w.unmount()
  })

  it('does ask when someone is signed in', async () => {
    useAuthStore().user = { user_id: 'u' }
    api.listProgress.mockResolvedValue({ jobs: [] })
    const w = await mountPanel()
    expect(api.listProgress).toHaveBeenCalled()
    w.unmount()
  })
})
