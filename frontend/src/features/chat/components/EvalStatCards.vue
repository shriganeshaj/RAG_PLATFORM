<template>
  <div class="esc" role="group" aria-label="Evaluation latency">
    <article v-for="c in cards" :key="c.key" class="esc-card" :data-test="`stat-${c.key}`">
      <div class="esc-top">
        <span class="esc-icon" aria-hidden="true"><Icon name="clock" :size="20" :stroke-width="1.6" /></span>
        <span class="esc-label">{{ c.label }}</span>
      </div>
      <div class="esc-body">
        <span class="esc-value">{{ c.value }}</span>
        <span v-if="c.delta" class="esc-delta" :class="c.delta.better ? 'is-better' : 'is-worse'" :title="c.delta.title">
          <Icon :name="c.delta.down ? 'arrowDown' : 'arrowUp'" :size="13" :stroke-width="2.2" />{{ c.delta.pct }}%
        </span>
        <span class="esc-vs">{{ c.vs }}</span>
      </div>
    </article>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import Icon from '@/components/Icon.vue'
import { formatDuration, latencyDelta } from '@/features/chat/metrics'

// P90 / P95 evaluation latency. The value is the last `trend_window_days` days when there
// were evaluated answers in them (else the most recent traces overall), and the arrow
// compares it with the window before: lower is better, so a drop is green.
const props = defineProps({
  summary: { type: Object, required: true },
})

const days = computed(() => props.summary.trend_window_days || 7)

function build(key, label, overall, recent, previous) {
  const value = recent ?? overall
  const delta = recent != null ? latencyDelta(recent, previous) : null
  const vs = delta ? `vs prior ${days.value}d` : (recent != null ? `last ${days.value}d` : 'recent traces')
  return {
    key, label, value: formatDuration(value), vs,
    delta: delta && {
      ...delta,
      title: `${formatDuration(recent)} now vs ${formatDuration(previous)} in the ${days.value} days before`,
    },
  }
}

const cards = computed(() => {
  const s = props.summary
  return [
    build('p90', 'P90 EVAL', s.p90_evaluation_ms, s.p90_evaluation_ms_recent, s.p90_evaluation_ms_previous),
    build('p95', 'P95 EVAL', s.p95_evaluation_ms, s.p95_evaluation_ms_recent, s.p95_evaluation_ms_previous),
  ]
})
</script>

<style scoped>
.esc { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: var(--space-3); max-width: 500px; }
.esc-card {
  display: flex; flex-direction: column; gap: 6px; padding: 12px 14px; background: var(--color-surface);
  border: 1px solid var(--color-border); border-radius: var(--radius-md); box-shadow: var(--shadow-xs);
}
.esc-top { display: flex; align-items: center; gap: 10px; }
.esc-icon { display: grid; place-items: center; width: 24px; height: 24px; color: var(--color-accent); }
.esc-label { font-size: 12px; font-weight: 700; letter-spacing: 0.1em; color: var(--color-text-muted); }
.esc-body { display: flex; align-items: baseline; gap: 8px; padding-left: 34px; flex-wrap: nowrap; white-space: nowrap; }
.esc-value { font-size: 22px; font-weight: 700; letter-spacing: -0.02em; font-feature-settings: 'tnum' 1; line-height: 1.1; }
.esc-delta { display: inline-flex; align-items: center; gap: 2px; font-size: 13px; font-weight: 700; }
.esc-delta.is-better { color: var(--color-allow); }
.esc-delta.is-worse { color: var(--color-block); }
.esc-vs { font-size: 12px; color: var(--color-text-faint); }
</style>
