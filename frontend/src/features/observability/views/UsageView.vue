<template>
  <div class="page">
    <div class="page-head">
      <div>
        <h1 class="page-title">Token &amp; Request Usage</h1>
        <p class="page-sub text-muted">
          Estimated input/output tokens, latency and request volume per generation call.
          <span class="lf-note">Token counts are estimated (cl100k_base) — same convention as context budgeting.</span>
        </p>
      </div>
      <button class="btn-ghost" :disabled="loading" @click="loadAll">
        <Icon name="refresh" :size="15" :class="{ spinning: loading }" /> Refresh
      </button>
    </div>

    <div class="filter-bar">
      <div class="preset-group">
        <button
          v-for="p in PRESETS" :key="p.key"
          class="preset" :class="{ 'preset-active': activePreset === p.key }"
          @click="applyPreset(p.key)"
        >{{ p.label }}</button>
      </div>
      <div class="preset-group">
        <button
          v-for="g in GRANULARITIES" :key="g.key"
          class="preset" :class="{ 'preset-active': granularity === g.key }"
          @click="granularity = g.key; loadAll()"
        >{{ g.label }}</button>
      </div>
      <div class="custom-range">
        <input type="date" v-model="startDate" class="date-input" @change="activePreset = 'custom'; loadAll()" />
        <span class="range-dash">→</span>
        <input type="date" v-model="endDate" class="date-input" @change="activePreset = 'custom'; loadAll()" />
      </div>
    </div>

    <div v-if="forbidden" class="error-banner">
      <Icon name="shield" :size="15" />
      <span>Usage requires admin access. Sign in with an administrator account to view this page.</span>
    </div>
    <div v-else-if="error" class="error-banner"><Icon name="ban" :size="15" /> {{ error }}</div>

    <div v-if="loading && !data" class="loading-block">
      <span class="spinner"></span> Loading usage…
    </div>

    <template v-else-if="data">
      <div class="stat-grid">
        <DataTile label="Requests" :value="t.total_requests" />
        <DataTile label="Input Tokens" :value="t.input_tokens" />
        <DataTile label="Output Tokens" :value="t.output_tokens" />
        <DataTile label="Total Tokens" :value="t.total_tokens" />
        <DataTile label="Unique Users" :value="t.unique_users" />
        <DataTile label="Avg Latency" :value="t.avg_latency_ms" unit="ms" />
        <DataTile label="P50 Latency" :value="t.p50_latency_ms" unit="ms" />
        <DataTile label="P95 Latency" :value="t.p95_latency_ms" unit="ms" />
      </div>

      <div class="chart-grid">
        <ChartCard :title="`Input vs output tokens (${granularity === 'month' ? 'monthly' : 'daily'})`" wide>
          <Bar v-if="charts.tokens" :data="charts.tokens" :options="stackedBarOpts" />
        </ChartCard>
        <ChartCard title="Requests over time">
          <Line v-if="charts.requests" :data="charts.requests" :options="lineOpts" />
        </ChartCard>
        <ChartCard title="Avg latency over time (ms)">
          <Line v-if="charts.latency" :data="charts.latency" :options="lineOpts" />
        </ChartCard>
      </div>

      <div class="two-col">
        <div>
          <div class="section-title">Top users by tokens</div>
          <div class="table-wrap">
            <table class="data-table">
              <thead><tr><th>User</th><th>Tokens</th><th>Requests</th></tr></thead>
              <tbody>
                <tr v-for="u in data.top_users || []" :key="u.user_id">
                  <td class="user-email">{{ u.email || u.display_name || u.user_id }}</td>
                  <td class="num">{{ fmtNum(u.total_tokens) }}</td>
                  <td class="num">{{ u.request_count }}</td>
                </tr>
                <tr v-if="!(data.top_users || []).length"><td colspan="3" class="empty">No usage yet.</td></tr>
              </tbody>
            </table>
          </div>
        </div>
        <div>
          <div class="section-title">Top models by tokens</div>
          <div class="table-wrap">
            <table class="data-table">
              <thead><tr><th>Model</th><th>Tokens</th><th>Requests</th><th>Avg Latency</th></tr></thead>
              <tbody>
                <tr v-for="m in data.top_models || []" :key="m.model">
                  <td class="mono">{{ m.model }}</td>
                  <td class="num">{{ fmtNum(m.total_tokens) }}</td>
                  <td class="num">{{ m.request_count }}</td>
                  <td class="num">{{ m.avg_latency_ms ?? '—' }}</td>
                </tr>
                <tr v-if="!(data.top_models || []).length"><td colspan="4" class="empty">No usage yet.</td></tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </template>
  </div>
