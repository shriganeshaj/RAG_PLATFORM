<template>
  <div class="page">
    <div class="page-header">
      <div>
        <div class="page-eyebrow mono">TELEMETRY · AGGREGATE</div>
        <h1 class="page-title">Metrics</h1>
        <p class="page-sub text-muted">Aggregated evaluation scores across recent queries.</p>
      </div>
      <span class="badge-base" :class="overallStatus.cls">{{ overallStatus.text }}</span>
    </div>

    <template v-if="summary">
      <h2 class="section-title">Response quality &amp; gate</h2>
      <div class="stat-grid">
        <div class="data-tile">
          <div class="data-tile-label">Total evaluated</div>
          <div class="data-tile-value">{{ summary.total_queries }}</div>
        </div>
        <div class="data-tile">
          <div class="data-tile-label">Block rate</div>
          <div class="data-tile-value" :class="summary.block_rate > 0.2 ? 'v-warn' : 'v-ok'">
            {{ pct(summary.block_rate) }}
          </div>
        </div>
        <div class="data-tile">
          <div class="data-tile-label">Hallucination rate</div>
          <div class="data-tile-value" :class="summary.hallucination_rate > 0.2 ? 'v-warn' : 'v-ok'">
            {{ pct(summary.hallucination_rate) }}
          </div>
        </div>
        <div class="data-tile">
          <div class="data-tile-label">Allowed / Blocked</div>
          <div class="data-tile-value">
            <span class="v-ok">{{ summary.allowed }}</span><span class="v-divider">/</span><span class="v-crit">{{ summary.blocked }}</span>
          </div>
        </div>
      </div>

      <h2 class="section-title">Retrieval &amp; index health</h2>
      <div class="stat-grid">
        <div class="data-tile">
          <div class="data-tile-label">Avg retrieval score</div>
          <div class="data-tile-value">{{ summary.avg_retrieval_score.toFixed(3) }}</div>
        </div>
        <div class="data-tile">
          <div class="data-tile-label">Indexed documents</div>
          <div class="data-tile-value">{{ summary.indexed_documents }}</div>
        </div>
        <div class="data-tile">
          <div class="data-tile-label">Avg chunk size</div>
          <div class="data-tile-value">
            {{ summary.avg_chunk_size_chars.toFixed(0) }}<span class="data-tile-unit">chars</span>
          </div>
        </div>
        <div class="data-tile">
          <div class="data-tile-label">Error rate</div>
          <div class="data-tile-value" :class="summary.error_rate > 0.1 ? 'v-crit' : 'v-ok'">
            {{ pct(summary.error_rate) }}
          </div>
        </div>
      </div>
    </template>

    <div class="panel chart-panel" v-if="summary && summary.total_queries">
      <div class="panel-header">
        <h2 class="panel-title">Average metric scores</h2>
        <span class="panel-note mono">n={{ summary.total_queries }}</span>
      </div>
      <Bar :data="chartData" :options="chartOptions" />
      <div class="chart-legend">
        <span class="legend-item"><i class="swatch sw-ok"></i>Nominal ≥ 0.75</span>
        <span class="legend-item"><i class="swatch sw-warn"></i>Degraded 0.50–0.75</span>
        <span class="legend-item"><i class="swatch sw-crit"></i>Critical &lt; 0.50</span>
      </div>
    </div>

    <!-- Latency Percentiles -->
    <div class="panel latency-panel" v-if="summary && summary.total_queries">
      <div class="panel-header">
        <h2 class="panel-title">Latency percentiles</h2>
        <span class="panel-note mono">MILLISECONDS</span>
      </div>
      <table class="latency-table">
        <thead>
          <tr>
            <th>Phase</th>
            <th class="num">P90 (ms)</th>
            <th class="num">P95 (ms)</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td><span class="phase-cell"><Icon name="search" :size="15" class="phase-icon" />Retrieval</span></td>
            <td class="mono num">{{ fmt(summary.p90_retrieval_ms) }}</td>
            <td class="mono num">{{ fmt(summary.p95_retrieval_ms) }}</td>
          </tr>
          <tr>
            <td><span class="phase-cell"><Icon name="pen" :size="15" class="phase-icon" />Generation</span></td>
            <td class="mono num">{{ fmt(summary.p90_generation_ms) }}</td>
            <td class="mono num">{{ fmt(summary.p95_generation_ms) }}</td>
          </tr>
          <tr>
            <td><span class="phase-cell"><Icon name="chart" :size="15" class="phase-icon" />Evaluation</span></td>
            <td class="mono num">{{ fmt(summary.p90_evaluation_ms) }}</td>
            <td class="mono num">{{ fmt(summary.p95_evaluation_ms) }}</td>
          </tr>
        </tbody>
      </table>
    </div>

    <div v-else-if="summary" class="empty-hint">No evaluated queries yet. Run a query from the Query page to populate metrics.</div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue'
