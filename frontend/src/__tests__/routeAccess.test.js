import { describe, expect, it } from 'vitest'
import { accessDecision } from '../utils/routeAccess'

const user = { role: 'user', is_admin: false }
const tenantAdmin = { role: 'admin', is_admin: true }
const platformAdmin = { role: 'super_admin', is_admin: true }

describe('accessDecision', () => {
  it('lets anyone reach a public route', () => {
    expect(accessDecision({ public: true }, null)).toBe('allow')
  })

  it('sends an anonymous visitor to sign in', () => {
    expect(accessDecision({}, null)).toBe('login')
    expect(accessDecision({ requiresAdmin: true }, null)).toBe('login')
  })

  it('lets any signed-in user into an ordinary route', () => {
    expect(accessDecision({}, user)).toBe('allow')
  })

  it('refuses a non-admin on an admin route as forbidden, not login', () => {
    expect(accessDecision({ requiresAdmin: true }, user)).toBe('forbidden')
  })

  it('admits a tenant admin to admin routes but not platform routes', () => {
    expect(accessDecision({ requiresAdmin: true }, tenantAdmin)).toBe('allow')
    expect(accessDecision({ requiresAdmin: true, requiresPlatform: true }, tenantAdmin)).toBe('forbidden')
  })

  it('admits a platform admin everywhere', () => {
    expect(accessDecision({ requiresAdmin: true, requiresPlatform: true }, platformAdmin)).toBe('allow')
  })

  it('does not trust a role claim without the admin flag on admin routes', () => {
    expect(accessDecision({ requiresAdmin: true }, { role: 'admin', is_admin: false })).toBe('forbidden')
  })
})

import { adminLandingPath, isAdminPath, loginPathFor } from '../utils/routeAccess'

describe('admin entrance helpers', () => {
  it('recognises admin console paths and nothing that merely resembles them', () => {
    expect(isAdminPath('/admin')).toBe(true)
    expect(isAdminPath('/admin/users')).toBe(true)
    expect(isAdminPath('/admin/login')).toBe(true)
    expect(isAdminPath('/administrator')).toBe(false)
    expect(isAdminPath('/chat')).toBe(false)
    expect(isAdminPath(undefined)).toBe(false)
  })

  it('sends admin URLs to the admin sign-in and everything else to the regular one', () => {
    expect(loginPathFor('/admin/documents')).toBe('/admin/login')
    expect(loginPathFor('/admin')).toBe('/admin/login')
    expect(loginPathFor('/chat')).toBe('/login')
    expect(loginPathFor('/administrator')).toBe('/login')
  })

  it('lands an admin on the page they wanted inside the console, else the console home', () => {
    expect(adminLandingPath('/admin/audit')).toBe('/admin/audit')
    expect(adminLandingPath('/chat')).toBe('/admin')
    expect(adminLandingPath('/admin/login')).toBe('/admin')
    expect(adminLandingPath('/admin/login?redirect=/admin/users')).toBe('/admin')
    expect(adminLandingPath(undefined)).toBe('/admin')
  })
})
