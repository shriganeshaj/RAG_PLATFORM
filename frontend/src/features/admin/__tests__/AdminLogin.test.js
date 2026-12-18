import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'

vi.mock('@/api/admin', () => ({ adminApi: { capabilities: vi.fn() } }))

import { adminApi } from '@/api/admin'
import { useAdminCapsStore } from '@/stores/adminCaps'
import AdminLayout from '@/features/admin/views/AdminLayout.vue'
import AdminLoginView from '@/features/admin/views/AdminLoginView.vue'
import LoginView from '@/features/auth/views/LoginView.vue'
import { PLATFORM_CAPS, TENANT_ADMIN_CAPS, httpError, settle, stubAuthActions } from '@/__tests__/helpers'

const blank = { template: '<div />' }
async function mountAt(component, path, props = {}) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/admin/login', component: AdminLoginView }, { path: '/login', component: LoginView },
      { path: '/admin', component: blank }, { path: '/admin/audit', component: blank }, { path: '/chat', component: blank },
    ],
  })
  await router.push(path)
  const w = mount(component, { props, global: { plugins: [router], stubs: { RouterView: blank } } })
  await settle()
  return { w, router }
}
const fill = async (w, email, password) => {
  await w.get('#al-email').setValue(email)
  await w.get('#al-password').setValue(password)
}
const submit = async (w) => {
  await w.get('form').trigger('submit')
  await settle()
}

let auth, login, logout
beforeEach(() => {
  vi.clearAllMocks()
  ;({ auth, login, logout } = stubAuthActions())
})

