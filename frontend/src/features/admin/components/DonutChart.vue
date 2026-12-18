<template>
  <div class="adm-donut-wrap">
    <div class="adm-donut" role="img" :aria-label="ariaLabel">
      <svg viewBox="0 0 120 120" class="adm-donut-svg" aria-hidden="true">
        <circle class="adm-donut-track" cx="60" cy="60" :r="R" fill="none" stroke-width="14" />
        <circle
          v-for="seg in arcs" :key="seg.label" class="adm-donut-seg" :class="`adm-tone-${seg.tone}`" cx="60" cy="60" :r="R" fill="none"
          stroke-width="14" stroke="currentColor" :stroke-dasharray="seg.dash" :stroke-dashoffset="seg.offset"
          transform="rotate(-90 60 60)"
        />
      </svg>
      <div class="adm-donut-center">
        <div class="adm-donut-total">{{ total ? total.toLocaleString() : '—' }}</div>
        <div class="adm-donut-caption">{{ caption }}</div>
      </div>
    </div>
    <ul class="adm-legend">
      <li v-for="seg in segments" :key="seg.label">
        <span class="adm-legend-dot" :class="`adm-tone-${seg.tone}`" />
        <span class="adm-legend-label">{{ seg.label }}</span>
        <span class="adm-legend-val">{{ total ? `${((seg.value / total) * 100).toFixed(1)}%` : '—' }}</span>
      </li>
    </ul>
  </div>
</template>

<script setup>
import { computed } from 'vue'

// segments: [{ label, value, tone: 'good' | 'warn' | 'bad' | 'accent' }]. Counts, not
// percentages: the share shown beside each label is computed from them here.
const props = defineProps({
  segments: { type: Array, default: () => [] },
  caption: { type: String, default: '' },
})

const R = 48
const C = 2 * Math.PI * R

const total = computed(() => props.segments.reduce((n, s) => n + (s.value || 0), 0))

const arcs = computed(() => {
  if (!total.value) return []
  let used = 0
  return props.segments
    .filter((s) => s.value > 0)
    .map((s) => {
      const len = (s.value / total.value) * C
      const arc = { label: s.label, tone: s.tone, dash: `${len} ${C - len}`, offset: -used }
      used += len
      return arc
    })
})

const ariaLabel = computed(() =>
  total.value
    ? props.segments.map((s) => `${s.label}: ${s.value}`).join(', ')
    : 'No data')
</script>
