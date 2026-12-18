import { computed, ref } from 'vue'
import { isoDay } from '@/features/observability/format'

export const PRESETS = [
  { key: 'today', label: 'Today' },
  { key: 'yesterday', label: 'Yesterday' },
  { key: '7d', label: 'Last 7 days' },
  { key: '30d', label: 'Last 30 days' },
  { key: '90d', label: 'Last 90 days' },
]

/** The dashboard's time filter: a preset or a custom start/end day. */
export function useDateRange() {
  const activePreset = ref('7d')
  const startDate = ref('')
  const endDate = ref('')

  function applyPreset(key) {
    activePreset.value = key
    const today = new Date()
    const start = new Date(today)
    if (key === 'today') {
      // start = end = today
    } else if (key === 'yesterday') {
      start.setDate(start.getDate() - 1)
      today.setDate(today.getDate() - 1)
    } else {
      start.setDate(start.getDate() - Number(key.replace('d', '')) + 1)
    }
    startDate.value = isoDay(start)
    endDate.value = isoDay(today)
  }

  function markCustom() {
    activePreset.value = 'custom'
  }

  const params = computed(() => ({ start_date: startDate.value, end_date: endDate.value }))

  return { activePreset, startDate, endDate, params, applyPreset, markCustom }
}
