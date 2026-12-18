<template>
  <svg
    v-if="path" class="adm-spark" :class="`adm-spark-${tone}`" viewBox="0 0 100 32" preserveAspectRatio="none"
    role="img" :aria-label="label" data-test="sparkline"
  >
    <defs>
      <linearGradient :id="gid" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="currentColor" stop-opacity="0.35" />
        <stop offset="100%" stop-color="currentColor" stop-opacity="0" />
      </linearGradient>
    </defs>
    <path :d="area" :fill="`url(#${gid})`" stroke="none" />
    <path :d="path" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke" />
  </svg>
</template>

<script setup>
import { computed } from 'vue'

let seq = 0

// `values` are measurements in time order; null means "not measured that day" and
// leaves a gap rather than being drawn as zero. Fewer than two measured points
// draw nothing at all: a single point is not a trend.
const props = defineProps({
  values: { type: Array, default: () => [] },
  tone: { type: String, default: 'accent' }, // accent | good | warn | bad
  label: { type: String, default: 'Trend' },
})

const gid = `adm-spark-${++seq}`

const points = computed(() => {
  const vals = props.values.map((v) => (typeof v === 'number' && Number.isFinite(v) ? v : null))
  const measured = vals.filter((v) => v !== null)
  if (measured.length < 2) return []
  const lo = Math.min(...measured)
  const hi = Math.max(...measured)
  const span = hi - lo || 1
  const step = vals.length > 1 ? 100 / (vals.length - 1) : 0
  return vals.map((v, i) => (v === null ? null : [i * step, 28 - ((v - lo) / span) * 24]))
})

const path = computed(() => {
  let d = ''
  let pen = false
  for (const p of points.value) {
    if (!p) { pen = false; continue }
    d += `${pen ? 'L' : 'M'}${p[0].toFixed(2)} ${p[1].toFixed(2)} `
    pen = true
  }
  return d.trim()
})

// The filled area under the line, closed down to the baseline, per unbroken run.
const area = computed(() => {
  const runs = []
  let run = []
  for (const p of points.value) {
    if (p) run.push(p)
    else if (run.length) { runs.push(run); run = [] }
  }
  if (run.length) runs.push(run)
  return runs
    .filter((r) => r.length > 1)
    .map((r) => `M${r[0][0].toFixed(2)} 32 ${r.map((p) => `L${p[0].toFixed(2)} ${p[1].toFixed(2)}`).join(' ')} L${r[r.length - 1][0].toFixed(2)} 32 Z`)
    .join(' ')
})
</script>
