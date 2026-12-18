<template>
  <StateBlock
    :loading="state.loading.value" :error="state.error.value" :has-data="Boolean(h)"
    :unavailable="h && h.available === false ? h.reason : ''" loading-text="Loading pipeline health…" @retry="load"
  >
    <template v-if="h && h.available !== false">
      <p v-if="h.truncated" class="adm-banner adm-banner-warn">Statistics cover the most recent records only; narrow the window for exact figures.</p>
      <div class="adm-grid" data-test="health-tiles">
        <StatCard label="Traced requests" :value="fmtNumber(h.traces)" :note="`${h.window_hours} h window · ${h.scope}`" />
        <StatCard label="Success" :value="fmtRate(h.success_rate)" tone="good" />
        <StatCard label="Degraded" :value="fmtRate(h.degraded_rate)" :tone="h.degraded_rate > 0 ? 'warn' : ''" hint="Answered, but on a fallback path (e.g. the reranker timed out)" />
        <StatCard label="Failed" :value="fmtRate(h.failure_rate)" :tone="h.failure_rate > 0 ? 'bad' : ''" />
        <StatCard label="Cancelled" :value="fmtRate(h.cancelled_rate)" />
        <StatCard label="Pipeline p95" :value="fmtMs(h.pipeline_ms.p95)" :note="`p50 ${fmtMs(h.pipeline_ms.p50)}`" />
        <StatCard label="Request p95" :value="fmtMs(h.request_ms.p95)" :note="h.request_ms.n ? `${fmtNumber(h.request_ms.n)} timed end to end` : 'not stamped yet'" />
        <StatCard label="Evaluator failures" :value="fmtRate(h.evaluator_failure_rate)" :tone="h.evaluator_failure_rate > 0 ? 'warn' : ''" :note="`${fmtNumber(h.evaluated)} evaluated`" />
      </div>

      <div v-if="h.series && h.series.points.length > 1" class="adm-card" style="margin-top: var(--space-4)">
        <div class="adm-chart-title">Degraded and failed requests per {{ h.series.granularity }}</div>
        <div class="adm-chart"><Line :data="chart" :options="chartOptions" /></div>
      </div>

      <section class="adm-section" style="margin-top: var(--space-5)">
        <h2 class="adm-section-title">Stages</h2>
        <div class="adm-table-wrap">
          <table class="adm-table" data-test="health-stages">
            <thead><tr><th scope="col">Stage</th><th scope="col" class="adm-num">Samples</th><th scope="col" class="adm-num">p50</th><th scope="col" class="adm-num">p95</th><th scope="col" class="adm-num">Failed</th><th scope="col" class="adm-num">Degraded</th><th scope="col" class="adm-num">Timed out</th></tr></thead>
            <tbody>
              <tr v-for="[name, s] in stageRows" :key="name">
                <td>{{ stageLabel(name) }}</td><td class="adm-num">{{ fmtNumber(s.n) }}</td>
                <td class="adm-num">{{ fmtMs(s.p50) }}</td><td class="adm-num">{{ fmtMs(s.p95) }}</td>
                <td class="adm-num" :class="{ 'adm-tone-bad': s.failure_rate > 0 }">{{ fmtRate(s.failure_rate) }}</td>
                <td class="adm-num" :class="{ 'adm-tone-warn': s.degraded_rate > 0 }">{{ fmtRate(s.degraded_rate) }}</td>
                <td class="adm-num" :class="{ 'adm-tone-warn': s.timeout_rate > 0 }">{{ fmtRate(s.timeout_rate) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <div class="adm-grid-2" style="margin-top: var(--space-5)">
        <section class="adm-card" data-test="top-fallbacks">
          <h3 class="adm-section-title">Fallbacks and degradations</h3>
          <p v-if="!h.top_fallbacks.length" class="adm-muted">No fallbacks were recorded in this window.</p>
          <table v-else class="adm-mini-table"><tbody>
            <tr v-for="f in h.top_fallbacks" :key="f.code"><td class="adm-mono">{{ f.code }}</td><td class="adm-num">{{ fmtNumber(f.count) }}</td></tr>
          </tbody></table>
        </section>
        <section class="adm-card" data-test="coverage">
          <h3 class="adm-section-title">Instrumentation coverage</h3>
          <p class="adm-muted">
            Required stages observed per request (average):
            <strong>{{ h.telemetry_coverage.avg_required_stages_observed ?? '—' }}</strong> of {{ h.telemetry_coverage.required_stage_count }}.
            <template v-if="missing.length"> Never observed in this window: {{ missing.join(', ') }}.</template>
          </p>
          <p class="adm-muted">A stage that is not observed is unmeasured, not healthy.</p>
        </section>
      </div>
    </template>
  </StateBlock>
</template>

<script setup>
import { computed, onMounted, watch } from 'vue'
import { Line } from 'vue-chartjs'
import StatCard from '@/features/admin/components/StatCard.vue'
import StateBlock from '@/features/admin/components/StateBlock.vue'
import { adminApi } from '@/api/admin'
import { useAsyncData } from '@/composables/useAsyncData'
import { fmtMs, fmtNumber } from '@/utils/adminFormat'
import { fmtRate, stageLabel, uncoveredStages } from '@/utils/diagFormat'
import { baseOptions, chartColors, registerCharts } from '@/utils/chartTheme'

const props = defineProps({ params: { type: Object, required: true } })
registerCharts()

const state = useAsyncData((p) => adminApi.diagHealth(p))
const coverage = useAsyncData((p) => adminApi.diagCoverage(p))
const h = computed(() => state.data.value)

const stageRows = computed(() => Object.entries(h.value?.stages || {}).filter(([, s]) => s.n > 0))
const missing = computed(() => uncoveredStages(coverage.data.value))
const chartOptions = computed(() => ({ ...baseOptions({ legend: true }), spanGaps: false }))
const chart = computed(() => {
  const pts = h.value?.series?.points || []
  const c = chartColors()
  return {
    labels: pts.map((p) => p.bucket.slice(5)),
    datasets: [
      { label: 'Degraded', data: pts.map((p) => p.degraded), borderColor: c.warn, backgroundColor: c.warn, tension: 0.25 },
      { label: 'Failed', data: pts.map((p) => p.failed), borderColor: c.bad, backgroundColor: c.bad, tension: 0.25 },
    ],
  }
})

function load() {
  state.run(props.params)
  coverage.run(props.params)
}
watch(() => props.params, load)
onMounted(load)
</script>
