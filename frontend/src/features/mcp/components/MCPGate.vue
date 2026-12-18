<template>
  <div class="gate" :class="decision ? (decision.allow ? 'gate-allow' : 'gate-block') : 'gate-idle'">
    <div class="gate-header">
      <span class="gate-label">MCP Decision</span>
      <span v-if="decision" class="gate-state mono" :class="decision.allow ? 'state-allow' : 'state-block'">
        {{ decision.allow ? 'ALLOW' : 'BLOCK' }}
      </span>
      <span v-else class="gate-state mono state-idle">STANDBY</span>
    </div>

    <div class="gate-track">
      <div class="gate-rail-line" />
      <div class="gate-zone gate-zone-block" :style="{ width: blockZoneWidth + '%' }" />
      <div
        class="gate-needle"
        :style="{ left: needlePosition + '%' }"
        :class="decision ? (decision.allow ? 'needle-allow' : 'needle-block') : 'needle-idle'"
      />
    </div>
    <div class="gate-scale mono">
      <span>0.00</span><span>0.50</span><span>1.00</span>
    </div>

    <div class="gate-metrics">
      <div class="gate-metric" v-for="m in metricRows" :key="m.key">
        <span class="gate-metric-name text-muted">{{ m.label }}</span>
        <div class="gate-metric-bar">
          <div
            class="gate-metric-fill"
            :style="{ width: (m.value * 100) + '%' }"
            :class="m.passed ? 'fill-pass' : 'fill-fail'"
          />
          <div v-if="m.threshold !== null" class="gate-metric-threshold" :style="{ left: (m.threshold * 100) + '%' }" />
        </div>
        <span class="gate-metric-value mono">{{ m.value !== null ? m.value.toFixed(2) : '—' }}</span>
      </div>
    </div>

    <div v-if="decision" class="gate-reason mono">
      <span class="gate-reason-key">REASON</span> {{ decision.reason }}
    </div>
    <div v-else class="gate-reason text-faint mono">
      <span class="gate-reason-key">REASON</span> awaiting evaluation…
    </div>
  </div>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  decision: { type: Object, default: null },
  metrics: { type: Object, default: null },
})

const blockZoneWidth = computed(() => {
  if (!props.decision) return 0
  const t = props.decision.thresholds_applied || {}
  return Math.min((t.faithfulness_min || 0) * 100, (t.context_precision_min || 0) * 100)
})

const needlePosition = computed(() => {
  if (!props.metrics) return 50
  // Composite position driven by the lower of the two gating metrics.
  const lowest = Math.min(props.metrics.context_precision, props.metrics.faithfulness)
  return Math.max(2, Math.min(98, lowest * 100))
})

const metricRows = computed(() => {
  if (!props.metrics) {
    return [
      { key: 'cp', label: 'Context Precision', value: 0, threshold: null, passed: true },
      { key: 'f', label: 'Faithfulness', value: 0, threshold: null, passed: true },
    ]
  }
  const t = props.decision?.thresholds_applied || {}
  return [
    {
      key: 'cp',
      label: 'Context Precision',
      value: props.metrics.context_precision,
      threshold: t.context_precision_min ?? null,
      passed: t.context_precision_min == null || props.metrics.context_precision >= t.context_precision_min,
    },
    {
      key: 'f',
      label: 'Faithfulness',
      value: props.metrics.faithfulness,
      threshold: t.faithfulness_min ?? null,
      passed: t.faithfulness_min == null || props.metrics.faithfulness >= t.faithfulness_min,
    },
    {
      key: 'cr',
      label: 'Context Recall',
      value: props.metrics.context_recall,
      threshold: null,
      passed: true,
    },
    {
      key: 'ar',
      label: 'Answer Relevance',
      value: props.metrics.answer_relevance,
      threshold: null,
      passed: true,
    },
  ]
})
</script>

<style scoped>
/* The gate is the highest-urgency readout in the dashboard: a single ALLOW /
   BLOCK state, the threshold zone it was judged against, and the metrics that
   drove it. A glass-like panel — soft shadow + border — with color reserved
   for the decision itself. */
.gate {
  padding: var(--space-5);
  border-radius: var(--radius-lg);
  border: 1px solid var(--color-border);
  background: var(--color-surface);
  box-shadow: var(--shadow-sm);
  transition: border-color var(--transition-slow), background var(--transition-slow);
}

.gate-allow {
  border-color: var(--color-allow-line);
}

