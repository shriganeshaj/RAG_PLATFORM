<template>
  <div>
    <div class="adm-head">
      <div>
        <h1 class="adm-title">Users</h1>
        <p class="adm-sub">
          {{ isPlatformScope
            ? 'Accounts across every tenant. You can assign any role except platform admin, which is provisioned out of band.'
            : `Accounts in your tenant (${caps.tenantId}). You can manage users, managers and viewers.` }}
          The server checks every change.
        </p>
      </div>
      <div class="adm-toolbar">
        <button type="button" class="adm-btn" :disabled="loading" @click="reload">Refresh</button>
        <button v-if="canCreate" type="button" class="adm-btn adm-btn-primary" data-test="open-create" @click="openCreate">
          Add user
        </button>
      </div>
    </div>

    <form class="adm-filters" role="search" @submit.prevent="applyFilters">
      <input
        v-model="filters.q" type="search" class="adm-input" placeholder="Search name or email" aria-label="Search users"
        data-test="search"
      />
      <select v-model="filters.role" class="adm-select" aria-label="Filter by role" @change="applyFilters">
        <option value="">All roles</option>
        <option v-for="r in ALL_ROLES" :key="r" :value="r">{{ roleLabel(r) }}</option>
      </select>
      <select v-model="filters.active" class="adm-select" aria-label="Filter by status" @change="applyFilters">
        <option value="">Any status</option>
        <option value="true">Active</option>
        <option value="false">Disabled</option>
      </select>
      <button type="submit" class="adm-btn">Search</button>
    </form>

    <p v-if="notice" class="adm-banner adm-banner-ok" role="status" data-test="notice">{{ notice }}</p>

    <StateBlock
      :loading="loading" :error="error" :has-data="Boolean(data)"
      :empty="Boolean(data) && !data.users.length" empty-text="No users match these filters."
      loading-text="Loading users…" @retry="reload"
    >
      <template v-if="data">
        <div class="adm-table-wrap">
          <table class="adm-table">
            <thead>
              <tr>
                <th scope="col">User</th><th scope="col">Role</th><th scope="col">Status</th>
                <th v-if="isPlatformScope" scope="col">Tenant</th>
                <th scope="col">Registered</th><th scope="col">Last active</th><th scope="col">Actions</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="u in data.users" :key="u.user_id" :class="{ 'adm-row-off': !u.is_active }" data-test="user-row">
                <td>
                  <div>{{ u.display_name || u.email }} <span v-if="isSelf(u)" class="adm-tag">you</span></div>
                  <div class="adm-mono adm-muted">{{ u.email }}</div>
                </td>
                <td><span class="adm-tag" :class="u.role === 'super_admin' || u.role === 'admin' ? 'adm-tag-accent' : ''">{{ roleLabel(u.role) }}</span></td>
                <td><span class="adm-tag" :class="u.is_active ? 'adm-tag-good' : 'adm-tag-bad'">{{ u.is_active ? 'active' : 'disabled' }}</span></td>
                <td v-if="isPlatformScope" class="adm-mono">{{ u.tenant_id }}</td>
                <td class="adm-muted">{{ fmtDate(u.created_at) }}</td>
                <td class="adm-muted">{{ fmtDate(u.last_active_at) }}</td>
                <td>
                  <div v-if="canManage(u)" class="adm-actions">
                    <select
                      class="adm-select" :value="u.role" :aria-label="`Role for ${u.email}`" data-test="role-select"
                      @change="askRole(u, $event)"
                    >
                      <option v-for="r in roleOptionsFor(u)" :key="r" :value="r">{{ roleLabel(r) }}</option>
                    </select>
                    <button
                      type="button" class="adm-btn adm-btn-sm" :class="u.is_active ? 'adm-btn-danger-ghost' : ''"
                      data-test="toggle-active" @click="askActive(u)"
                    >{{ u.is_active ? 'Deactivate' : 'Activate' }}</button>
                    <button type="button" class="adm-btn adm-btn-sm adm-btn-danger-ghost" data-test="revoke" @click="askRevoke(u)">
                      Sign out everywhere
                    </button>
                  </div>
                  <span v-else class="adm-muted">{{ isSelf(u) ? 'Your account' : 'Protected' }}</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <PaginationBar :total="data.total" :limit="limit" :offset="offset" :disabled="loading" @update:offset="goto" />
      </template>
    </StateBlock>

    <!-- Sensitive-action confirmation (role change, deactivate/activate, sign-out). -->
    <ConfirmDialog
      :open="Boolean(pending)" :title="pending?.title || ''" :message="pending?.message || ''"
      :confirm-label="pending?.confirmLabel || 'Confirm'" :danger="pending?.danger" :busy="busy" :error="actionError"
      @confirm="runPending" @cancel="closePending"
    />

    <!-- Create user -->
    <ConfirmDialog
      :open="createOpen" title="Add user" confirm-label="Create account" busy-label="Creating…"
      :busy="busy" :error="actionError" :confirm-disabled="!createValid" @confirm="submitCreate" @cancel="createOpen = false"
    >
      <div class="adm-field">
        <label for="cu-email">Email</label>
        <input id="cu-email" v-model.trim="form.email" type="email" class="adm-input" autocomplete="off" required />
        <span v-if="formErrors.email" class="adm-field-error">{{ formErrors.email }}</span>
      </div>
      <div class="adm-field">
        <label for="cu-name">Display name (optional)</label>
        <input id="cu-name" v-model.trim="form.display_name" type="text" class="adm-input" maxlength="120" />
      </div>
      <div class="adm-field">
        <label for="cu-pass">Initial password</label>
        <div class="adm-actions">
          <input
            id="cu-pass" v-model="form.password" :type="showPassword ? 'text' : 'password'" class="adm-input" style="flex: 1"
            autocomplete="new-password" required aria-describedby="cu-pass-help"
          />
          <button type="button" class="adm-btn adm-btn-sm" :aria-pressed="showPassword" @click="showPassword = !showPassword">
            {{ showPassword ? 'Hide' : 'Show' }}
          </button>
        </div>
        <span id="cu-pass-help" class="adm-help">At least 8 characters. Share it securely; the user should change it after signing in.</span>
        <span v-if="formErrors.password" class="adm-field-error">{{ formErrors.password }}</span>
      </div>
      <div class="adm-field">
        <label for="cu-role">Role</label>
        <select id="cu-role" v-model="form.role" class="adm-select">
          <option v-for="r in createRoles" :key="r" :value="r">{{ roleLabel(r) }}</option>
        </select>
      </div>
      <div v-if="can('create_users_in_other_tenants')" class="adm-field">
        <label for="cu-tenant">Tenant (blank = your own)</label>
        <input id="cu-tenant" v-model.trim="form.tenant_id" type="text" class="adm-input" maxlength="64" />
      </div>
    </ConfirmDialog>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import ConfirmDialog from '@/features/admin/components/ConfirmDialog.vue'
