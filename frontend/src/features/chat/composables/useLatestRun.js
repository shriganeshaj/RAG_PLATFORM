import { computed, ref, watch } from 'vue'
import api from '@/api/client'
import { barMetrics, buildStages, runStatus, shortTraceId, totalMs } from '@/features/chat/traceView'
import { useChatStore } from '@/stores/chat'

// The newest answer in the open chat and everything the workspace derives from it: its
// sources (Evidence panel) and its trace (the "Latest trace" bar). The trace is fetched
// when the answer first has an id and again when its verdict lands, because a streamed
// answer's trace only exists once evaluation has finished.
export function useLatestRun() {
  const chat = useChatStore()

  const message = computed(() => {
    for (let i = chat.messages.length - 1; i >= 0; i--) {
      const m = chat.messages[i]
      if (m.role === 'bot' && !m.awaiting && (m.traceId || m.loading || m.streaming)) return m
    }
    return null
  })

  const sources = computed(() => message.value?.sources || [])

  const trace = ref(null)
  let requested = ''

  watch(
    () => [message.value?.traceId || '', Boolean(message.value?.metrics)],
    async ([id]) => {
      if (!id) { trace.value = null; requested = ''; return }
      if (id !== requested) trace.value = null
      requested = id
      try {
        const fetched = await api.getTrace(id)
        if (requested === id) trace.value = fetched
      } catch {
        /* Not stored yet (the answer is still being evaluated), or not readable: keep what we have. */
      }
    },
    { immediate: true },
  )

  const stages = computed(() => buildStages(trace.value))
  const total = computed(() => totalMs(stages.value))
  const status = computed(() => runStatus(message.value, trace.value))
  const traceLabel = computed(() => shortTraceId(message.value?.traceId))
  const metrics = computed(() => barMetrics(message.value, trace.value))

  return { message, sources, trace, stages, total, status, traceLabel, metrics }
}