/* A block is a fault condition — left rule, soft gradient tint fading into
   the panel, like a glass-panel alert rather than a flat block of color. */
.gate-block {
  border-color: var(--color-block-line);
  border-left: 3px solid var(--color-block);
  background: linear-gradient(120deg, rgba(239, 68, 68, 0.10), transparent 65%), var(--color-surface);
}

.gate-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: var(--space-4);
  padding-bottom: var(--space-2);
  border-bottom: 1px solid var(--color-border-subtle);
}

.gate-label {
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--color-text-muted);
}

.gate-state {
  font-size: 22px;
  font-weight: 700;
  letter-spacing: 0.04em;
  line-height: 1;
}

.state-allow {
  color: var(--color-allow);
}

/* Motion signals operational state — a block gets a soft, slow glow pulse
   rather than a hard blink, matching the panel's overall glass-soft feel. */
.state-block {
  color: var(--color-block);
  animation: alert-glow 2.2s ease-in-out infinite;
}
@keyframes alert-glow {
  0%, 100% { text-shadow: 0 0 0 rgba(239, 68, 68, 0); }
  50% { text-shadow: 0 0 14px rgba(239, 68, 68, 0.55); }
}

.state-idle {
  color: var(--color-text-faint);
}

.gate-track {
  position: relative;
  height: 24px;
}

.gate-rail-line {
  position: absolute;
  top: 50%;
  left: 0;
  right: 0;
  height: 2px;
  background: var(--color-border);
  transform: translateY(-50%);
}

/* Reject zone — everything left of the lower of the two applied thresholds,
   matching the needle, which tracks the lower of the two gating metrics. */
.gate-zone-block {
  position: absolute;
  top: 50%;
  left: 0;
  height: 2px;
  background: var(--color-block);
  opacity: 0.55;
  transform: translateY(-50%);
  transition: width var(--transition-slow);
}

.gate-needle {
  position: absolute;
  top: 0;
  width: 3px;
  height: 24px;
  border-radius: 1px;
  transform: translateX(-50%);
  transition: left 500ms cubic-bezier(0.22, 1, 0.36, 1), background var(--transition-slow);
}

.needle-allow {
  background: var(--color-allow);
  box-shadow: 0 0 8px rgba(16, 185, 129, 0.45);
}

.needle-block {
  background: var(--color-block);
  box-shadow: 0 0 8px rgba(239, 68, 68, 0.5);
}

.needle-idle {
  background: var(--color-text-faint);
}

.gate-scale {
  display: flex;
  justify-content: space-between;
  font-size: 9.5px;
  color: var(--color-text-faint);
  margin: 2px 0 var(--space-4);
  letter-spacing: 0.04em;
}

.gate-metrics {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  margin-bottom: var(--space-3);
}

.gate-metric {
  display: grid;
  grid-template-columns: 118px 1fr 40px;
  align-items: center;
  gap: var(--space-3);
  font-size: 11.5px;
}

.gate-metric-name {
  font-size: 10.5px;
  font-weight: 600;
  letter-spacing: 0.04em;
  text-transform: uppercase;
}

.gate-metric-bar {
  position: relative;
  height: 4px;
  background: var(--color-border);
  border-radius: var(--radius-sm);
  overflow: visible;
}

.gate-metric-fill {
  height: 100%;
  border-radius: var(--radius-sm);
  transition: width var(--transition-slow);
}

.fill-pass {
  background: var(--color-allow);
}

.fill-fail {
  background: var(--color-block);
}

/* Threshold tick — the accent hue, so it reads as a reference mark rather
   than a live pass/fail value on the bar it annotates. */
.gate-metric-threshold {
  position: absolute;
  top: -4px;
  width: 2px;
  height: 12px;
  background: var(--color-accent);
  transform: translateX(-50%);
}

.gate-metric-value {
  text-align: right;
  font-size: 12px;
  font-weight: 700;
  color: var(--color-data);
  font-feature-settings: 'tnum' 1;
}

.gate-reason {
  font-size: 11px;
  line-height: 1.5;
  color: var(--color-text-muted);
  border-top: 1px solid var(--color-border-subtle);
  padding-top: var(--space-3);
}

.gate-reason-key {
  font-size: 9.5px;
  font-weight: 700;
  letter-spacing: 0.1em;
  color: var(--color-text-faint);
  margin-right: 6px;
}
</style>
