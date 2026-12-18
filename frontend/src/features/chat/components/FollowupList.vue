<template>
  <div class="followups">
    <SectionLabel>Suggested follow-ups</SectionLabel>
    <div class="followup-list">
      <button
        v-for="(f, fi) in followups" :key="fi"
        class="followup-chip" :disabled="loading"
        @click="emit('pick', f)"
      >{{ f }}</button>
    </div>
  </div>
</template>

<script setup>
import SectionLabel from './SectionLabel.vue'

defineProps({
  followups: { type: Array, required: true },
  loading: { type: Boolean, default: false },
})
const emit = defineEmits(['pick'])
</script>

<style scoped>
.followups { margin-top: var(--space-4); }
.followup-list { display: flex; flex-wrap: wrap; gap: var(--space-2); }
.followup-chip {
  font: inherit; font-size: 12px; text-align: left; cursor: pointer;
  padding: 6px 12px; border-radius: 999px;
  background: var(--color-surface-sunken); color: var(--color-text);
  border: 1px solid var(--color-border);
}
.followup-chip:hover:not(:disabled) { border-color: var(--color-text-muted); }
.followup-chip:disabled { opacity: 0.5; cursor: not-allowed; }
</style>
