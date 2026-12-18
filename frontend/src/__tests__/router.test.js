import { beforeEach, describe, expect, it, vi } from 'vitest'

// The real route table and guard, with only the "who am I" call replaced: this is
// what a user typing a URL directly goes through.
async function boot(user) {
  vi.resetModules()
  vi.doMock('../api/client', async () => {
    const actual = await vi.importActual('../api/client')
    return {
      ...actual,
      default: {
        ...actual.default,
        me: async () => {
          if (!user) throw Object.assign(new Error('Unauthorized'), { response: { status: 401 } })
          return user
        },
      },
    }
  })
  // vi.resetModules() also reset Pinia: give the freshly imported copy an active instance.
  const { createPinia, setActivePinia } = await import('pinia')
  setActivePinia(createPinia())
  const { default: router } = await import('@/router/index')
  return router
}

const regular = { user_id: 'u1', email: 'u@x.com', role: 'user', is_admin: false }
const tenantAdmin = { user_id: 'u2', email: 'a@x.com', role: 'admin', is_admin: true }
const platformAdmin = { user_id: 'u3', email: 'r@x.com', role: 'super_admin', is_admin: true }

async function visit(user, path) {
  const router = await boot(user)
  await router.push(path)
  return router.currentRoute.value
}

beforeEach(() => {
  window.history.replaceState({}, '', '/')
})

describe('direct URL access: the app', () => {
  it('sends an anonymous visitor from an app page to the regular sign-in, remembering the destination', async () => {
    const route = await visit(null, '/chat')
    expect(route.path).toBe('/login')
    expect(route.query.redirect).toBe('/chat')
  })

  it('lets any signed-in user reach ordinary pages', async () => {
    expect((await visit(regular, '/collections')).path).toBe('/collections')
  })

  it('does not show the login page to someone already signed in', async () => {
    expect((await visit(regular, '/login')).path).toBe('/chat')
  })

  it('does not follow an off-site redirect after sign-in', async () => {
    const route = await visit(regular, '/login?redirect=//evil.example.com')
    expect(route.path).toBe('/chat')
  })

  it('shows a not-found page for an unknown URL', async () => {
    expect((await visit(regular, '/definitely/not/a/page')).name).toBe('not-found')
  })
})

describe('direct URL access: the admin console has its own entrance', () => {
  it.each(['/admin', '/admin/users', '/admin/config', '/admin/analytics', '/admin/documents'])(
    'sends an anonymous visitor from %s to the ADMIN sign-in, remembering the destination',
    async (path) => {
      const route = await visit(null, path)
      expect(route.path).toBe('/admin/login')
      expect(route.query.redirect).toBe(path)
    },
  )

  it.each([['/analytics', '/admin/analytics'], ['/usage', '/admin/usage']])(
    'keeps the old address %s working by moving it to %s',
    async (oldPath, newPath) => {
      expect((await visit(platformAdmin, oldPath)).path).toBe(newPath)
    },
  )

  it('sends an expired session on an admin page to the admin sign-in', async () => {
    const route = await visit(null, '/admin/documents')
    expect(route.path).toBe('/admin/login')
    expect(route.query.redirect).toBe('/admin/documents')
  })

  it('shows the admin sign-in to an anonymous visitor', async () => {
    const route = await visit(null, '/admin/login')
    expect(route.name).toBe('admin-login')
  })

  it('takes an already-signed-in admin straight past the admin sign-in, to where they were going', async () => {
    expect((await visit(tenantAdmin, '/admin/login')).path).toBe('/admin')
    expect((await visit(tenantAdmin, '/admin/login?redirect=/admin/audit')).path).toBe('/admin/audit')
  })

  it('does not bounce an admin to somewhere outside the console, or off-site', async () => {
    expect((await visit(tenantAdmin, '/admin/login?redirect=/chat')).path).toBe('/admin')
    expect((await visit(tenantAdmin, '/admin/login?redirect=//evil.example.com')).path).toBe('/admin')
  })

  it('keeps a signed-in NON-admin on the admin sign-in, so they can sign in as an admin', async () => {
    expect((await visit(regular, '/admin/login')).name).toBe('admin-login')
  })

  it.each(['/admin', '/admin/users', '/admin/documents', '/admin/rag', '/admin/audit', '/admin/config', '/admin/analytics', '/admin/usage'])(
    'shows a regular user a Forbidden page for %s, not the page and not a redirect to login',
    async (path) => {
      const route = await visit(regular, path)
      expect(route.name).toBe('forbidden')
      expect(route.query.from).toBe(path)
    },
  )

  it.each(['/admin', '/admin/users', '/admin/documents', '/admin/rag', '/admin/audit'])('lets a tenant admin into %s', async (path) => {
    expect((await visit(tenantAdmin, path)).path).toBe(path)
  })

  it.each(['/admin/config', '/admin/analytics', '/admin/usage'])('keeps platform-only %s away from a tenant admin', async (path) => {
    expect((await visit(tenantAdmin, path)).name).toBe('forbidden')
  })

  it.each(['/admin/config', '/admin/analytics', '/admin/usage', '/admin/users'])('lets a platform admin into %s', async (path) => {
    expect((await visit(platformAdmin, path)).path).toBe(path)
  })
})
