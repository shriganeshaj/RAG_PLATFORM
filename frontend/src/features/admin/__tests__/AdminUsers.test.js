import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'

vi.mock('@/api/admin', () => ({
  adminApi: { users: vi.fn(), updateUser: vi.fn(), createUser: vi.fn(), revokeSessions: vi.fn() },
}))

import { adminApi } from '@/api/admin'
import AdminUsers from '@/features/admin/views/AdminUsers.vue'
import { PLATFORM_CAPS, TENANT_ADMIN_CAPS, httpError, settle, signInAs, stubs } from '@/__tests__/helpers'

const user = (over) => ({
  user_id: 'usr_1', email: 'a@x.com', display_name: 'A', role: 'user', is_active: true, tenant_id: 'tenant_a',
  created_at: '2026-10-01T00:00:00Z', last_active_at: null, ...over,
})
const page = (users, total = users.length) => ({ users, total, limit: 25, offset: 0 })

async function mountUsers(users = [user({})]) {
  adminApi.users.mockResolvedValue(page(users))
  const w = mount(AdminUsers, stubs)
  await settle()
  return w
}
const rows = (w) => w.findAll('[data-test=user-row]')

beforeEach(() => {
  signInAs(TENANT_ADMIN_CAPS)
})

describe('listing', () => {
  it('loads the first page and renders accounts', async () => {
    const w = await mountUsers([user({}), user({ user_id: 'usr_2', email: 'b@x.com', role: 'manager' })])
    expect(adminApi.users).toHaveBeenCalledWith({ limit: 25, offset: 0 })
    expect(rows(w)).toHaveLength(2)
    expect(w.text()).toContain('b@x.com')
  })

  it('searches and filters server-side, restarting from the first page', async () => {
    const w = await mountUsers()
    await w.get('[data-test=search]').setValue('  bob ')
    await w.get('select[aria-label="Filter by role"]').setValue('manager')
    await settle()
    expect(adminApi.users).toHaveBeenLastCalledWith({ limit: 25, offset: 0, q: 'bob', role: 'manager' })
    await w.get('select[aria-label="Filter by status"]').setValue('false')
    await settle()
    expect(adminApi.users).toHaveBeenLastCalledWith({ limit: 25, offset: 0, q: 'bob', role: 'manager', is_active: false })
  })

  it('pages through results', async () => {
    adminApi.users.mockResolvedValue(page([user({})], 60))
    const w = mount(AdminUsers, stubs)
    await settle()
    await w.findAll('.adm-pager button')[1].trigger('click')
    await settle()
    expect(adminApi.users).toHaveBeenLastCalledWith({ limit: 25, offset: 25 })
  })

  it('shows an empty state', async () => {
    const w = await mountUsers([])
    expect(w.get('[data-test=empty]').text()).toMatch(/no users match/i)
  })

  it('surfaces a failed load with the server message and retries', async () => {
    adminApi.users.mockRejectedValueOnce(httpError(403, 'Admin access required.'))
    const w = mount(AdminUsers, stubs)
    await settle()
    expect(w.get('[role=alert]').text()).toContain('Admin access required.')
    adminApi.users.mockResolvedValueOnce(page([user({})]))
    await w.get('[role=alert] button').trigger('click')
    await settle()
    expect(rows(w)).toHaveLength(1)
    expect(w.find('[role=alert]').exists()).toBe(false)
  })

  it('only shows the tenant column to a platform admin', async () => {
    const headers = (w) => w.findAll('th').map((th) => th.text())
    expect(headers(await mountUsers())).not.toContain('Tenant')
    signInAs(PLATFORM_CAPS)
    expect(headers(await mountUsers())).toContain('Tenant')
  })
})

describe('what a tenant admin is offered', () => {
  it('cannot assign admin and cannot touch admin or platform accounts', async () => {
    const w = await mountUsers([
      user({ user_id: 'u1', email: 'plain@x.com' }),
      user({ user_id: 'u2', email: 'adm@x.com', role: 'admin' }),
      user({ user_id: 'u3', email: 'root@x.com', role: 'super_admin' }),
    ])
    const [plain, admin, root] = rows(w)
    const options = plain.findAll('[data-test=role-select] option').map((o) => o.element.value)
    expect(options).toEqual(expect.arrayContaining(['user', 'manager', 'viewer']))
    expect(options).not.toContain('admin')
    expect(options).not.toContain('super_admin')
    expect(admin.find('[data-test=role-select]').exists()).toBe(false)
    expect(admin.text()).toContain('Protected')
    expect(root.text()).toContain('Protected')
  })

  it('protects the signed-in admin from changing their own account', async () => {
    const w = await mountUsers([user({ user_id: 'usr_me', email: 'me@example.com', role: 'admin' })])
    expect(rows(w)[0].text()).toContain('Your account')
    expect(rows(w)[0].find('button').exists()).toBe(false)
  })

  it('hides Add user when no role may be assigned', async () => {
    signInAs({ ...TENANT_ADMIN_CAPS, can: { ...TENANT_ADMIN_CAPS.can, assign_roles: [] } })
    expect((await mountUsers()).find('[data-test=open-create]').exists()).toBe(false)
  })
})

describe('what a platform admin is offered', () => {
  it('can manage tenant admins but never another platform admin', async () => {
    signInAs(PLATFORM_CAPS)
    const w = await mountUsers([
      user({ user_id: 'u2', email: 'adm@x.com', role: 'admin' }),
      user({ user_id: 'u3', email: 'root@x.com', role: 'super_admin' }),
    ])
    const [admin, root] = rows(w)
    expect(admin.find('[data-test=role-select]').exists()).toBe(true)
    expect(root.find('[data-test=role-select]').exists()).toBe(false)
  })
})

