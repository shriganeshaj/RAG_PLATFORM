import { onMounted, onUnmounted, ref } from 'vue'
import { checkBackendHealth } from '@/api/health'

const HEALTH_INTERVAL_MS = 15000

/** Whether the backend answers /api/health: checked on mount, then every 15 seconds. */
export function useBackendHealth() {
  const backendOk = ref(false)
  let timer = null

  async function check() {
    backendOk.value = await checkBackendHealth()
  }

  onMounted(() => {
    check()
    timer = setInterval(check, HEALTH_INTERVAL_MS)
  })

  onUnmounted(() => {
    if (timer) clearInterval(timer)
  })

  return { backendOk }
}
