/**
 * What the signed-in admin may do, as reported by GET /api/admin/capabilities.
 * Used only to decide what to SHOW; the server re-checks every action.
 */
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { adminApi } from '@/api/admin'
import { describeError } from '@/utils/adminFormat'

export const useAdminCapsStore = defineStore('adminCaps', () => {
  const loaded = ref(false)
  const loading = ref(false)
  const error = ref('')
  const status = ref(0)
  const role = ref('')
  const tenantId = ref('')
  const scope = ref('tenant')
  const permissions = ref({})   // the `can` map from the API

  const isPlatformScope = computed(() => scope.value === 'platform')

  /** Whether a named permission is granted (list-valued permissions count when non-empty). */
  function can(name) {
    const value = permissions.value?.[name]
    return Array.isArray(value) ? value.length > 0 : Boolean(value)
  }

  function reset() {
    loaded.value = false
    loading.value = false
    error.value = ''
    status.value = 0
    role.value = ''
    tenantId.value = ''
    scope.value = 'tenant'
    permissions.value = {}
  }

  async function load(force = false) {
    if (loading.value || (loaded.value && !force)) return
    loading.value = true
    error.value = ''
    try {
      const body = await adminApi.capabilities()
      loaded.value = true
      role.value = body.role
      tenantId.value = body.tenant_id
      scope.value = body.scope
      permissions.value = body.can || {}
      status.value = 0
    } catch (e) {
      error.value = describeError(e)
      status.value = e?.response?.status ?? 0
    } finally {
      loading.value = false
    }
  }

  return { loaded, loading, error, status, role, tenantId, scope, permissions, isPlatformScope, can, reset, load }
})
