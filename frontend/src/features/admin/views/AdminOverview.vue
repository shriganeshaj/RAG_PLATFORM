<template>
  <div class="adm-dash">
    <div class="adm-head">
      <div>
        <h1 class="adm-title">Overview</h1>
        <p class="adm-sub">
          Live figures from the platform's own stores for the last {{ days }} day{{ days === 1 ? '' : 's' }}.
          A tile showing — means the value could not be measured, not that it is zero.
        </p>
      </div>
      <div class="adm-toolbar">
        <label class="adm-label" for="ov-days">Window</label>
        <select id="ov-days" v-model.number="days" class="adm-select" @change="reload">
          <option :value="1">24 hours</option>
          <option :value="7">7 days</option>
          <option :value="30">30 days</option>
          <option :value="90">90 days</option>
        </select>
        <button type="button" class="adm-btn" :disabled="loading" @click="reload">
          <Icon name="refresh" :size="14" /> Refresh
        </button>
      </div>
    </div>

    <StateBlock :loading="loading" :error="error" :has-data="Boolean(data)" loading-text="Loading overview…" @retry="reload">
      <template v-if="data">
        <p v-if="data.chat.truncated" class="adm-banner adm-banner-warn" role="note">
          Latency and quality figures cover the most recent {{ data.latency.samples.toLocaleString() }} requests only.
        </p>

        <!-- Headline numbers: each tile draws its own trend from the per-day series. -->
        <section class="adm-kpis" aria-label="Key figures">
          <StatCard
            label="Total queries" :value="fmtNumber(data.chat.requests)" :note="chatNote"
            :spark="daily.map((d) => d.requests)"
          />
          <StatCard
            label="Answer pass rate" :value="passRate === null ? null : fmtPct(passRate)"
            :tone="passRate !== null && passRate < 0.8 ? 'warn' : ''"
            :note="`${fmtNumber(data.chat.blocked)} held back by the gate`"
            :spark="daily.map((d) => (d.requests ? (d.requests - d.blocked) / d.requests : null))"
            hint="Share of answers the MCP gate allowed through"
          />
          <StatCard
            label="Faithfulness" :value="data.quality.available ? fmtScore(data.quality.faithfulness) : null"
            :note="data.quality.available ? `${fmtNumber(data.quality.evaluated)} answers evaluated` : 'not evaluated'"
            :spark="daily.map((d) => d.faithfulness)"
          />
          <StatCard
            label="Generation p95" :value="fmtMs(stage('generation')?.p95)" :note="stageNote('generation')"
            :spark="daily.map((d) => d.generation_p95_ms)"
          />
          <StatCard
            label="Indexed documents" :value="fmtNumber(data.documents.indexed)" :note="`${fmtNumber(data.documents.total)} total`"
          />
        </section>

        <div class="adm-row adm-row-pipeline">
          <section class="adm-card adm-panel" aria-labelledby="ov-pipe">
            <h2 id="ov-pipe" class="adm-panel-title">Pipeline overview</h2>
            <p class="adm-panel-sub">End-to-end RAG pipeline health</p>
            <PipelineStrip :stages="pipeline" />
            <table v-if="stageRows.length" class="adm-mini-table" data-test="stage-latency">
              <thead><tr><th>Stage latency</th><th>p50</th><th>p95</th><th>Samples</th></tr></thead>
              <tbody>
                <tr v-for="r in stageRows" :key="r.name">
                  <td>{{ r.name }}</td><td>{{ fmtMs(r.p50) }}</td><td>{{ fmtMs(r.p95) }}</td><td>{{ fmtNumber(r.n) }}</td>
                </tr>
              </tbody>
            </table>
          </section>

          <section class="adm-card adm-panel" aria-labelledby="ov-volume">
            <h2 id="ov-volume" class="adm-panel-title">Query volume over time</h2>
            <div v-if="data.chat.requests" class="adm-chart adm-chart-sm"><Line :data="volumeChart" :options="lineOptions" /></div>
            <p v-else class="adm-state adm-state-muted">No chat requests were recorded in this window.</p>
          </section>
        </div>

        <div class="adm-row adm-row-3">
          <section class="adm-card adm-panel" aria-labelledby="ov-sources">
            <h2 id="ov-sources" class="adm-panel-title">Top data sources <span class="adm-panel-aside">Indexed documents</span></h2>
            <ul v-if="data.sources?.length" class="adm-bars">
              <li v-for="s in data.sources" :key="s.collection_id">
                <span class="adm-bars-name" :title="s.name">{{ s.name }}</span>
                <span class="adm-bars-track"><span class="adm-bars-fill" :style="{ width: `${(s.documents / sourceMax) * 100}%` }" /></span>
                <span class="adm-bars-val">{{ fmtNumber(s.documents) }}</span>
              </li>
            </ul>
            <p v-else class="adm-state adm-state-muted">No indexed documents yet.</p>
          </section>

          <section class="adm-card adm-panel" aria-labelledby="ov-ndcg">
            <h2 id="ov-ndcg" class="adm-panel-title">Retrieval quality <span class="adm-panel-aside">nDCG</span></h2>
            <StateBlock v-if="!data.quality.available" :unavailable="data.quality.reason" />
            <template v-else>
              <div class="adm-big">{{ fmtScore(data.quality.ndcg) }}</div>
              <div class="adm-chart adm-chart-xs"><Line :data="ndcgChart" :options="unitLineOptions" /></div>
            </template>
          </section>

          <section class="adm-card adm-panel" aria-labelledby="ov-faith">
            <h2 id="ov-faith" class="adm-panel-title">Answer faithfulness <span class="adm-panel-aside">per day</span></h2>
            <StateBlock v-if="!data.quality.available" :unavailable="data.quality.reason" />
            <template v-else>
              <div class="adm-big">{{ fmtScore(data.quality.faithfulness) }}</div>
              <div class="adm-chart adm-chart-xs"><Line :data="faithChart" :options="unitLineOptions" /></div>
            </template>
          </section>
        </div>

        <div class="adm-row adm-row-3">
          <section class="adm-card adm-panel" aria-labelledby="ov-alerts">
            <h2 id="ov-alerts" class="adm-panel-title">Recent alerts</h2>
            <ul v-if="alerts.length" class="adm-alerts" data-test="alerts">
              <li v-for="a in alerts" :key="a.key" class="adm-alert">
                <span class="adm-alert-dot" :class="`adm-tone-${a.tone}`" />
                <span class="adm-alert-text" :title="a.text">{{ a.text }}</span>
                <span v-if="a.when" class="adm-alert-when">{{ a.when }}</span>
              </li>
            </ul>
            <p v-else class="adm-state adm-state-muted" data-test="no-alerts">No alerts: every check passed.</p>
          </section>

          <section class="adm-card adm-panel" aria-labelledby="ov-eval">
            <h2 id="ov-eval" class="adm-panel-title">Evaluation summary</h2>
            <StateBlock v-if="!data.quality.available" :unavailable="data.quality.reason" />
            <template v-else>
              <DonutChart :segments="evalSegments" caption="Evaluations" />
              <p class="adm-panel-foot">
                Hallucination rate
                <strong :class="data.quality.hallucination_rate > 0.1 ? 'adm-tone-bad' : ''">{{ fmtPct(data.quality.hallucination_rate) }}</strong>
                <span class="adm-muted"> · faithfulness below 0.5</span>
              </p>
            </template>
          </section>

          <section class="adm-card adm-panel" aria-labelledby="ov-corpus">
            <h2 id="ov-corpus" class="adm-panel-title">Users &amp; content</h2>
            <div class="adm-mini-grid">
              <StatCard label="Total users" :value="fmtNumber(data.users.total)" :note="`${fmtNumber(data.users.disabled)} disabled`" />
              <StatCard label="Active users (24h)" :value="fmtNumber(data.users.active_last_24h)" :note="`${fmtNumber(data.users.active_last_7d)} in 7 days`" />
              <StatCard
                label="Ingestion failures" :value="fmtNumber(data.documents.failed)"
                :tone="data.documents.failed ? 'bad' : ''"
                :note="data.documents.failure_rate === null ? '' : `${fmtPct(data.documents.failure_rate)} of documents`"
              />
              <StatCard label="Ingestion running" :value="fmtNumber(data.documents.running_jobs)" :note="`${fmtNumber(data.documents.processing)} documents processing`" />
            </div>
          </section>
        </div>

        <div class="adm-row adm-row-2">
          <section class="adm-card adm-panel" aria-labelledby="ov-health">
            <h2 id="ov-health" class="adm-panel-title">Service health</h2>
            <p class="adm-banner" :class="data.health.status === 'ok' ? 'adm-banner-ok' : 'adm-banner-bad'" role="status">
              {{ data.health.status === 'ok' ? 'All components responding.' : `Degraded: ${data.health.degraded.join(', ')}.` }}
            </p>
            <dl class="adm-kv">
              <template v-for="(state, name) in data.health.components" :key="name">
                <dt>{{ name.replace(/_/g, ' ') }}</dt>
                <dd>
                  <span class="adm-tag" :class="healthTone(state)">{{ state.replace(/_/g, ' ') }}</span>
                </dd>
              </template>
            </dl>
            <p class="adm-help" style="margin-top: var(--space-3)">Checked {{ fmtDate(data.health.checked_at) }}</p>
          </section>

          <section class="adm-card adm-panel" aria-labelledby="ov-errors">
            <h2 id="ov-errors" class="adm-panel-title">Recent errors</h2>
            <StateBlock
              :unavailable="data.platform.available ? '' : data.platform.reason"
              :empty="data.platform.available && !data.platform.errors.length"
              empty-text="No errors recorded in this window."
            >
              <div v-if="data.platform.available" class="adm-table-wrap">
                <table class="adm-table">
                  <thead><tr><th>When</th><th>Where</th><th>Error</th></tr></thead>
                  <tbody>
                    <tr v-for="e in data.platform.errors" :key="e.error_id">
                      <td class="adm-muted">{{ fmtDate(e.timestamp) }}</td>
                      <td class="adm-mono">{{ e.endpoint }}</td>
                      <td class="adm-clip" :title="e.message">
                        <span class="adm-tag" :class="e.severity === 'critical' ? 'adm-tag-bad' : 'adm-tag-warn'">{{ e.error_type }}</span>
                        {{ e.message }}
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </StateBlock>
          </section>
        </div>

        <section v-if="data.platform.available" class="adm-section" aria-labelledby="ov-http">
          <h2 id="ov-http" class="adm-section-title">API traffic (all endpoints)</h2>
          <div class="adm-grid">
            <StatCard label="HTTP requests" :value="fmtNumber(data.platform.requests.total_requests)" />
            <StatCard label="Error rate" :value="fmtPct(data.platform.requests.error_rate / 100)" :tone="data.platform.requests.error_rate > 5 ? 'bad' : ''" />
            <StatCard label="p50 latency" :value="fmtMs(data.platform.requests.p50_latency_ms)" />
            <StatCard label="p95 latency" :value="fmtMs(data.platform.requests.p95_latency_ms)" />
            <StatCard label="p99 latency" :value="fmtMs(data.platform.requests.p99_latency_ms)" />
          </div>
        </section>
      </template>
    </StateBlock>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { Line } from 'vue-chartjs'
