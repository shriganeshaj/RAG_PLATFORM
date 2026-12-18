<template>
  <div class="restyle-row">
    <span class="restyle-label">Length</span>
    <button
      v-for="opt in ANSWER_STYLES" :key="opt.key"
      class="restyle-btn"
      :class="{ 'restyle-active': activeStyle === opt.key }"
      :disabled="loading"
      :title="opt.hint"
      @click="emit('choose', opt.key)"
    >{{ opt.label }}</button>
  </div>
</template>

<script setup>
import { ANSWER_STYLES } from '@/features/chat/answerStyles'

// Re-answer at a different length. The question is kept on the message, so this
// needs no retyping.
defineProps({
  activeStyle: { type: String, default: 'auto' },
  loading: { type: Boolean, default: false },
})
const emit = defineEmits(['choose'])
</script>

<style scoped>
.restyle-row { display: flex; align-items: center; flex-wrap: wrap; gap: 4px; margin-bottom: var(--space-3); }
.restyle-label {
  font-size: 9.5px; font-weight: 600; letter-spacing: 0.08em; text-transform: uppercase;
  color: var(--color-text-faint); margin-right: var(--space-1);
}
.restyle-btn {
  border: 1px solid var(--color-border-subtle); background: transparent; cursor: pointer;
  padding: 2px 9px; border-radius: var(--radius-full);
  font-family: inherit; font-size: 10.5px; font-weight: 600;
  color: var(--color-text-muted); transition: all var(--transition-fast);
}
.restyle-btn:hover:not(:disabled) { color: var(--color-accent); border-color: var(--color-accent-border); }
.restyle-btn:disabled { opacity: 0.4; cursor: not-allowed; }
.restyle-active { background: var(--color-accent-weak); border-color: var(--color-accent-border); color: var(--color-accent); }
</style>
