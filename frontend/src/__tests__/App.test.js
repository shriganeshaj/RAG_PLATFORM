import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createRouter, createMemoryHistory } from 'vue-router'
import axios from 'axios'
import App from '../App.vue'
import { useAuthStore } from '../stores/auth'

const Page = { template: '<div class="page">page</div>' }

function makeRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      ...['/chat', '/collections', '/traces', '/metrics', '/eval-compare', '/mcp', '/account', '/analytics', '/usage']
        .map((path) => ({ path, component: Page })),
      { path: '/login', component: Page, meta: { public: true } },
      { path: '/admin', component: Page },
      { path: '/admin/users', component: Page },
    ],
  })
}

async function mountAt(path, { admin = false, role, tenant = 'acme_corp' } = {}) {
  const auth = useAuthStore()
  auth.user = {
    user_id: 'u1', email: 'me@example.com', display_name: 'Ganesha Jibhakate', tenant_id: tenant,
    role: role || (admin ? 'admin' : 'user'), is_admin: admin || role === 'super_admin',
  }
  auth.loading = false
  const router = makeRouter()
  router.push(path)
  await router.isReady()
  const wrapper = mount(App, {
    attachTo: document.body,
    global: { plugins: [router], stubs: { ProgressPanel: true } },
  })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  localStorage.clear()
  document.documentElement.removeAttribute('data-theme')
  document.documentElement.removeAttribute('style')
  vi.spyOn(axios, 'get').mockResolvedValue({ data: { status: 'ok' } })
})

afterEach(() => {
  vi.useRealTimers()
  document.body.innerHTML = ''
})