import PaginationBar from '@/features/admin/components/PaginationBar.vue'
import StateBlock from '@/features/admin/components/StateBlock.vue'
import { adminApi } from '@/api/admin'
import { useAsyncData } from '@/composables/useAsyncData'
import { storeToRefs } from 'pinia'
import { useAdminCapsStore } from '@/stores/adminCaps'
import { useAuthStore } from '@/stores/auth'
import { describeError, fmtDate, roleLabel } from '@/utils/adminFormat'

const auth = useAuthStore()
const caps = useAdminCapsStore()
const { isPlatformScope } = storeToRefs(caps)
const { can } = caps

const ALL_ROLES = ['super_admin', 'admin', 'manager', 'user', 'viewer']
const ORDINARY = ['user', 'manager', 'viewer']
const limit = 25

const filters = reactive({ q: '', role: '', active: '' })
const offset = ref(0)
const notice = ref('')

const { data, loading, error, run } = useAsyncData((params) => adminApi.users(params))

function params() {
  const p = { limit, offset: offset.value }
  if (filters.q.trim()) p.q = filters.q.trim()
  if (filters.role) p.role = filters.role
  if (filters.active) p.is_active = filters.active === 'true'
  return p
}
const reload = () => run(params())
function applyFilters() { offset.value = 0; reload() }
function goto(next) { offset.value = next; reload() }

