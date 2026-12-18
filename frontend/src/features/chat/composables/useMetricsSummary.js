import { ref } from 'vue'
import api from '@/api/client'

export function useMetricsSummary() {
  const metricsSummary = ref(null)

  async function loadMetricsSummary() {
    try {
      metricsSummary.value = await api.getMetricsSummary({ limit: 100 })
    } catch (e) {
      // Ignore errors for summary
    }
  }

  return { metricsSummary, loadMetricsSummary }
}
