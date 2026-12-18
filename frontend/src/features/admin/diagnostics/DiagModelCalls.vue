<template>
  <StateBlock
    :loading="state.loading.value" :error="state.error.value" :has-data="Boolean(m)"
    :empty="Boolean(m) && !m.groups.length" empty-text="No model calls were recorded in this window." @retry="load"
  >
    <template v-if="m">
      <div class="adm-grid">
        <StatCard label="Model calls" :value="fmtNumber(m.calls)" />
        <StatCard label="Prompt tokens" :value="fmtNumber(m.prompt_tokens)" hint="Estimated unless the provider reported usage" />
        <StatCard label="Completion tokens" :value="fmtNumber(m.completion_tokens)" />
      </div>
      <div class="adm-table-wrap" style="margin-top: var(--space-4)">
        <table class="adm-table" data-test="ledger">
          <thead>
            <tr>
              <th scope="col">Purpose</th><th scope="col">Model</th><th scope="col" class="adm-num">Calls</th>
              <th scope="col" class="adm-num">Total p95</th><th scope="col" class="adm-num">Queue p95</th><th scope="col" class="adm-num">Provider p95</th>
              <th scope="col" class="adm-num">Retry p95</th><th scope="col" class="adm-num">TTFT p50 / p95</th><th scope="col" class="adm-num">Tokens/s p50</th>
              <th scope="col" class="adm-num">Timed out</th><th scope="col" class="adm-num">Errors</th><th scope="col" class="adm-num">Retried</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="g in m.groups" :key="`${g.purpose}|${g.model}`">
              <td>{{ g.purpose }}</td><td class="adm-mono adm-clip" :title="g.model">{{ g.model }}</td><td class="adm-num">{{ fmtNumber(g.calls) }}</td>
              <td class="adm-num">{{ fmtMs(g.total_ms.p95) }}</td><td class="adm-num">{{ fmtMs(g.queue_ms.p95) }}</td><td class="adm-num">{{ fmtMs(g.provider_ms.p95) }}</td>
              <td class="adm-num">{{ fmtMs(g.retry_ms.p95) }}</td>
              <td class="adm-num">{{ g.ttft_ms.n ? `${fmtMs(g.ttft_ms.p50)} / ${fmtMs(g.ttft_ms.p95)}` : '—' }}</td>
              <td class="adm-num">{{ g.tokens_per_second.n ? g.tokens_per_second.p50 : '—' }}</td>
              <td class="adm-num" :class="{ 'adm-tone-warn': g.timeout_rate > 0 }">{{ fmtRate(g.timeout_rate) }}</td>
              <td class="adm-num" :class="{ 'adm-tone-bad': g.error_rate > 0 }">{{ fmtRate(g.error_rate) }}</td>
              <td class="adm-num">{{ fmtNumber(g.retried) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p class="adm-help" style="margin-top: var(--space-3)">{{ m.note }} Queue time includes admission waits; retry time (back-off sleeping) is shown separately where the ledger recorded it. Network time is part of provider time: it cannot be separated from inference from this side.</p>

      <section class="adm-section" style="margin-top: var(--space-5)" data-test="live-ledger">
        <h2 class="adm-section-title">This worker, right now</h2>
        <StateBlock :unavailable="m.live && m.live.available === false ? m.live.reason : ''">
          <dl v-if="m.live && m.live.governor" class="adm-card adm-kv">
            <dt>Calls in this worker's ledger</dt><dd>{{ fmtNumber(m.live.worker_ledger.calls) }}</dd>
            <dt>Governor</dt><dd class="adm-mono">{{ governorLine }}</dd>
          </dl>
        </StateBlock>
      </section>
    </template>
  </StateBlock>
</template>

<script setup>
import { computed, onMounted, watch } from 'vue'
import StatCard from '@/features/admin/components/StatCard.vue'
import StateBlock from '@/features/admin/components/StateBlock.vue'
import { adminApi } from '@/api/admin'
import { useAsyncData } from '@/composables/useAsyncData'
import { fmtMs, fmtNumber } from '@/utils/adminFormat'
import { fmtRate } from '@/utils/diagFormat'

const props = defineProps({ params: { type: Object, required: true } })
const state = useAsyncData((p) => adminApi.diagModelCalls(p))
const m = computed(() => state.data.value)
const governorLine = computed(() => {
  const g = m.value?.live?.governor
  if (!g) return ''
  const bits = []
  if (g.in_flight !== undefined) bits.push(`in flight ${JSON.stringify(g.in_flight)}`)
  if (g.breaker) bits.push(`breaker ${typeof g.breaker === 'string' ? g.breaker : JSON.stringify(g.breaker)}`)
  return bits.join(' · ') || 'no governor state reported'
})

function load() { state.run(props.params) }
watch(() => props.params, load)
onMounted(load)
</script>