import { Bar } from 'vue-chartjs'
import { Chart as ChartJS, BarElement, CategoryScale, LinearScale, Tooltip } from 'chart.js'
import api from '@/api/client'
import Icon from '@/components/Icon.vue'

ChartJS.register(BarElement, CategoryScale, LinearScale, Tooltip)

const summary = ref(null)

// Read theme tokens so the chart matches the (light) UI instead of the old
// hardcoded dark-theme colors that rendered axis labels invisible.
function cssVar(name, fallback) {
  if (typeof window === 'undefined') return fallback
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim()
  return v || fallback
}

// Bar color is an operational signal, not decoration: a metric is colored by
// the band it falls in, so a degraded score is visible without reading the axis.
function bandColor(v) {
  if (v == null) return cssVar('--color-text-faint', '#676d7a')
  if (v >= 0.75) return cssVar('--color-allow', '#10b981')
  if (v >= 0.5) return cssVar('--color-warn', '#f59e0b')
  return cssVar('--color-block', '#ef4444')
}

const chartData = computed(() => {
  if (!summary.value) return { labels: [], datasets: [] }
  const values = [
    summary.value.avg_context_precision,
    summary.value.avg_context_recall,
    summary.value.avg_faithfulness,
    summary.value.avg_answer_relevance,
    summary.value.avg_hit_rate,
    summary.value.avg_mrr,
    summary.value.avg_ndcg,
  ]
  return {
    labels: ['Context Precision', 'Context Recall', 'Faithfulness', 'Answer Relevance', 'Hit Rate', 'MRR', 'NDCG'],
    datasets: [
      {
        label: 'avg score',
        backgroundColor: values.map(bandColor),
        borderRadius: 6,
        maxBarThickness: 48,
        data: values,
      },
    ],
  }
})

const chartOptions = computed(() => {
  const grid = cssVar('--color-border-subtle', '#1a1c22')
  const tickMuted = cssVar('--color-text-faint', '#676d7a')
  const tickStrong = cssVar('--color-text-muted', '#a7adb8')
  return {
    responsive: true,
    plugins: { legend: { display: false } },
    scales: {
      y: {
        min: 0,
        max: 1,
        grid: { color: grid },
        border: { display: false },
        ticks: { color: tickMuted, font: { family: 'IBM Plex Mono', size: 10 }, stepSize: 0.25 },
      },
      x: {
        grid: { display: false },
        border: { color: cssVar('--color-border', '#24262e') },
        ticks: { color: tickStrong, font: { family: 'IBM Plex Sans', size: 10.5 } },
      },
    },
  }
})

// Headline status for the page — worst band across the gate-relevant rates.
const overallStatus = computed(() => {
  if (!summary.value || !summary.value.total_queries) {
    return { text: 'Standby', cls: 'badge-standby' }
  }
  const s = summary.value
  if (s.error_rate > 0.1 || s.block_rate > 0.35) return { text: 'Critical', cls: 'badge-critical' }
  if (s.block_rate > 0.2 || s.hallucination_rate > 0.2) return { text: 'Degraded', cls: 'badge-warning' }
  return { text: 'Nominal', cls: 'badge-nominal' }
})