describe('admin sign-in page', () => {
  it('is unmistakably the admin console, and offers no sign-up, SSO or self-service reset', async () => {
    const { w } = await mountAt(AdminLoginView, '/admin/login')
    expect(w.get('h1').text()).toBe('Administrator sign-in')
    expect(w.text()).toContain('ADMIN CONSOLE')
    expect(w.text()).toMatch(/authorized personnel only/i)
    expect(w.text()).not.toMatch(/sign up|create account|forgot password|continue with/i)
  })

  it('links back to the regular sign-in for everyone else', async () => {
    const { w } = await mountAt(AdminLoginView, '/admin/login')
    expect(w.get('[data-test=to-user-login]').attributes('href')).toBe('/login')
  })

  it('validates before calling the server', async () => {
    const { w } = await mountAt(AdminLoginView, '/admin/login')
    await submit(w)
    expect(login).not.toHaveBeenCalled()
    expect(w.get('[data-test=email-error]').text()).toMatch(/enter your admin email/i)
    expect(w.get('[data-test=password-error]').text()).toMatch(/enter your password/i)
    await fill(w, 'nope', 'x')
    await submit(w)
    expect(w.get('[data-test=email-error]').text()).toMatch(/valid email/i)
  })

  it('toggles password visibility accessibly', async () => {
    const { w } = await mountAt(AdminLoginView, '/admin/login')
    const toggle = w.get('[data-test=toggle-password]')
    expect(w.get('#al-password').attributes('type')).toBe('password')
    await toggle.trigger('click')
    expect(w.get('#al-password').attributes('type')).toBe('text')
    expect(toggle.attributes('aria-pressed')).toBe('true')
  })

  it('signs an admin in and lands on the console', async () => {
    login.mockResolvedValue({ email: 'root@x.com', role: 'super_admin', is_admin: true })
    const { w, router } = await mountAt(AdminLoginView, '/admin/login')
    await fill(w, 'root@x.com', 'secret-pass')
    await submit(w)
    expect(login).toHaveBeenCalledWith('root@x.com', 'secret-pass')
    expect(logout).not.toHaveBeenCalled()
    expect(router.currentRoute.value.path).toBe('/admin')
  })

  it('returns an admin to the console page they were heading to', async () => {
    login.mockResolvedValue({ is_admin: true })
    const { w, router } = await mountAt(AdminLoginView, '/admin/login?redirect=/admin/audit')
    await fill(w, 'root@x.com', 'secret-pass')
    await submit(w)
    expect(router.currentRoute.value.path).toBe('/admin/audit')
  })

  it('never redirects outside the console after sign-in', async () => {
    login.mockResolvedValue({ is_admin: true })
    const { w, router } = await mountAt(AdminLoginView, '/admin/login?redirect=//evil.example.com')
    await fill(w, 'root@x.com', 'secret-pass')
    await submit(w)
    expect(router.currentRoute.value.path).toBe('/admin')
  })

  it('signs a correct-password NON-admin straight back out and explains why', async () => {
    login.mockResolvedValue({ email: 'user@x.com', role: 'user', is_admin: false })
    logout.mockResolvedValue()
    const { w, router } = await mountAt(AdminLoginView, '/admin/login')
    await fill(w, 'user@x.com', 'secret-pass')
    await submit(w)
    expect(logout).toHaveBeenCalledTimes(1)
    expect(w.get('[data-test=form-error]').text()).toMatch(/not an administrator/i)
    expect(router.currentRoute.value.path).toBe('/admin/login')
    expect(w.get('#al-password').element.value).toBe('')
  })

  it.each([
    [401, undefined, /incorrect email or password/i],
    [403, 'This account is disabled.', /disabled/i],
    [500, undefined, /server had a problem/i],
  ])('explains a %s from the server', async (status, detail, pattern) => {
    login.mockRejectedValue(httpError(status, detail))
    const { w } = await mountAt(AdminLoginView, '/admin/login')
    await fill(w, 'root@x.com', 'secret-pass')
    await submit(w)
    expect(w.get('[data-test=form-error]').text()).toMatch(pattern)
    expect(w.get('[data-test=form-error]').attributes('role')).toBe('alert')
  })

  it('explains a network failure', async () => {
    login.mockRejectedValue(Object.assign(new Error('Network Error'), { code: 'ERR_NETWORK' }))
    const { w } = await mountAt(AdminLoginView, '/admin/login')
    await fill(w, 'root@x.com', 'secret-pass')
    await submit(w)
    expect(w.get('[data-test=form-error]').text()).toMatch(/can't reach the server/i)
  })

  it('ignores a double submit while signing in', async () => {
    let finish
    login.mockReturnValue(new Promise((resolve) => { finish = resolve }))
    const { w } = await mountAt(AdminLoginView, '/admin/login')
    await fill(w, 'root@x.com', 'secret-pass')
    await w.get('form').trigger('submit')
    await w.get('form').trigger('submit')
    expect(login).toHaveBeenCalledTimes(1)
    expect(w.get('[data-test=submit]').attributes('disabled')).toBeDefined()
    finish({ is_admin: true })
  })

  it('tells a signed-in non-admin why they are seeing the form', async () => {
    auth.user = { email: 'user@x.com', role: 'user', is_admin: false }
    const { w } = await mountAt(AdminLoginView, '/admin/login')
    expect(w.get('[data-test=signed-in-note]').text()).toMatch(/user@x\.com.*isn't an administrator/i)
  })

  it('shows no such note to an anonymous visitor', async () => {
    const { w } = await mountAt(AdminLoginView, '/admin/login')
    expect(w.find('[data-test=signed-in-note]').exists()).toBe(false)
  })
})

describe('regular sign-in', () => {
  it('points administrators to their own entrance', async () => {
    const { w } = await mountAt(LoginView, '/login')
    expect(w.get('[data-test=admin-link]').attributes('href')).toBe('/admin/login')
  })
})

describe('admin console shell', () => {
  async function mountConsole(caps = PLATFORM_CAPS, user = { email: 'root@x.com', role: 'super_admin', is_admin: true }) {
    auth.user = user
    adminApi.capabilities.mockResolvedValue({ role: caps.role, tenant_id: caps.tenant_id, scope: caps.scope, can: caps.can })
    return mountAt(AdminLayout, '/admin')
  }

  it('lives inside the app: a one-line ADMIN context with the scope, not a second header of its own', async () => {
    const { w } = await mountConsole()
    expect(w.get('[data-test=admin-badge]').text()).toBe('ADMIN')
    expect(w.get('[data-test=scope]').text()).toBe('Platform · all tenants')
    // sign-out, the account menu and the way back to the app belong to the app's own rail
    expect(w.find('header').exists()).toBe(false)
    expect(w.find('[data-test=sign-out]').exists()).toBe(false)
    expect(w.find('[data-test=open-app]').exists()).toBe(false)
    expect(w.text()).not.toMatch(/ragspace/i)
  })

  it('puts platform telemetry inside the console for a platform admin only', async () => {
    const platform = await mountConsole(PLATFORM_CAPS)
    const hrefs = platform.w.findAll('.adm-nav-link').map((a) => a.attributes('href'))
    expect(hrefs).toEqual(expect.arrayContaining(['/admin/analytics', '/admin/usage']))

    useAdminCapsStore().reset()
    const tenant = await mountConsole(TENANT_ADMIN_CAPS, { email: 'a@x.com', role: 'admin', is_admin: true })
    expect(tenant.w.findAll('.adm-nav-link').map((a) => a.attributes('href'))).not.toContain('/admin/analytics')
  })
})