</template>

<script setup>
import { computed, h, onMounted, ref } from 'vue'
import { Bar, Line } from 'vue-chartjs'
import {
  BarElement, CategoryScale, Chart as ChartJS, Filler, Legend, LinearScale,
  LineElement, PointElement, Tooltip,
} from 'chart.js'
import api from '@/api/client'
import Icon from '@/components/Icon.vue'

ChartJS.register(
  BarElement, LineElement, PointElement, CategoryScale, LinearScale,
  Tooltip, Legend, Filler,
)

// Small presentational component, same shape as AnalyticsView.vue's DataTile —
// duplicated rather than extracted, since it is a few lines and the two views
// otherwise have no shared state to justify a dependency between them.
const DataTile = (props) => h('div', { class: 'data-tile' }, [
  h('div', { class: 'data-tile-label' }, props.label),
  h('div', { class: 'data-tile-value' }, [
    props.value === null || props.value === undefined ? '—' : fmtNum(props.value),
    props.unit ? h('span', { class: 'data-tile-unit' }, props.unit) : null,
  ]),
])
DataTile.props = ['label', 'value', 'unit']

const ChartCard = (props, { slots }) => h(
  'div', { class: ['chart-card', props.wide ? 'chart-wide' : ''] },
  [h('div', { class: 'chart-title' }, props.title), h('div', { class: 'chart-body' }, slots.default?.())],
)
ChartCard.props = ['title', 'wide']

const PRESETS = [
  { key: 'today', label: 'Today' },
  { key: '7d', label: 'Last 7 days' },
  { key: '30d', label: 'Last 30 days' },
  { key: '90d', label: 'Last 90 days' },
]
const GRANULARITIES = [
  { key: 'day', label: 'Daily' },
  { key: 'month', label: 'Monthly' },
]

const activePreset = ref('30d')
const granularity = ref('day')
const startDate = ref('')
const endDate = ref('')
const loading = ref(false)
const error = ref('')
const forbidden = ref(false)
const data = ref(null)

const t = computed(() => data.value?.totals || {})

function isoDay(d) {
  return d.toISOString().slice(0, 10)
}

function applyPreset(key) {
  activePreset.value = key
  const today = new Date()
  const start = new Date(today)
  if (key === 'today') {
    // start = end = today
  } else {
    start.setDate(start.getDate() - Number(key.replace('d', '')) + 1)
  }
  startDate.value = isoDay(start)
  endDate.value = isoDay(today)
  loadAll()
}

async function loadAll() {
  loading.value = true
  error.value = ''
  forbidden.value = false
  try {
    data.value = await api.usageOverview({
      start_date: startDate.value, end_date: endDate.value, granularity: granularity.value,
    })
  } catch (e) {
    if (e?.response?.status === 403) forbidden.value = true
    else error.value = e?.response?.data?.detail || e.message || 'Failed to load usage.'
  } finally {
    loading.value = false
  }
}

const C = { input: '#4f7cff', output: '#22a06b', warn: '#d98b1f' }

