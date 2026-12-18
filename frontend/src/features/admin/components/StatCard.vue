<template>
  <div class="adm-stat" :class="tone ? `adm-stat-${tone}` : ''">
    <div class="adm-stat-label" :title="hint">{{ label }}</div>
    <div class="adm-stat-value" :class="{ 'adm-stat-na': !hasValue }">
      {{ hasValue ? value : '—' }}<span v-if="hasValue && unit" class="adm-stat-unit">{{ unit }}</span>
    </div>
    <div v-if="note" class="adm-stat-note">{{ note }}</div>
    <Sparkline v-if="spark && spark.length" class="adm-stat-spark" :values="spark" :tone="tone || 'accent'" :label="`${label} trend`" />
  </div>
</template>

<script setup>
import { computed } from 'vue'
import Sparkline from '@/features/admin/components/Sparkline.vue'

// `value` arrives already formatted (see utils/adminFormat.js). null/undefined/''
// means "not measured": it renders a dash, never a zero that looks like data.
const props = defineProps({
  label: { type: String, required: true },
  value: { type: [String, Number], default: null },
  unit: { type: String, default: '' },
  note: { type: String, default: '' },
  hint: { type: String, default: '' },
  tone: { type: String, default: '' }, // good | warn | bad
  spark: { type: Array, default: () => [] }, // optional trend, oldest first; null = not measured
})
const hasValue = computed(() => props.value !== null && props.value !== undefined && props.value !== '' && props.value !== '—')
</script>
