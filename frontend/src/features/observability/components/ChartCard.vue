<template>
  <div class="chart-card" :class="{ 'chart-wide': wide }">
    <div class="chart-title">{{ title }}</div>
    <div class="chart-body"><slot /></div>
  </div>
</template>

<script setup>
defineProps({
  title: { type: String, required: true },
  wide: { type: Boolean, default: false },
})
</script>

<style scoped>
.chart-card { background: var(--color-surface); border: 1px solid var(--color-border); border-radius: var(--radius-md); padding: var(--space-3); }
.chart-wide { margin-bottom: var(--space-4); }
.chart-title { font-size: 11px; font-weight: 600; letter-spacing: 0.06em; text-transform: uppercase; color: var(--color-text-muted); margin-bottom: var(--space-3); }
.chart-body { height: 210px; position: relative; }
</style>