const charts = computed(() => {
  const rows = data.value?.over_time || []
  if (!rows.length) return {}
  return {
    tokens: {
      labels: rows.map((r) => r.bucket),
      datasets: [
        { label: 'Input tokens', data: rows.map((r) => r.input_tokens), backgroundColor: C.input },
        { label: 'Output tokens', data: rows.map((r) => r.output_tokens), backgroundColor: C.output },
      ],
    },
    requests: {
      labels: rows.map((r) => r.bucket),
      datasets: [{
        label: 'Requests', data: rows.map((r) => r.requests),
        borderColor: C.input, backgroundColor: 'rgba(79,124,255,0.14)',
        borderWidth: 2, pointRadius: rows.length > 40 ? 0 : 2, tension: 0.3, fill: true,
      }],
    },
    latency: {
      labels: rows.map((r) => r.bucket),
      datasets: [{
        label: 'Avg latency (ms)', data: rows.map((r) => r.avg_latency_ms ?? 0),
        borderColor: C.warn, backgroundColor: 'rgba(217,139,31,0.14)',
        borderWidth: 2, pointRadius: rows.length > 40 ? 0 : 2, tension: 0.3, fill: true,
      }],
    },
  }
})

const baseOpts = {
  responsive: true,
  maintainAspectRatio: false,
  interaction: { intersect: false, mode: 'index' },
  plugins: { legend: { display: false }, tooltip: { padding: 8 } },
  scales: {
    x: { grid: { display: false }, ticks: { maxRotation: 0, autoSkipPadding: 16, font: { size: 10 } } },
    y: { beginAtZero: true, grid: { color: 'rgba(140,150,170,0.14)' }, ticks: { font: { size: 10 }, precision: 0 } },
  },
}
const lineOpts = { ...baseOpts }
const stackedBarOpts = {
  ...baseOpts,
  plugins: { ...baseOpts.plugins, legend: { display: true, position: 'bottom', labels: { boxWidth: 10, font: { size: 10 } } } },
  scales: { x: { ...baseOpts.scales.x, stacked: true }, y: { ...baseOpts.scales.y, stacked: true } },
}

function fmtNum(v) {
  if (typeof v !== 'number') return v
  if (!Number.isInteger(v)) return v.toFixed(2)
  return v >= 10000 ? v.toLocaleString() : String(v)
}

onMounted(() => applyPreset('30d'))
</script>

<style scoped>
.page { padding: var(--space-7); max-width: 1180px; }
.page-head { display: flex; justify-content: space-between; align-items: flex-start; gap: var(--space-4); margin-bottom: var(--space-4); }
.page-title { font-size: 24px; font-weight: 700; margin: 0 0 4px; }
.page-sub { font-size: 13.5px; margin: 0; }
.lf-note { color: var(--color-text-faint); }

.filter-bar {
  display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-3);
  padding: var(--space-2) var(--space-3); margin-bottom: var(--space-4);
  background: var(--color-surface-sunken); border: 1px solid var(--color-border-subtle);
  border-radius: var(--radius-md);
}
.preset-group { display: flex; gap: 2px; }
.preset {
  border: 1px solid transparent; background: transparent; cursor: pointer;
  padding: 5px 11px; border-radius: var(--radius-sm); font-size: 12px; font-weight: 600;
  color: var(--color-text-muted); transition: all var(--transition-base);
}
.preset:hover { color: var(--color-text); background: var(--color-surface); }
.preset-active { background: var(--color-surface); border-color: var(--color-accent); color: var(--color-accent); }
.custom-range { display: flex; align-items: center; gap: var(--space-2); margin-left: auto; }
.range-dash { color: var(--color-text-faint); font-size: 12px; }
.date-input {
  background: var(--color-surface); border: 1px solid var(--color-border);
  border-radius: var(--radius-sm); padding: 5px 8px; font-size: 12px;
  color: var(--color-text); font-family: var(--font-mono);
}

