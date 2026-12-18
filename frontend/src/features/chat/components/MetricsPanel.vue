<template>
  <div v-if="msg.metrics" class="metrics-panel">
    <SectionLabel>Evaluation</SectionLabel>
    <div class="metric-row" v-for="m in metricsDisplay(msg.metrics)" :key="m.label">
      <div class="metric-header">
        <span class="metric-label">{{ m.label }}</span>
        <span class="metric-pct" :style="{ color: m.color }">{{ m.pct }}%</span>
      </div>
      <div class="metric-bar-wrap">
        <div class="metric-bar" :style="{ width: m.pct + '%', background: m.color }"></div>
      </div>
    </div>
  </div>
  <div v-else-if="msg.streaming && !msg.isSummary && !msg.noAnswer && !msg.route" class="metrics-panel metrics-pending">
    <SectionLabel>Evaluation</SectionLabel>
    <div class="pending-inner">
      <span class="pending-spinner"></span>
      <p class="pending-text">Generating…</p>
    </div>
  </div>
  <div v-else-if="!msg.loading && !msg.isSummary && !msg.noAnswer && !msg.route" class="metrics-panel metrics-pending">
    <SectionLabel>Evaluation</SectionLabel>
    <div class="pending-inner">
      <span class="pending-spinner"></span>
      <p class="pending-text">Evaluating in background…</p>
    </div>
  </div>
</template>

<script setup>
import { metricsDisplay } from '@/features/chat/metrics'
import SectionLabel from './SectionLabel.vue'

defineProps({
  msg: { type: Object, required: true },
})
</script>

<style scoped>
/* Per-answer scores as a compact grid under the answer; the newest answer's scores are
   also in the bar under the workspace. */
.metrics-panel {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(128px, 1fr));
  gap: var(--space-3) var(--space-4);
  background: var(--color-surface-sunken);
  border: 1px solid var(--color-border-subtle);
  border-radius: var(--radius-md);
  padding: var(--space-3) var(--space-4);
  min-width: 0;
}
.metrics-panel > :first-child { grid-column: 1 / -1; }
.metrics-pending { display: flex; flex-direction: column; }
.metrics-pending > :first-child { grid-column: auto; }
.pending-inner { display: flex; align-items: center; gap: var(--space-2); }
.pending-text { font-size: 10.5px; font-weight: 600; letter-spacing: 0.06em; text-transform: uppercase; color: var(--color-text-faint); margin: 0; }
.pending-spinner { width: 12px; height: 12px; border: 2px solid var(--color-border); border-top-color: var(--color-accent); border-radius: 50%; animation: spin 0.7s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }

.metric-header { display: flex; justify-content: space-between; align-items: baseline; margin-bottom: 4px; }
.metric-label { font-size: 10px; font-weight: 600; letter-spacing: 0.05em; text-transform: uppercase; color: var(--color-text-muted); }
.metric-pct   { font-size: 12px; font-weight: 700; font-family: var(--font-mono); font-feature-settings: 'tnum' 1; }
.metric-bar-wrap { background: var(--color-border); border-radius: var(--radius-sm); height: 4px; overflow: hidden; }
.metric-bar { height: 100%; border-radius: var(--radius-sm); transition: width var(--transition-slow); }

</style>