async function loadSummary() {
  summary.value = await api.getMetricsSummary({ limit: 200 })
}

function fmt(val) {
  return val != null ? val.toFixed(0) : '—'
}

function pct(val) {
  return val != null ? `${(val * 100).toFixed(1)}%` : '—'
}

onMounted(loadSummary)
</script>

<style scoped>
.page {
  padding: var(--space-7);
  max-width: 1180px;
}

.page-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--space-4);
  margin-bottom: var(--space-6);
}

.page-eyebrow {
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.14em;
  color: var(--color-text-faint);
  margin-bottom: 6px;
}

.page-title {
  font-size: 24px;
  font-weight: 600;
  line-height: 1.2;
  margin: 0 0 var(--space-1) 0;
}

.page-sub {
  font-size: 13px;
  margin: 0;
}

.section-title {
  font-size: 13px;
  font-weight: 600;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--color-text-muted);
  margin: var(--space-6) 0 var(--space-3);
}
.section-title:first-of-type { margin-top: 0; }

.stat-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: var(--space-2);
  margin-bottom: var(--space-4);
}

/* ── Data tile — one metric, monospace, bold neutral text unless state says otherwise ─── */
.data-tile {
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  padding: var(--space-3);
}

.data-tile-label {
  font-size: 11px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.08em;
  color: var(--color-text-muted);
  margin-bottom: var(--space-2);
}

.data-tile-value {
  font-family: var(--font-mono);
  font-size: 28px;
  font-weight: 700;
  color: var(--color-data);
  line-height: 1;
  font-feature-settings: 'tnum' 1;
}

.data-tile-unit {
  font-family: var(--font-mono);
  font-size: 12px;
  font-weight: 400;
  color: var(--color-text-faint);
  margin-left: 4px;
}

.v-warn { color: var(--color-warn); }
.v-ok   { color: var(--color-allow); }
.v-crit { color: var(--color-block); }
.v-divider { color: var(--color-text-faint); margin: 0 6px; font-weight: 400; }

.chart-panel {
  padding: var(--space-4);
  margin-bottom: var(--space-4);
}

.panel-note {
  font-size: 10px;
  letter-spacing: 0.08em;
  color: var(--color-text-faint);
}

.chart-legend {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-4);
  margin-top: var(--space-3);
  padding-top: var(--space-3);
  border-top: 1px solid var(--color-border-subtle);
}
.legend-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 10.5px;
  letter-spacing: 0.04em;
  color: var(--color-text-faint);
  text-transform: uppercase;
  font-weight: 600;
}
.swatch { width: 8px; height: 8px; border-radius: 1px; display: inline-block; }
.sw-ok   { background: var(--color-allow); }
.sw-warn { background: var(--color-warn); }
.sw-crit { background: var(--color-block); }

.empty-hint {
  padding: var(--space-6);
  border: 1px dashed var(--color-border-strong);
  border-radius: var(--radius-md);
  font-size: 13px;
  color: var(--color-text-muted);
  text-align: center;
  background: var(--color-surface);
}

.latency-panel {
  padding: var(--space-4);
}

.latency-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}
.latency-table th {
  text-align: left;
  font-size: 10px;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--color-text-muted);
  font-weight: 600;
  padding: 0 0 var(--space-2);
  border-bottom: 1px solid var(--color-border-subtle);
}
.latency-table th.num { text-align: right; }
.latency-table td {
  padding: var(--space-3) 0;
  border-bottom: 1px solid var(--color-border-subtle);
  color: var(--color-text-muted);
}
.latency-table tbody tr:last-child td { border-bottom: none; }
.latency-table td.num {
  text-align: right;
  font-family: var(--font-mono);
  font-size: 14px;
  font-weight: 700;
  color: var(--color-data);
  font-feature-settings: 'tnum' 1;
}
.phase-cell { display: inline-flex; align-items: center; gap: 9px; font-weight: 500; color: var(--color-text); }
.phase-icon { color: var(--color-accent); }

@media (max-width: 700px) {
  .stat-grid { grid-template-columns: 1fr; }
}
</style>