.section-title {
  font-size: 11px; font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase;
  color: var(--color-text-muted); margin: var(--space-5) 0 var(--space-3);
}
.stat-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: var(--space-2); margin-bottom: var(--space-4); }
.data-tile { background: var(--color-surface); border: 1px solid var(--color-border); border-radius: var(--radius-md); padding: var(--space-3); }
.data-tile-label { font-size: 10.5px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.08em; color: var(--color-text-muted); margin-bottom: var(--space-2); }
.data-tile-value { font-family: var(--font-mono); font-size: 28px; font-weight: 700; color: var(--color-data); line-height: 1; font-feature-settings: 'tnum' 1; }
.data-tile-unit { font-family: var(--font-mono); font-size: 11px; font-weight: 400; color: var(--color-text-faint); margin-left: 4px; }

.chart-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(340px, 1fr)); gap: var(--space-3); margin-bottom: var(--space-4); }
.chart-card { background: var(--color-surface); border: 1px solid var(--color-border); border-radius: var(--radius-md); padding: var(--space-3); }
.chart-wide { grid-column: 1 / -1; }
.chart-title { font-size: 11px; font-weight: 600; letter-spacing: 0.06em; text-transform: uppercase; color: var(--color-text-muted); margin-bottom: var(--space-3); }
.chart-body { height: 210px; position: relative; }

.two-col { display: grid; grid-template-columns: repeat(auto-fit, minmax(380px, 1fr)); gap: var(--space-4); }
.table-wrap { overflow-x: auto; border: 1px solid var(--color-border); border-radius: var(--radius-md); background: var(--color-surface); margin-bottom: var(--space-4); }
.data-table { width: 100%; border-collapse: collapse; font-size: 12px; }
.data-table th {
  text-align: left; padding: 8px 10px; font-size: 10px; font-weight: 700;
  letter-spacing: 0.06em; text-transform: uppercase; color: var(--color-text-muted);
  border-bottom: 1px solid var(--color-border); white-space: nowrap;
}
.data-table td { padding: 7px 10px; border-bottom: 1px solid var(--color-border-subtle); vertical-align: middle; }
.data-table tr:last-child td { border-bottom: none; }
.data-table tr:hover td { background: var(--color-surface-sunken); }
.num { font-family: var(--font-mono); font-weight: 600; color: var(--color-data); text-align: right; font-feature-settings: 'tnum' 1; white-space: nowrap; }
.empty { text-align: center; color: var(--color-text-faint); padding: var(--space-4); font-style: italic; }
.user-email { font-weight: 600; }

.btn-ghost {
  display: inline-flex; align-items: center; gap: 6px; background: var(--color-surface);
  border: 1px solid var(--color-border); border-radius: var(--radius-sm);
  padding: 6px 12px; font-size: 12px; font-weight: 600; color: var(--color-text-muted); cursor: pointer;
}
.btn-ghost:hover:not(:disabled) { color: var(--color-text); border-color: var(--color-accent); }
.btn-primary {
  background: var(--gradient-accent); color: var(--color-accent-contrast); border: none;
  border-radius: var(--radius-sm); font-weight: 600; cursor: pointer;
}
.btn-sm { padding: 4px 10px; font-size: 11.5px; }
.spinning { animation: spin 0.9s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }

.error-banner {
  display: flex; align-items: center; gap: var(--space-3); flex-wrap: wrap;
  padding: var(--space-3) var(--space-4); margin-bottom: var(--space-4);
  background: var(--color-block-dim); border: 1px solid var(--color-block-line);
  border-radius: var(--radius-md); font-size: 12.5px; color: var(--color-text);
}
.loading-block { display: flex; align-items: center; gap: var(--space-3); padding: var(--space-6); color: var(--color-text-muted); font-size: 13px; }
.spinner { width: 14px; height: 14px; border: 2px solid var(--color-border); border-top-color: var(--color-accent); border-radius: 50%; animation: spin 0.7s linear infinite; }
</style>
