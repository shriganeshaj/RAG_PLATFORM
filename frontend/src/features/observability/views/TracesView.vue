<template>
  <div class="page">
    <div class="page-header">
      <div>
        <div class="page-eyebrow mono">TELEMETRY · EVENT LOG</div>
        <h1 class="page-title">Traces</h1>
        <p class="page-sub text-muted">Every query, span by span — retrieval, generation, evaluation, MCP decision.</p>
      </div>
      <div class="header-actions">
        <span class="count-readout mono">{{ traces.length }} <span class="count-unit">REC</span></span>
        <button class="refresh-btn" @click="loadTraces"><Icon name="refresh" :size="14" :stroke-width="1.5" /> Refresh</button>
      </div>
    </div>

    <div class="panel table-wrap">
      <table class="trace-table">
        <thead>
          <tr>
            <th>Trace</th>
            <th>Query</th>
            <th>Mode</th>
            <th>Decision</th>
            <th class="num">Faithfulness</th>
            <th class="num">Ctx. Precision</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="t in traces" :key="t.trace_id" class="trace-row" @click="goToDetail(t.trace_id)">
            <td class="mono text-faint">{{ t.trace_id.slice(-10) }}</td>
            <td class="query-cell">{{ t.query }}</td>
            <td><span class="mode-tag mono">{{ t.mode }}</span></td>
            <td>
              <span v-if="t.blocked === true" class="badge-base badge-critical"><span class="badge-dot"></span>Block</span>
              <span v-else-if="t.blocked === false" class="badge-base badge-nominal"><span class="badge-dot"></span>Allow</span>
              <span v-else class="badge-base badge-standby"><span class="badge-dot"></span>Pending</span>
            </td>
            <td class="num readout" :class="bandClass(t.metrics?.faithfulness)">{{ t.metrics ? t.metrics.faithfulness.toFixed(2) : '—' }}</td>
            <td class="num readout" :class="bandClass(t.metrics?.context_precision)">{{ t.metrics ? t.metrics.context_precision.toFixed(2) : '—' }}</td>
            <td class="arrow-cell text-faint"><Icon name="arrowRight" :size="16" /></td>
          </tr>
        </tbody>
      </table>

      <div v-if="!traces.length" class="empty-hint">No traces yet. Run a query from the Query page.</div>
    </div>
  </div>
</template>

<script setup>
import { ref, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import api from '@/api/client'
import Icon from '@/components/Icon.vue'

const traces = ref([])
const router = useRouter()

async function loadTraces() {
  traces.value = await api.listTraces({ limit: 100 })
}

// Numeric readouts carry their own state color — a degraded score is visible
// while scanning the column, without cross-referencing the decision badge.
function bandClass(v) {
  if (v == null) return 'r-none'
  if (v >= 0.75) return 'r-ok'
  if (v >= 0.5) return 'r-warn'
  return 'r-crit'
}

function goToDetail(traceId) {
  router.push(`/traces/${traceId}`)
}

onMounted(loadTraces)
</script>

<style scoped>
.page {
  padding: var(--space-7);
  max-width: 1180px;
}

.page-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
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

.header-actions {
  display: flex;
  align-items: center;
  gap: var(--space-3);
}

.count-readout {
  font-size: 15px;
  font-weight: 700;
  color: var(--color-data);
  font-feature-settings: 'tnum' 1;
}
.count-unit {
  font-size: 10px;
  font-weight: 500;
  color: var(--color-text-faint);
  letter-spacing: 0.08em;
}

.refresh-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  color: var(--color-text-muted);
  padding: 7px var(--space-3);
  border-radius: var(--radius-md);
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  transition: border-color var(--transition-fast), color var(--transition-fast);
}
.refresh-btn:hover { border-color: var(--color-accent-border); color: var(--color-accent); }

.table-wrap {
  overflow: hidden;
  padding: 0;
}

.trace-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}

.trace-table th {
  text-align: left;
  color: var(--color-text-muted);
  font-size: 10px;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  font-weight: 600;
  padding: var(--space-2) var(--space-4);
  background: var(--color-surface-sunken);
  border-bottom: 1px solid var(--color-border);
}
.trace-table th.num { text-align: right; }

.trace-row {
  cursor: pointer;
  transition: background var(--transition-fast);
}

.trace-row:hover {
  background: var(--color-surface-raised);
}

.trace-table td {
  padding: var(--space-2) var(--space-4);
  border-bottom: 1px solid var(--color-border-subtle);
}
.trace-table tbody tr:last-child td { border-bottom: none; }
.trace-table td.num { text-align: right; }

/* Telemetry values are monospace, tabular, and carry their band color. */
.readout {
  font-family: var(--font-mono);
  font-size: 13px;
  font-weight: 600;
  font-feature-settings: 'tnum' 1;
}
.r-ok   { color: var(--color-allow); }
.r-warn { color: var(--color-warn); }
.r-crit { color: var(--color-block); }
.r-none { color: var(--color-text-faint); }

.query-cell {
  max-width: 320px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-weight: 500;
}

.mode-tag {
  font-size: 10px;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.06em;
  color: var(--color-text-muted);
  background: var(--color-surface-raised);
  border: 1px solid var(--color-border);
  padding: 2px 7px;
  border-radius: var(--radius-sm);
}

.badge-dot { width: 5px; height: 5px; border-radius: var(--radius-full); background: currentColor; }

.arrow-cell { width: 36px; text-align: right; }
.trace-row:hover .arrow-cell { color: var(--color-accent); }

.empty-hint {
  margin: var(--space-5);
  padding: var(--space-6);
  border: 1px dashed var(--color-border-strong);
  border-radius: var(--radius-md);
  font-size: 13px;
  color: var(--color-text-muted);
  text-align: center;
}
</style>
