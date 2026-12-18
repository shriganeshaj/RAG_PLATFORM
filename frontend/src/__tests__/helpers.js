import { flushPromises } from '@vue/test-utils'
import { vi } from 'vitest'
import { useAdminCapsStore } from '../stores/adminCaps'
import { useAuthStore } from '../stores/auth'

/** An axios-shaped failure, as the API client would raise it. */
export function httpError(status, detail) {
  const err = new Error(`Request failed with status code ${status}`)
  err.response = { status, data: detail === undefined ? {} : { detail } }
  return err
}

export const TENANT_ADMIN_CAPS = {
  loaded: true, role: 'admin', tenant_id: 'tenant_a', scope: 'tenant',
  can: {
    manage_users: true, assign_roles: ['user', 'viewer', 'manager'], create_users_in_other_tenants: false,
    view_audit: true, view_platform_telemetry: false, view_benchmarks: false, view_config: false,
    edit_mcp_thresholds: false, manage_documents: true,
  },
}

export const PLATFORM_CAPS = {
  loaded: true, role: 'super_admin', tenant_id: 'default', scope: 'platform',
  can: {
    manage_users: true, assign_roles: ['user', 'viewer', 'manager', 'admin'], create_users_in_other_tenants: true,
    view_audit: true, view_platform_telemetry: true, view_benchmarks: true, view_config: true,
    edit_mcp_thresholds: true, manage_documents: true,
  },
}

/** Signed in as an admin with the given API-shaped capabilities (see GET /admin/capabilities). */
export function signInAs(caps, user = { user_id: 'usr_me', email: 'me@example.com', role: caps.role, is_admin: true }) {
  const adminCaps = useAdminCapsStore()
  adminCaps.reset()
  adminCaps.$patch({
    loaded: caps.loaded, role: caps.role, tenantId: caps.tenant_id, scope: caps.scope, permissions: caps.can,
  })
  const auth = useAuthStore()
  auth.user = user
  auth.loading = false
}

/**
 * The auth store with its network actions stubbed out, for pages that sign people in/out.
 * Everything else on the store (user, getters) stays real.
 */
export function stubAuthActions() {
  const auth = useAuthStore()
  auth.user = null
  auth.loading = false
  return {
    auth,
    login: vi.spyOn(auth, 'login').mockResolvedValue(undefined),
    logout: vi.spyOn(auth, 'logout').mockResolvedValue(undefined),
    register: vi.spyOn(auth, 'register').mockResolvedValue(undefined),
  }
}

export async function settle() {
  await flushPromises()
  await flushPromises()
}

export const stubs = { global: { stubs: { teleport: true, RouterLink: { template: '<a><slot /></a>' } } } }
