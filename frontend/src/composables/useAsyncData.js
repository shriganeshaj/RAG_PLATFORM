import { onBeforeUnmount, ref } from 'vue'
import { describeError } from '@/utils/adminFormat'

/**
 * Load-state for one request: `data`, `loading`, `error` (a message string) and
 * `status` (HTTP status of the failure, so a view can tell 403 from 500).
 *
 * A response that arrives after a newer request started — or after the view is
 * gone — is dropped, so a slow earlier request can never overwrite fresh data.
 */
export function useAsyncData(fetcher, { initial = null } = {}) {
  const data = ref(initial)
  const loading = ref(false)
  const error = ref('')
  const status = ref(0)
  let latest = 0
  let alive = true
  onBeforeUnmount(() => { alive = false })

  async function run(...args) {
    const ticket = ++latest
    loading.value = true
    error.value = ''
    status.value = 0
    try {
      const result = await fetcher(...args)
      if (alive && ticket === latest) data.value = result
      return result
    } catch (e) {
      if (alive && ticket === latest) {
        error.value = describeError(e)
        status.value = e?.response?.status ?? 0
      }
      return undefined
    } finally {
      if (alive && ticket === latest) loading.value = false
    }
  }

  return { data, loading, error, status, run }
}