import Icon from '@/components/Icon.vue'
import DonutChart from '@/features/admin/components/DonutChart.vue'
import PipelineStrip from '@/features/admin/components/PipelineStrip.vue'
import StatCard from '@/features/admin/components/StatCard.vue'
import StateBlock from '@/features/admin/components/StateBlock.vue'
import { adminApi } from '@/api/admin'
import { useAsyncData } from '@/composables/useAsyncData'
import { fmtDate, fmtMs, fmtNumber, fmtPct, fmtScore, truncate } from '@/utils/adminFormat'
import { baseOptions, chartColors, dayLabel, registerCharts } from '@/utils/chartTheme'

registerCharts()

const days = ref(7)
const { data, loading, error, run } = useAsyncData((d) => adminApi.overview(d))
const reload = () => run(days.value)

const daily = computed(() => data.value?.chat?.daily || [])
const stage = (name) => data.value?.latency?.stages?.[name]
const stageNote = (name) => {
  const s = stage(name)
  return s ? `p50 ${fmtMs(s.p50)} · ${fmtNumber(s.n)} samples` : 'no samples'
}
const healthTone = (state) => (state === 'ok' ? 'adm-tag-good' : state === 'not_configured' ? '' : 'adm-tag-bad')

const chatNote = computed(() => {
  const c = data.value?.chat
  if (!c) return ''
  return c.summaries ? `${fmtNumber(c.summaries)} summaries not counted` : `${fmtNumber(c.blocked)} blocked`
})