// ── Who may be changed, and to what. Mirrors the server's rules so the UI offers
// only what will be accepted; a stale or hand-built request still gets a 403.
const assignable = computed(() => caps.permissions.assign_roles || [])
const canCreate = computed(() => assignable.value.length > 0)
const createRoles = computed(() => assignable.value)
const isSelf = (u) => auth.user?.user_id === u.user_id
function canManage(u) {
  if (isSelf(u) || u.role === 'super_admin') return false
  if (u.role === 'admin') return caps.role === 'super_admin'
  return ORDINARY.includes(u.role) && assignable.value.length > 0
}
function roleOptionsFor(u) {
  const options = new Set([...assignable.value, u.role])
  return ALL_ROLES.filter((r) => options.has(r) && (r !== 'super_admin' || u.role === 'super_admin'))
}

// ── Confirmed actions ──────────────────────────────────────────────────────
const pending = ref(null)
const busy = ref(false)
const actionError = ref('')

function closePending() { if (!busy.value) { pending.value = null; actionError.value = '' } }

function askRole(u, event) {
  const next = event.target.value
  event.target.value = u.role // snap back until confirmed
  if (next === u.role) return
  pending.value = {
    title: 'Change role',
    message: `Change ${u.email} from ${roleLabel(u.role)} to ${roleLabel(next)}? This changes what they can access immediately.`,
    confirmLabel: 'Change role',
    danger: next === 'admin' || u.role === 'admin',
    action: () => adminApi.updateUser(u.user_id, { role: next }),
    done: `${u.email} is now ${roleLabel(next)}.`,
  }
}
function askActive(u) {
  const deactivate = u.is_active
  pending.value = {
    title: deactivate ? 'Deactivate account' : 'Activate account',
    message: deactivate
      ? `${u.email} will be signed out and unable to sign in until reactivated. Their data is kept.`
      : `${u.email} will be able to sign in again.`,
    confirmLabel: deactivate ? 'Deactivate' : 'Activate',
    danger: deactivate,
    action: () => adminApi.updateUser(u.user_id, { is_active: !u.is_active }),
    done: `${u.email} ${deactivate ? 'deactivated' : 'activated'}.`,
  }
}
function askRevoke(u) {
  pending.value = {
    title: 'Sign out everywhere',
    message: `End every active session for ${u.email}. They will have to sign in again on every device.`,
    confirmLabel: 'Sign out everywhere',
    danger: true,
    action: () => adminApi.revokeSessions(u.user_id),
    done: `${u.email} was signed out everywhere.`,
  }
}
async function runPending() {
  const current = pending.value
  if (!current) return
  busy.value = true
  actionError.value = ''
  try {
    await current.action()
    notice.value = current.done
    pending.value = null
    await reload()
  } catch (e) {
    actionError.value = describeError(e)
  } finally {
    busy.value = false
  }
}

// ── Create ─────────────────────────────────────────────────────────────────
const createOpen = ref(false)
const showPassword = ref(false)
const form = reactive({ email: '', display_name: '', password: '', role: 'user', tenant_id: '' })
const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/
const formErrors = computed(() => ({
  email: form.email && !EMAIL_RE.test(form.email) ? 'Enter a valid email address.' : '',
  password: form.password && form.password.length < 8 ? 'Use at least 8 characters.' : '',
}))
const createValid = computed(() => EMAIL_RE.test(form.email) && form.password.length >= 8 && Boolean(form.role))

function openCreate() {
  Object.assign(form, { email: '', display_name: '', password: '', role: createRoles.value.includes('user') ? 'user' : createRoles.value[0], tenant_id: '' })
  showPassword.value = false
  actionError.value = ''
  createOpen.value = true
}
async function submitCreate() {
  if (!createValid.value) return
  busy.value = true
  actionError.value = ''
  try {
    const payload = { email: form.email, password: form.password, role: form.role, display_name: form.display_name }
    if (form.tenant_id) payload.tenant_id = form.tenant_id
    const created = await adminApi.createUser(payload)
    notice.value = `Created ${created.email} as ${roleLabel(created.role)}.`
    createOpen.value = false
    form.password = ''
    await reload()
  } catch (e) {
    actionError.value = describeError(e)
  } finally {
    busy.value = false
  }
}

onMounted(reload)
</script>
