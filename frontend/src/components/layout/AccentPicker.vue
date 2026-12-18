<template>
  <div class="swatches" role="radiogroup" aria-label="Accent colour">
    <button
      v-for="a in ACCENTS" :key="a.key"
      type="button" class="swatch" role="radio"
      :class="{ 'is-active': accent === a.key }"
      :aria-checked="accent === a.key" :aria-label="a.label" :title="a.label"
      :style="{ '--swatch': a.swatch }"
      @click="$emit('select', a.key)"
    />
  </div>
</template>

<script setup>
import { ACCENTS } from '@/composables/useAccent'

defineProps({
  accent: { type: String, required: true }, // key of the selected accent
})
defineEmits(['select'])
</script>

<style scoped>
/* ── Accent picker ────────────────────────────────────────────────────────── */
.swatches { display: flex; align-items: center; gap: 6px; }
.swatch {
  width: 16px;
  height: 16px;
  padding: 0;
  border-radius: var(--radius-full);
  border: 2px solid var(--color-surface);
  background: var(--swatch);
  box-shadow: 0 0 0 1px var(--color-border-strong);
  cursor: pointer;
  transition: transform 0.2s var(--ease-spring), box-shadow 0.2s;
}
.swatch:hover { transform: scale(1.15); }
.swatch.is-active {
  box-shadow: 0 0 0 2px var(--color-surface), 0 0 0 4px var(--swatch);
  transform: scale(1.05);
}
</style>