// Allowed / answered. Null when nothing was asked: "0%" would read as a failure.
const passRate = computed(() => {
  const c = data.value?.chat
  return c && c.requests ? (c.requests - c.blocked) / c.requests : null
})

const sourceMax = computed(() => Math.max(1, ...(data.value?.sources || []).map((s) => s.documents)))

// ── Pipeline: one node per stage, its state read from what was measured ──────
const pipeline = computed(() => {
  const d = data.value
  if (!d) return []
  const docs = d.documents
  const comps = d.health.components || {}
  const lat = (name) => {
    const s = stage(name)
    return s && s.n ? { status: 'Healthy', tone: 'good', detail: `p95 ${fmtMs(s.p95)}` } : { status: 'No data', tone: 'muted', detail: '' }
  }
  const ingestion = docs.failed
    ? { status: 'Warning', tone: 'warn', detail: `${fmtNumber(docs.failed)} failed` }
    : { status: 'Healthy', tone: 'good', detail: docs.running_jobs ? `${fmtNumber(docs.running_jobs)} running` : `${fmtNumber(docs.indexed)} indexed` }
  const vector = comps.vector_store
  const indexing = vector === 'ok'
    ? { status: 'Healthy', tone: 'good', detail: 'vector store up' }
    : vector ? { status: 'Down', tone: 'bad', detail: 'vector store' } : { status: 'No data', tone: 'muted', detail: '' }
  const q = d.quality
  const evaluation = !q.available
    ? { status: 'No data', tone: 'muted', detail: '' }
    : q.evaluation_failure_rate > 0.1
      ? { status: 'Warning', tone: 'warn', detail: `${fmtPct(q.evaluation_failure_rate)} failed` }
      : { status: 'Healthy', tone: 'good', detail: `${fmtNumber(q.evaluated)} scored` }
  return [
    { key: 'ingestion', label: 'Ingestion', icon: 'upload', ...ingestion },
    { key: 'indexing', label: 'Indexing', icon: 'layers', ...indexing },
    { key: 'retrieval', label: 'Retrieval', icon: 'search', ...lat('retrieval') },
    { key: 'generation', label: 'Generation', icon: 'sparkles', ...lat('generation') },
    { key: 'evaluation', label: 'Evaluation', icon: 'checkCircle', ...evaluation },
  ]
})