describe('confirmed actions', () => {
  it('asks before deactivating and does nothing on cancel', async () => {
    const w = await mountUsers()
    await w.get('[data-test=toggle-active]').trigger('click')
    expect(w.get('[role=dialog]').text()).toMatch(/deactivate account/i)
    expect(adminApi.updateUser).not.toHaveBeenCalled()
    await w.get('[data-test=cancel]').trigger('click')
    expect(w.find('[role=dialog]').exists()).toBe(false)
    expect(adminApi.updateUser).not.toHaveBeenCalled()
  })

  it('deactivates after confirmation, reloads and confirms to the user', async () => {
    adminApi.updateUser.mockResolvedValue({})
    const w = await mountUsers()
    await w.get('[data-test=toggle-active]').trigger('click')
    await w.get('[data-test=confirm]').trigger('click')
    await settle()
    expect(adminApi.updateUser).toHaveBeenCalledWith('usr_1', { is_active: false })
    expect(adminApi.users).toHaveBeenCalledTimes(2)
    expect(w.find('[role=dialog]').exists()).toBe(false)
    expect(w.get('[data-test=notice]').text()).toContain('deactivated')
  })

  it('keeps the dialog open and shows the server refusal', async () => {
    adminApi.updateUser.mockRejectedValue(httpError(403, 'Your role may not change this account.'))
    const w = await mountUsers()
    await w.get('[data-test=toggle-active]').trigger('click')
    await w.get('[data-test=confirm]').trigger('click')
    await settle()
    expect(w.get('[role=dialog] [role=alert]').text()).toContain('may not change this account')
    expect(w.find('[data-test=notice]').exists()).toBe(false)
  })

  it('confirms a role change naming both roles, and sends only the new role', async () => {
    adminApi.updateUser.mockResolvedValue({})
    const w = await mountUsers()
    await w.get('[data-test=role-select]').setValue('manager')
    expect(w.get('[role=dialog]').text()).toMatch(/User to Manager/)
    await w.get('[data-test=confirm]').trigger('click')
    await settle()
    expect(adminApi.updateUser).toHaveBeenCalledWith('usr_1', { role: 'manager' })
  })

  it('signs a user out everywhere only after confirmation', async () => {
    adminApi.revokeSessions.mockResolvedValue({})
    const w = await mountUsers()
    await w.get('[data-test=revoke]').trigger('click')
    expect(adminApi.revokeSessions).not.toHaveBeenCalled()
    await w.get('[data-test=confirm]').trigger('click')
    await settle()
    expect(adminApi.revokeSessions).toHaveBeenCalledWith('usr_1')
  })
})

describe('creating a user', () => {
  async function openCreate() {
    const w = await mountUsers()
    await w.get('[data-test=open-create]').trigger('click')
    return w
  }

  it('does not allow submitting an invalid email or short password', async () => {
    const w = await openCreate()
    const confirm = () => w.get('[data-test=confirm]')
    expect(confirm().attributes('disabled')).toBeDefined()
    await w.get('#cu-email').setValue('not-an-email')
    await w.get('#cu-pass').setValue('short')
    expect(confirm().attributes('disabled')).toBeDefined()
    expect(w.text()).toMatch(/valid email/i)
    expect(w.text()).toMatch(/at least 8/i)
  })

  it('only offers roles the admin may assign, and no tenant field for a tenant admin', async () => {
    const w = await openCreate()
    const roles = w.findAll('#cu-role option').map((o) => o.element.value)
    expect(roles).toEqual(['user', 'viewer', 'manager'])
    expect(w.find('#cu-tenant').exists()).toBe(false)
  })

  it('creates the account, closes and reloads', async () => {
    adminApi.createUser.mockResolvedValue({ email: 'new@x.com', role: 'manager' })
    const w = await openCreate()
    await w.get('#cu-email').setValue('new@x.com')
    await w.get('#cu-pass').setValue('A-long-password-1')
    await w.get('#cu-role').setValue('manager')
    await w.get('[data-test=confirm]').trigger('click')
    await settle()
    expect(adminApi.createUser).toHaveBeenCalledWith({
      email: 'new@x.com', password: 'A-long-password-1', role: 'manager', display_name: '',
    })
    expect(w.find('[role=dialog]').exists()).toBe(false)
    expect(w.get('[data-test=notice]').text()).toContain('new@x.com')
  })

  it('shows a server refusal (e.g. weak password) without losing the form', async () => {
    adminApi.createUser.mockRejectedValue(httpError(400, 'That password is too common. Choose a less guessable one.'))
    const w = await openCreate()
    await w.get('#cu-email').setValue('new@x.com')
    await w.get('#cu-pass').setValue('password123')
    await w.get('[data-test=confirm]').trigger('click')
    await settle()
    expect(w.get('[role=dialog] [role=alert]').text()).toContain('too common')
    expect(w.get('#cu-email').element.value).toBe('new@x.com')
  })

  it('lets a platform admin place the account in another tenant', async () => {
    signInAs(PLATFORM_CAPS)
    adminApi.createUser.mockResolvedValue({ email: 'n@x.com', role: 'user' })
    const w = await openCreate()
    await w.get('#cu-email').setValue('n@x.com')
    await w.get('#cu-pass').setValue('A-long-password-1')
    await w.get('#cu-tenant').setValue('tenant_b')
    await w.get('[data-test=confirm]').trigger('click')
    await settle()
    expect(adminApi.createUser).toHaveBeenCalledWith(expect.objectContaining({ tenant_id: 'tenant_b' }))
  })
})
