<template>
  <div class="data-tile">
    <div class="data-tile-label" :title="hint">{{ label }}</div>
    <div class="data-tile-value" :class="tone ? `tone-${tone}` : ''">{{ display }}<span v-if="unit" class="data-tile-unit">{{ unit }}</span></div>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import { fmtNum } from '@/features/observability/format'

const props = defineProps({
  label: { type: String, required: true },
  value: { type: [String, Number], default: null },
  unit: { type: String, default: '' },
  tone: { type: String, default: '' },
  hint: { type: String, default: '' },
  raw: { type: Boolean, default: false },
})

const display = computed(() => {
  const v = props.value
  if (v === null || v === undefined || v === '') return '—'
  return props.raw ? String(v) : fmtNum(v)
})
</script>

<style scoped>
.data-tile { background: var(--color-surface); border: 1px solid var(--color-border); border-radius: var(--radius-md); padding: var(--space-3); }
.data-tile-label { font-size: 10.5px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.08em; color: var(--color-text-muted); margin-bottom: var(--space-2); }
.data-tile-value { font-family: var(--font-mono); font-size: 28px; font-weight: 700; color: var(--color-data); line-height: 1; font-feature-settings: 'tnum' 1; }
.data-tile-unit { font-family: var(--font-mono); font-size: 11px; font-weight: 400; color: var(--color-text-faint); margin-left: 4px; }
.tone-good { color: var(--color-allow); }
.tone-warn { color: var(--color-warn); }
.tone-bad  { color: var(--color-block); }
</style>