describe('App shell', () => {
  it('renders the sidebar, progress panel and routed page on a normal route', async () => {
    const w = await mountAt('/chat')
    expect(w.find('.shell').classes()).not.toContain('shell-bare')
    expect(w.find('aside.rail').exists()).toBe(true)
    expect(w.findAll('.rail-link').map((l) => l.text())).toEqual(['Query', 'Collections', 'Traces', 'Metrics', 'Evaluation', 'Guardrails'])
    expect(w.find('main.canvas .page').exists()).toBe(true)
    expect(w.findComponent({ name: 'ProgressPanel' }).exists()).toBe(true)
    w.unmount()
  })

  it('names the app and the tenant, and the user in the footer card', async () => {
    const w = await mountAt('/chat')
    expect(w.get('.rail-brand-name').text()).toBe('CONTROL PLANE')
    expect(w.get('.rail-brand-sub').text()).toBe('RAG · MCP · EVAL')
    expect(w.get('.tenant-name').text()).toBe('Acme Corp')
    expect(w.get('.uc-name').text()).toBe('Ganesha Jibhakate')
    expect(w.get('.uc-role').text()).toBe('User')
    expect(w.get('.uc-avatar').text()).toContain('GJ')
    w.unmount()
  })

  it('adds the admin section for an admin, with unbuilt entries shown but not clickable', async () => {
    const w = await mountAt('/chat', { admin: true })
    expect(w.findAll('.rail-nav-label').map((l) => l.text())).toEqual(['Admin'])
    const labels = w.findAll('.rail-link').map((l) => l.text().replace(/Soon$/, '').trim())
    expect(labels).toEqual(expect.arrayContaining(['Users', 'Tenants', 'API Keys', 'Audit Logs', 'Settings', 'System Health']))
    const tenants = w.findAll('.rail-link').find((l) => l.text().startsWith('Tenants'))
    expect(tenants.attributes('aria-disabled')).toBe('true')
    expect(tenants.element.tagName).toBe('SPAN')   // not an <a>: it goes nowhere
    const users = w.findAll('.rail-link').find((l) => l.text() === 'Users')
    expect(users.attributes('href')).toBe('/admin/users')
    w.unmount()
  })

  it('highlights only the admin entry for the page you are on (System Health is the overview alone)', async () => {
    const w = await mountAt('/admin/users', { admin: true })
    const active = w.findAll('.rail-link-active').map((l) => l.text())
    expect(active).toEqual(['Users'])
    w.unmount()
    const overview = await mountAt('/admin', { admin: true })
    expect(overview.findAll('.rail-link-active').map((l) => l.text())).toEqual(['System Health'])
  })

  it('opens Settings only for a platform administrator', async () => {
    const tenantAdmin = await mountAt('/chat', { admin: true })
    const s1 = tenantAdmin.findAll('.rail-link').find((l) => l.text() === 'Settings')
    expect(s1.attributes('aria-disabled')).toBe('true')
    tenantAdmin.unmount()

    const platform = await mountAt('/chat', { role: 'super_admin' })
    const s2 = platform.findAll('.rail-link').find((l) => l.text() === 'Settings')
    expect(s2.attributes('href')).toBe('/admin/config')
    platform.unmount()
  })

  it('omits the sidebar and progress panel on the public sign-in page only', async () => {
    const w = await mountAt('/login')
    expect(w.find('.shell').classes()).toContain('shell-bare')
    expect(w.find('aside.rail').exists()).toBe(false)
    expect(w.findComponent({ name: 'ProgressPanel' }).exists()).toBe(false)
    expect(w.find('main.canvas .page').exists()).toBe(true)
    w.unmount()
  })

  it.each(['/admin', '/admin/users'])('keeps the same sidebar and shell on the admin page %s', async (path) => {
    const w = await mountAt(path, { admin: true })
    expect(w.find('.shell').classes()).not.toContain('shell-bare')
    expect(w.find('aside.rail').exists()).toBe(true)
    expect(w.findComponent({ name: 'ProgressPanel' }).exists()).toBe(true)
    expect(w.find('main.canvas .page').exists()).toBe(true)
    w.unmount()
  })

  it('applies the saved theme and accent even on a sidebar-less route', async () => {
    localStorage.setItem('rag_theme', 'dark')
    localStorage.setItem('rag_accent', 'rose')
    const w = await mountAt('/login')
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark')
    expect(document.documentElement.style.getPropertyValue('--color-accent')).toBe('#c2185b')
    w.unmount()
  })

  it('starts light, and the switch flips and remembers the theme', async () => {
    const w = await mountAt('/chat')
    expect(document.documentElement.getAttribute('data-theme')).toBe('light')
    const toggle = w.get('.theme-toggle')
    expect(toggle.attributes('aria-checked')).toBe('false')
    await toggle.trigger('click')
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark')
    expect(localStorage.getItem('rag_theme')).toBe('dark')
    expect(w.get('.theme-toggle').attributes('aria-checked')).toBe('true')
    w.unmount()
  })

  it('collapses to icons and remembers it', async () => {
    const w = await mountAt('/chat')
    expect(w.find('.shell').classes()).not.toContain('shell-collapsed')
    await w.get('[data-test=collapse]').trigger('click')
    expect(w.get('.shell').classes()).toContain('shell-collapsed')
    expect(w.get('aside.rail').classes()).toContain('is-collapsed')
    expect(localStorage.getItem('rag_nav_collapsed')).toBe('1')
    await w.get('[data-test=collapse]').trigger('click')
    expect(w.get('.shell').classes()).not.toContain('shell-collapsed')
    w.unmount()
  })

  it('explains the tenant instead of pretending it can be switched', async () => {
    const w = await mountAt('/chat')
    expect(w.find('[data-test=tenant-pop]').exists()).toBe(false)
    await w.get('[data-test=tenant-btn]').trigger('click')
    expect(w.get('[data-test=tenant-pop]').text()).toMatch(/assigns it/i)
    expect(w.get('[data-test=tenant-pop]').text()).toContain('acme_corp')
    w.unmount()
  })

  it('the user menu carries the accent picker, the backend state and sign out', async () => {
    const w = await mountAt('/chat')
    await w.get('[data-test=user-card]').trigger('click')
    expect(w.find('[data-test=menu-backend]').classes()).toContain('is-up')
    expect(w.get('[data-test=menu-backend]').text()).toContain('Connected')

    await w.findAll('.swatch')[2].trigger('click')
    expect(localStorage.getItem('rag_accent')).toBe('emerald')
    expect(w.findAll('.swatch')[2].attributes('aria-checked')).toBe('true')
    w.unmount()
  })

  it('reports an unreachable backend when the health request fails', async () => {
    axios.get.mockRejectedValue(new Error('down'))
    const w = await mountAt('/chat')
    await w.get('[data-test=user-card]').trigger('click')
    expect(w.get('[data-test=menu-backend]').classes()).toContain('is-down')
    expect(w.get('[data-test=menu-backend]').text()).toContain('Unreachable')
    expect(w.get('.uc-dot').classes()).toContain('is-down')
    w.unmount()
  })

  it('closes the user menu on Escape and on an outside click', async () => {
    const w = await mountAt('/chat')
    await w.get('[data-test=user-card]').trigger('click')
    expect(w.find('[data-test=user-menu]').exists()).toBe(true)
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await flushPromises()
    expect(w.find('[data-test=user-menu]').exists()).toBe(false)

    await w.get('[data-test=user-card]').trigger('click')
    document.body.dispatchEvent(new Event('pointerdown', { bubbles: true }))
    await flushPromises()
    expect(w.find('[data-test=user-menu]').exists()).toBe(false)
    w.unmount()
  })
})