// Per-stage p50 / p95 under the strip: the figures behind each node's status.
const PIPELINE_STAGES = ['retrieval', 'rerank', 'generation', 'evaluation']
const stageRows = computed(() =>
  Object.entries(data.value?.latency?.stages || {})
    .filter(([name, s]) => s.n > 0 && PIPELINE_STAGES.includes(name))
    .map(([name, s]) => ({ name, ...s })))

// ── Alerts: only conditions the stored data actually shows ───────────────────
function ago(iso) {
  const t = new Date(iso).getTime()
  if (Number.isNaN(t)) return ''
  const mins = Math.max(0, Math.round((Date.now() - t) / 60000))
  if (mins < 60) return `${mins}m ago`
  return mins < 1440 ? `${Math.round(mins / 60)}h ago` : `${Math.round(mins / 1440)}d ago`
}

const alerts = computed(() => {
  const d = data.value
  if (!d) return []
  const out = []
  for (const name of d.health.degraded || []) {
    out.push({ key: `down-${name}`, tone: 'bad', text: `${name.replace(/_/g, ' ')} is not responding` })
  }
  if (d.documents.failed) {
    out.push({ key: 'ingest', tone: 'warn', text: `${fmtNumber(d.documents.failed)} document${d.documents.failed === 1 ? '' : 's'} failed to ingest` })
  }
  const q = d.quality
  if (q.available && q.hallucination_rate > 0.1) {
    out.push({ key: 'halluc', tone: 'warn', text: `Low-faithfulness answers at ${fmtPct(q.hallucination_rate)}` })
  }
  if (q.available && q.evaluation_failure_rate > 0.1) {
    out.push({ key: 'evalfail', tone: 'warn', text: `Evaluation failing on ${fmtPct(q.evaluation_failure_rate)} of answers` })
  }
  if (passRate.value !== null && passRate.value < 0.8) {
    out.push({ key: 'gate', tone: 'warn', text: `Gate held back ${fmtPct(1 - passRate.value)} of answers` })
  }
  const errs = d.platform?.available ? d.platform.errors || [] : []
  for (const e of errs.slice(0, 4)) {
    out.push({
      key: `err-${e.error_id}`, tone: e.severity === 'critical' ? 'bad' : 'warn',
      text: truncate(`${e.error_type}: ${e.message}`, 70), when: ago(e.timestamp),
    })
  }
  return out.slice(0, 7)
})

