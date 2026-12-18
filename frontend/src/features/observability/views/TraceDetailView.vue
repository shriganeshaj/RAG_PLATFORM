<template>
  <div class="page" v-if="trace">
    <RouterLink to="/traces" class="back-link"><Icon name="arrowLeft" :size="14" /> All traces</RouterLink>

    <div class="page-header">
      <div>
        <div class="page-eyebrow mono">TRACE · {{ trace.trace_id }}</div>
        <h1 class="page-title">{{ trace.query }}</h1>
      </div>
    </div>

    <div class="layout">
      <div class="main-col">
        <div class="panel span-block" v-for="(span, name) in trace.spans" :key="name">
          <div class="span-header">
            <span class="span-name">
              <Icon :name="spanIcon(name)" :size="14" :stroke-width="1.5" class="span-icon" />{{ name }}
            </span>
            <span class="span-latency mono" v-if="spanMs(span) !== null">
              {{ spanMs(span) }}<span class="span-latency-unit">ms</span>
            </span>
          </div>
          <pre class="span-data mono">{{ formatData(span.data) }}</pre>
        </div>

        <div class="panel span-block">
          <div class="span-header">
            <span class="span-name"><Icon name="chat" :size="14" :stroke-width="1.5" class="span-icon" />final answer</span>
            <span class="badge-base" :class="trace.blocked ? 'badge-critical' : 'badge-nominal'">
              <span class="badge-dot"></span>{{ trace.blocked ? 'Blocked' : 'Allowed' }}
            </span>
          </div>
          <p class="answer-text">{{ trace.answer }}</p>
        </div>
      </div>

      <div class="side-col">
        <MCPGate :decision="trace.mcp_decision" :metrics="trace.metrics" />
      </div>
    </div>
  </div>
  <div v-else class="page loading-page">
    <span class="page-spinner"></span>
    <p class="text-muted">Loading trace…</p>
  </div>
</template>

<script setup>
import { ref, onMounted } from 'vue'
import MCPGate from '@/features/mcp/components/MCPGate.vue'
import Icon from '@/components/Icon.vue'
import api from '@/api/client'
import { spanMs } from '@/utils/trace'

const props = defineProps({ traceId: { type: String, required: true } })
const trace = ref(null)

function formatData(data) {
  return JSON.stringify(data, null, 2)
}

function spanIcon(name) {
  const map = { retrieval: 'search', generation: 'pen', evaluation: 'chart' }
  return map[name] || 'activity'
}

onMounted(async () => {
  trace.value = await api.getTrace(props.traceId)
})
</script>

<style scoped>
.page {
  padding: var(--space-7);
  max-width: 1180px;
}

.loading-page {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--space-3);
  padding-top: var(--space-8);
}
.page-spinner { width: 24px; height: 24px; border: 3px solid var(--color-border-strong); border-top-color: var(--color-accent); border-radius: 50%; animation: spin 0.8s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }

.back-link {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--color-text-muted);
  text-decoration: none;
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.06em;
  text-transform: uppercase;
  margin-bottom: var(--space-4);
  transition: color var(--transition-fast);
}
.back-link:hover { color: var(--color-accent); }

.page-header {
  margin-bottom: var(--space-5);
}

.page-eyebrow {
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.12em;
  color: var(--color-text-faint);
  margin-bottom: 6px;
  word-break: break-all;
}

.page-title {
  font-size: 24px;
  font-weight: 600;
  line-height: 1.3;
  margin: 0;
  color: var(--color-text);
}

.layout {
  display: grid;
  grid-template-columns: 1fr 360px;
  gap: var(--space-4);
  align-items: start;
}

.main-col {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}

.span-block {
  padding: var(--space-3) var(--space-4);
}

.span-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: var(--space-3);
  padding-bottom: var(--space-2);
  border-bottom: 1px solid var(--color-border-subtle);
}

.span-name {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-weight: 600;
  font-size: 12px;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--color-text-muted);
}
.span-icon { color: var(--color-accent); }

/* Latency is telemetry — bold neutral mono, unit de-emphasised. */
.span-latency {
  font-size: 14px;
  font-weight: 700;
  color: var(--color-data);
  font-feature-settings: 'tnum' 1;
  line-height: 1;
}
.span-latency-unit {
  font-size: 11px;
  font-weight: 400;
  color: var(--color-text-faint);
  margin-left: 3px;
}

.span-data {
  font-size: 11.5px;
  color: var(--color-text-muted);
  background: var(--color-surface-sunken);
  border: 1px solid var(--color-border-subtle);
  padding: var(--space-3);
  border-radius: var(--radius-sm);
  overflow-x: auto;
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
  line-height: 1.6;
  max-height: 340px;
}

.answer-text {
  font-size: 14px;
  line-height: 1.7;
  margin: 0;
}

.badge-dot { width: 5px; height: 5px; border-radius: var(--radius-full); background: currentColor; }

.side-col {
  position: sticky;
  top: var(--space-7);
}

@media (max-width: 900px) {
  .layout { grid-template-columns: 1fr; }
  .side-col { position: static; }
}
</style>
