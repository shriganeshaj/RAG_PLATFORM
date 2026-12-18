<template>
  <StateBlock
    :loading="state.loading.value" :error="state.error.value" :has-data="Boolean(d)"
    :empty="Boolean(d) && !rows.length" empty-text="No stage records were found in this window." @retry="load"
  >
    <template v-if="d">
      <p v-if="d.truncated" class="adm-banner adm-banner-warn">Percentiles cover the most recent records only.</p>
      <div class="adm-table-wrap">
        <table class="adm-table" data-test="stage-latency">
          <thead>
            <tr>
              <th scope="col">Stage</th><th scope="col" class="adm-num">n</th>
              <th scope="col" class="adm-num">p50</th><th scope="col" class="adm-num">p95</th><th scope="col" class="adm-num">p99</th>
              <th scope="col" class="adm-num" title="Time waiting before work started (model-call stages only)">Queue p95</th>
              <th scope="col" class="adm-num">Execution p95</th>
              <th scope="col" class="adm-num">Failed</th><th scope="col" class="adm-num">Degraded</th><th scope="col" class="adm-num">Timed out</th>
              <th scope="col" class="adm-num" title="Share of cache-aware lookups that hit">Cache hit</th><th scope="col"></th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="s in rows" :key="s.stage">
              <td>
                <span v-if="s.parent" class="adm-muted">↳ </span>{{ s.label }}
                <span v-if="s.timestamps_approximate" class="adm-tag adm-tag-neutral" title="The duration is measured; its start/end are placed inside the parent stage">approx. placement</span>
              </td>
              <td class="adm-num">{{ fmtNumber(s.n) }}</td>
              <td class="adm-num">{{ fmtMs(s.duration_ms.p50) }}</td><td class="adm-num">{{ fmtMs(s.duration_ms.p95) }}</td><td class="adm-num">{{ fmtMs(s.duration_ms.p99) }}</td>
              <td class="adm-num">{{ fmtMs(s.queue_ms.p95) }}</td><td class="adm-num">{{ fmtMs(s.execution_ms.p95) }}</td>
              <td class="adm-num" :class="{ 'adm-tone-bad': s.failure_rate > 0 }">{{ fmtRate(s.failure_rate) }}</td>
              <td class="adm-num" :class="{ 'adm-tone-warn': s.degraded_rate > 0 }">{{ fmtRate(s.degraded_rate) }}</td>
              <td class="adm-num" :class="{ 'adm-tone-warn': s.timeout_rate > 0 }">{{ fmtRate(s.timeout_rate) }}</td>
              <td class="adm-num">{{ fmtRate(s.cache_hit_rate) }}</td>
              <td><button type="button" class="adm-btn adm-btn-sm" :data-test="`split-${s.stage}`" @click="openSplit(s.stage)">Split</button></td>
            </tr>
          </tbody>
        </table>
      </div>
      <ul class="adm-help" style="margin-top: var(--space-3)"><li v-for="n in d.notes" :key="n">{{ n }}</li></ul>

      <section v-if="split" class="adm-section" style="margin-top: var(--space-5)" aria-live="polite" data-test="stage-split">
        <h2 class="adm-section-title">{{ stageLabel(split.stage) }}: what changes its latency</h2>
        <StateBlock :loading="splitState.loading.value" :error="splitState.error.value" :has-data="Boolean(splitData)" @retry="openSplit(split.stage)">
          <div v-if="splitData" class="adm-table-wrap">
            <table class="adm-table">
              <thead><tr><th scope="col">Condition</th><th scope="col" class="adm-num">n</th><th scope="col" class="adm-num">p50</th><th scope="col" class="adm-num">p95</th><th scope="col" class="adm-num">p99</th></tr></thead>
              <tbody>
                <tr v-for="r in splitRows" :key="r[0]"><td>{{ r[0] }}</td><td class="adm-num">{{ fmtNumber(r[1].n) }}</td><td class="adm-num">{{ fmtMs(r[1].p50) }}</td><td class="adm-num">{{ fmtMs(r[1].p95) }}</td><td class="adm-num">{{ fmtMs(r[1].p99) }}</td></tr>
              </tbody>
            </table>
          </div>
        </StateBlock>
      </section>
    </template>
  </StateBlock>
</template>

<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import StateBlock from '@/features/admin/components/StateBlock.vue'
import { adminApi } from '@/api/admin'
import { useAsyncData } from '@/composables/useAsyncData'
import { fmtMs, fmtNumber } from '@/utils/adminFormat'
import { fmtRate, stageLabel } from '@/utils/diagFormat'

const props = defineProps({ params: { type: Object, required: true } })
const state = useAsyncData((p) => adminApi.diagStages(p))
const splitState = useAsyncData((p) => adminApi.diagStages(p))
const split = ref(null)

const d = computed(() => state.data.value)
const splitData = computed(() => splitState.data.value?.split)
const rows = computed(() => {
  const stages = d.value?.stages || {}
  return (d.value?.order || []).filter((k) => stages[k]).map((k) => stages[k])
})
const splitRows = computed(() => {
  const s = splitData.value
  if (!s) return []
  const out = [['Cold worker', s.cold], ['Warm worker', s.warm], ['Cache hit', s.cache_hit], ['Cache miss', s.cache_miss],
    ['Filtered vector query', s.filtered], ['Unfiltered vector query', s.unfiltered]]
  for (const [bucket, v] of Object.entries(s.by_concurrency || {})) out.push([`In flight ${bucket}`, v])
  return out.filter(([, v]) => v && v.n > 0)
})

function openSplit(stage) {
  split.value = { stage }
  splitState.run({ ...props.params, stage })
}
function load() {
  state.run(props.params)
  if (split.value) openSplit(split.value.stage)
}
watch(() => props.params, load)
onMounted(load)
</script>