// ── Evaluation donut: how grounded the evaluated answers were ────────────────
const evalSegments = computed(() => {
  const b = data.value?.quality?.faithfulness_buckets
  if (!b) return []
  return [
    { label: 'Well grounded (≥ 0.8)', value: b.high, tone: 'good' },
    { label: 'Partly grounded', value: b.medium, tone: 'warn' },
    { label: 'Low faithfulness (< 0.5)', value: b.low, tone: 'bad' },
  ]
})

// ── Charts ───────────────────────────────────────────────────────────────────
const fade = (ctx, rgb) => {
  const { chart } = ctx
  const area = chart.chartArea
  if (!area) return `rgba(${rgb}, 0.15)`
  const g = chart.ctx.createLinearGradient(0, area.top, 0, area.bottom)
  g.addColorStop(0, `rgba(${rgb}, 0.38)`)
  g.addColorStop(1, `rgba(${rgb}, 0)`)
  return g
}
const ACCENT_RGB = '139, 115, 255'

function lineSet(label, values, color = chartColors().accent) {
  return {
    label, data: values, borderColor: color, borderWidth: 2, tension: 0.35, fill: true, spanGaps: true,
    pointRadius: values.length > 14 ? 0 : 3, pointHoverRadius: 4, pointBackgroundColor: color,
    backgroundColor: (ctx) => fade(ctx, ACCENT_RGB),
  }
}

const labels = computed(() => daily.value.map((d) => dayLabel(d.date)))
const volumeChart = computed(() => ({ labels: labels.value, datasets: [lineSet('Queries', daily.value.map((d) => d.requests))] }))
const ndcgChart = computed(() => ({ labels: labels.value, datasets: [lineSet('nDCG', daily.value.map((d) => d.ndcg ?? null))] }))
const faithChart = computed(() => ({ labels: labels.value, datasets: [lineSet('Faithfulness', daily.value.map((d) => d.faithfulness ?? null))] }))

const lineOptions = computed(() => baseOptions())
// Scores live on 0–1: a fixed axis keeps a flat 0.9 from looking like a cliff.
const unitLineOptions = computed(() => {
  const o = baseOptions({ yMax: 1 })
  o.scales.y.max = 1
  o.scales.y.ticks.precision = 1
  return o
})

onMounted(reload)
</script>
