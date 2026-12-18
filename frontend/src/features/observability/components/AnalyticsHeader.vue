<template>
  <div class="page-head">
    <div>
      <h1 class="page-title">Application Analytics</h1>
      <p class="page-sub text-muted">
        Product and operational telemetry.
        <span class="lf-note">Detailed LLM/RAG traces live in Langfuse — drill through from any trace ID.</span>
      </p>
    </div>
    <button class="btn-ghost" :disabled="loading" @click="emit('refresh')">
      <Icon name="refresh" :size="15" :class="{ spinning: loading }" /> Refresh
    </button>
  </div>
</template>

<script setup>
import Icon from '@/components/Icon.vue'

defineProps({
  loading: { type: Boolean, default: false },
})
const emit = defineEmits(['refresh'])
</script>

<style scoped>
.page-head { display: flex; justify-content: space-between; align-items: flex-start; gap: var(--space-4); margin-bottom: var(--space-4); }
.page-title { font-size: 24px; font-weight: 700; margin: 0 0 4px; }
.page-sub { font-size: 13.5px; margin: 0; }
.lf-note { color: var(--color-text-faint); }

.btn-ghost {
  display: inline-flex; align-items: center; gap: 6px; background: var(--color-surface);
  border: 1px solid var(--color-border); border-radius: var(--radius-sm);
  padding: 6px 12px; font-size: 12px; font-weight: 600; color: var(--color-text-muted); cursor: pointer;
}
.btn-ghost:hover:not(:disabled) { color: var(--color-text); border-color: var(--color-accent); }
.spinning { animation: spin 0.9s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
</style>
