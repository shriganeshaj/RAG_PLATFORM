<template>
  <div>
    <div class="adm-head">
      <div>
        <h1 class="adm-title">RAG quality &amp; latency</h1>
        <p class="adm-sub">
          Measured from the evaluations and stage timings recorded on every answer
          <template v-if="obs?.langfuse?.enabled"> — full prompts and spans are in Langfuse.</template>
          <template v-else>. Langfuse is not enabled on this deployment.</template>
          Evaluator: <span class="adm-mono">{{ obs?.evaluation_backend || '—' }}</span>.
        </p>
      </div>
      <div class="adm-toolbar">
        <select v-model.number="days" class="adm-select" aria-label="Time window" @change="reload">
          <option :value="1">24 hours</option><option :value="7">7 days</option>
          <option :value="30">30 days</option><option :value="90">90 days</option>
        </select>
        <button type="button" class="adm-btn" :disabled="loading" @click="reload">Refresh</button>
      </div>
    </div>

    <div class="adm-tabs" role="tablist" aria-label="Sections">
      <button
        v-for="t in tabs" :id="`tab-${t.id}`" :key="t.id" type="button" role="tab" class="adm-tab"
        :aria-selected="tab === t.id" :aria-controls="`panel-${t.id}`" :data-test="`tab-${t.id}`" @click="tab = t.id"
      >{{ t.label }}</button>
    </div>

    <!-- Live quality -->
    <div v-show="tab === 'quality'" id="panel-quality" role="tabpanel" aria-labelledby="tab-quality">
      <StateBlock :loading="loading" :error="error" :has-data="Boolean(obs)" loading-text="Loading…" @retry="reload">
        <template v-if="obs">
          <StateBlock v-if="!obs.quality.available" :unavailable="obs.quality.reason" />
          <template v-else>
            <div class="adm-grid">
              <StatCard label="Faithfulness" :value="fmtScore(obs.quality.faithfulness)" :note="`${fmtNumber(obs.quality.evaluated)} of ${fmtNumber(obs.quality.answers)} answers evaluated`" />
              <StatCard label="Context precision" :value="fmtScore(obs.quality.context_precision)" />
              <StatCard label="Context recall" :value="fmtScore(obs.quality.context_recall)" />
              <StatCard label="Answer relevance" :value="fmtScore(obs.quality.answer_relevance)" />
              <StatCard label="Hit rate" :value="fmtScore(obs.quality.hit_rate)" />
              <StatCard label="MRR" :value="fmtScore(obs.quality.mrr)" />
              <StatCard label="nDCG" :value="fmtScore(obs.quality.ndcg)" />
              <StatCard label="Blocked by gate" :value="fmtPct(obs.quality.block_rate)" />
              <StatCard label="Hallucination rate" :value="fmtPct(obs.quality.hallucination_rate)" :tone="obs.quality.hallucination_rate > 0.1 ? 'bad' : ''" hint="Evaluated answers with faithfulness below 0.5" />
              <StatCard label="Evaluation failures" :value="fmtPct(obs.quality.evaluation_failure_rate)" :tone="obs.quality.evaluation_failure_rate > 0 ? 'warn' : ''" hint="Answers where at least one judge call could not be parsed" />
            </div>
            <div class="adm-card" style="margin-top: var(--space-4)">
              <div class="adm-chart-title">Daily faithfulness and answer relevance (days with no evaluated answers are gaps)</div>
              <div class="adm-chart"><Line :data="qualityChart" :options="scoreOptions" /></div>
            </div>
          </template>

          <section class="adm-section" style="margin-top: var(--space-5)">
            <h2 class="adm-section-title">Claim grounding (live)</h2>
            <StateBlock :unavailable="obs.grounding.available ? '' : obs.grounding.reason">
              <template v-if="obs.grounding.available">
                <p v-if="!groundingRows.length" class="adm-state adm-state-muted">
                  No answers were claim-verified in this window (CLAIM_VERIFICATION_ENABLED is off or unused).
                </p>
                <dl v-else class="adm-card adm-kv">
                  <template v-for="row in groundingRows" :key="row[0]"><dt>{{ row[0] }}</dt><dd>{{ row[1] }}</dd></template>
                </dl>
              </template>
            </StateBlock>
          </section>
        </template>
      </StateBlock>
    </div>

    <!-- Stage latency -->
    <div v-show="tab === 'latency'" id="panel-latency" role="tabpanel" aria-labelledby="tab-latency">
      <div class="adm-filters">
        <label class="adm-label" for="rag-coll">Knowledge base</label>
        <select id="rag-coll" v-model="collectionId" class="adm-select" @change="reload">
          <option value="">All you can administer</option>
          <option v-for="c in collections" :key="c.id" :value="c.id">{{ c.name }}</option>
        </select>
      </div>
      <StateBlock
        :loading="loading" :error="error" :has-data="Boolean(obs)" :empty="Boolean(obs) && !stageRows.length"
        empty-text="No stage timings were recorded in this window." @retry="reload"
      >
        <template v-if="obs">
          <p v-if="obs.truncated" class="adm-banner adm-banner-warn">Percentiles cover the most recent {{ fmtNumber(obs.samples) }} requests only.</p>
          <div class="adm-table-wrap">
            <table class="adm-table" data-test="stage-table">
              <thead><tr><th scope="col">Stage</th><th scope="col" class="adm-num">Samples</th><th scope="col" class="adm-num">Mean</th><th scope="col" class="adm-num">p50</th><th scope="col" class="adm-num">p95</th><th scope="col" class="adm-num">p99</th></tr></thead>
              <tbody>
                <tr v-for="[name, s] in stageRows" :key="name">
                  <td>{{ name.replace(/_/g, ' ') }}</td>
                  <td class="adm-num">{{ fmtNumber(s.n) }}</td><td class="adm-num">{{ fmtMs(s.mean) }}</td>
                  <td class="adm-num">{{ fmtMs(s.p50) }}</td><td class="adm-num">{{ fmtMs(s.p95) }}</td><td class="adm-num">{{ fmtMs(s.p99) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <div class="adm-card" style="margin-top: var(--space-4)">
            <div class="adm-chart-title">Generation p95 per day (ms)</div>
            <div class="adm-chart"><Line :data="latencyDailyChart" :options="plainOptions" /></div>
          </div>
        </template>
      </StateBlock>
    </div>

    <!-- Benchmarks -->
    <div v-show="tab === 'benchmarks'" id="panel-benchmarks" role="tabpanel" aria-labelledby="tab-benchmarks">
      <StateBlock v-if="!can('view_benchmarks')" unavailable="Benchmark reports are visible to platform administrators only." />
      <template v-else>
        <StateBlock
          :loading="reports.loading.value" :error="reports.error.value" :has-data="Boolean(reports.data.value)"
          :unavailable="reports.data.value && !reports.data.value.available ? reports.data.value.reason : ''"
          loading-text="Loading reports…" @retry="reports.run()"
        >
          <template v-if="reports.data.value?.available">
            <div class="adm-table-wrap">
              <table class="adm-table" data-test="reports">
                <thead><tr><th scope="col">Run</th><th scope="col">Profile</th><th scope="col">Finished</th><th scope="col" class="adm-num">Questions</th><th scope="col" class="adm-num">Fact recall</th><th scope="col" class="adm-num">Faithfulness</th><th scope="col" class="adm-num">Citation prec.</th><th scope="col"></th></tr></thead>
                <tbody>
                  <tr v-for="r in reports.data.value.reports" :key="r.name">
                    <td>{{ r.label }}</td><td>{{ r.profile || '—' }}</td><td class="adm-muted">{{ r.finished_at || '—' }}</td>
                    <td class="adm-num">{{ fmtNumber(r.questions) }}</td>
                    <td class="adm-num">{{ fmtScore(r.overall.answer_fact_recall) }}</td>
                    <td class="adm-num">{{ fmtScore(r.overall.judge_faithfulness) }}</td>
                    <td class="adm-num">{{ fmtScore(r.overall.citation_precision) }}</td>
                    <td><button type="button" class="adm-btn adm-btn-sm" @click="openReport(r.name)">Details</button></td>
                  </tr>
                </tbody>
              </table>
            </div>
          </template>
        </StateBlock>

        <section v-if="selected" class="adm-section" style="margin-top: var(--space-5)" aria-live="polite">
          <h2 class="adm-section-title">{{ selected.label }} <span class="adm-muted" style="font-weight: 400">· top-{{ selected.k }} retrieval</span></h2>
          <StateBlock :loading="report.loading.value" :error="report.error.value" :has-data="Boolean(report.data.value)" @retry="openReport(selected.name)">
            <template v-if="report.data.value">
              <div class="adm-grid">
                <StatCard v-for="m in reportTiles" :key="m.key" :label="m.label" :value="fmtScore(report.data.value.overall_full[m.key])" />
              </div>
              <h3 class="adm-section-title" style="margin-top: var(--space-4)">By question category</h3>
              <div class="adm-table-wrap">
                <table class="adm-table">
                  <thead><tr><th scope="col">Category</th><th scope="col" class="adm-num">n</th><th scope="col" class="adm-num">Fact recall</th><th scope="col" class="adm-num">Accuracy</th></tr></thead>
                  <tbody>
                    <tr v-for="(c, name) in report.data.value.by_category" :key="name">
                      <td>{{ name }}</td><td class="adm-num">{{ c.n ?? '—' }}</td>
                      <td class="adm-num">{{ fmtScore(c.answer_fact_recall) }}</td><td class="adm-num">{{ fmtScore(c.answer_accuracy) }}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </template>
          </StateBlock>
        </section>
      </template>
    </div>

    <!-- Errors -->
    <div v-show="tab === 'errors'" id="panel-errors" role="tabpanel" aria-labelledby="tab-errors">
      <StateBlock :loading="loading" :error="error" :has-data="Boolean(obs)" @retry="reload">
        <StateBlock v-if="obs" :unavailable="obs.errors.available ? '' : obs.errors.reason" :empty="obs.errors.available && !obs.errors.recent.length" empty-text="No errors were recorded in this window.">
          <template v-if="obs.errors.available">
            <div class="adm-grid" style="margin-bottom: var(--space-4)">
              <StatCard label="Errors" :value="fmtNumber(obs.errors.totals.total_errors)" :tone="obs.errors.totals.total_errors ? 'warn' : ''" />
              <StatCard label="Error rate" :value="fmtPct(obs.errors.totals.error_rate / 100)" />
            </div>
            <h3 class="adm-section-title">Most frequent</h3>
            <div class="adm-table-wrap" style="margin-bottom: var(--space-4)">
              <table class="adm-table"><thead><tr><th scope="col">Type</th><th scope="col">Message</th><th scope="col" class="adm-num">Count</th></tr></thead>
                <tbody><tr v-for="(e, i) in obs.errors.top" :key="i"><td>{{ e.error_type }}</td><td class="adm-clip" :title="e.message">{{ e.message }}</td><td class="adm-num">{{ e.count }}</td></tr></tbody>
              </table>
            </div>
            <h3 class="adm-section-title">Recent</h3>
            <div class="adm-table-wrap">
              <table class="adm-table"><thead><tr><th scope="col">When</th><th scope="col">Endpoint</th><th scope="col">Type</th><th scope="col">Message</th></tr></thead>
                <tbody><tr v-for="e in obs.errors.recent" :key="e.error_id"><td class="adm-muted">{{ fmtDate(e.timestamp) }}</td><td class="adm-mono">{{ e.endpoint }}</td><td>{{ e.error_type }}</td><td class="adm-clip" :title="e.message">{{ e.message }}</td></tr></tbody>
              </table>
            </div>
          </template>
        </StateBlock>
      </StateBlock>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { Line } from 'vue-chartjs'
import StatCard from '@/features/admin/components/StatCard.vue'
import StateBlock from '@/features/admin/components/StateBlock.vue'
import { adminApi } from '@/api/admin'
import { useAsyncData } from '@/composables/useAsyncData'
import { useAdminCapsStore } from '@/stores/adminCaps'
import { fmtDate, fmtMs, fmtNumber, fmtPct, fmtScore } from '@/utils/adminFormat'
import { baseOptions, chartColors, dayLabel, registerCharts } from '@/utils/chartTheme'

const { can } = useAdminCapsStore()

registerCharts()

const tabs = [
  { id: 'quality', label: 'Answer quality' },
  { id: 'latency', label: 'Stage latency' },
  { id: 'benchmarks', label: 'Benchmarks' },
  { id: 'errors', label: 'Errors' },
]
const tab = ref('quality')
const days = ref(7)
const collectionId = ref('')
const collections = ref([])

const { data: obs, loading, error, run } = useAsyncData((p) => adminApi.observability(p))
const reports = useAsyncData(() => adminApi.evaluations())
const report = useAsyncData((name) => adminApi.evaluation(name))
const selected = ref(null)

async function reload() {
  const p = { days: days.value }
  if (collectionId.value) p.collection_id = collectionId.value
  await run(p)
  // Populate the knowledge-base filter once, from the document inventory the
  // caller is already allowed to see.
  if (!collections.value.length) {
    try { collections.value = (await adminApi.documents({ limit: 1 })).collections } catch { /* the filter is optional */ }
  }
}
function openReport(name) {
  selected.value = { name, label: name, k: '—' }
  report.run(name).then((r) => { if (r) selected.value = { name, label: r.label, k: r.k ?? '—' } })
}

const stageRows = computed(() => Object.entries(obs.value?.stages || {}).filter(([, s]) => s.n > 0))

// Daily series keep `null` for days with nothing to average, so the line breaks
// instead of plunging to zero.
const scoreOptions = computed(() => ({ ...baseOptions({ legend: true, yMax: 1 }), spanGaps: false }))
const plainOptions = computed(() => ({ ...baseOptions(), spanGaps: false }))
const qualityChart = computed(() => {
  const daily = obs.value?.daily || []
  const c = chartColors()
  return {
    labels: daily.map((d) => dayLabel(d.date)),
    datasets: [
      { label: 'Faithfulness', data: daily.map((d) => d.faithfulness), borderColor: c.good, backgroundColor: c.good, tension: 0.25 },
      { label: 'Answer relevance', data: daily.map((d) => d.answer_relevance), borderColor: c.accent, backgroundColor: c.accent, tension: 0.25 },
    ],
  }
})
const latencyDailyChart = computed(() => {
  const daily = obs.value?.daily || []
  const c = chartColors()
  return {
    labels: daily.map((d) => dayLabel(d.date)),
    datasets: [{ label: 'Generation p95 (ms)', data: daily.map((d) => d.generation_p95_ms), borderColor: c.warn, backgroundColor: c.warn, tension: 0.25 }],
  }
})

// Telemetry reports these rates as percentages (0-100); fmtPct takes a ratio.
const pct = (v) => fmtPct(v / 100)
const GROUNDING_LABELS = {
  answers_with_grounding: ['Answers claim-verified', fmtNumber],
  verified_rate: ['Fully verified answers', pct],
  claim_support_rate: ['Claim support rate', pct],
  total_claims: ['Claims checked', fmtNumber],
  unsupported_claim_count: ['Unsupported claims', fmtNumber],
  contradicted_claim_count: ['Contradicted claims', fmtNumber],
  repair_rate: ['Answers repaired', pct],
  avg_claim_verification_ms: ['Avg verification time', fmtMs],
}
// Only the figures the server actually returned; nothing is filled in. With no
// verified answers the rates are meaningless zeros, so no rows are shown at all.
const groundingRows = computed(() => {
  const g = obs.value?.grounding
  if (!g?.available || !g.answers_with_grounding) return []
  return Object.entries(GROUNDING_LABELS)
    .filter(([key]) => g[key] !== undefined && g[key] !== null)
    .map(([key, [label, fmt]]) => [label, fmt(g[key])])
})

const reportTiles = [
  { key: 'answer_fact_recall', label: 'Answer fact recall' }, { key: 'answer_accuracy', label: 'Answer accuracy' },
  { key: 'cand_recall', label: 'Retrieval recall' }, { key: 'cand_mrr', label: 'Retrieval MRR' },
  { key: 'cand_ndcg', label: 'Retrieval nDCG' }, { key: 'rerank_ndcg', label: 'Rerank nDCG' },
  { key: 'context_precision', label: 'Context precision' }, { key: 'context_recall', label: 'Context recall' },
  { key: 'citation_precision', label: 'Citation precision' }, { key: 'citation_recall', label: 'Citation recall' },
  { key: 'judge_faithfulness', label: 'Judge faithfulness' }, { key: 'hallucinated_answer_rate', label: 'Hallucinated answers' },
]

onMounted(() => {
  reload()
  if (can('view_benchmarks')) reports.run()
})
</script>
