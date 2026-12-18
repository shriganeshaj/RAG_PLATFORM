<template>
  <div class="bot-awaiting">
    <div class="awaiting-head">
      <Icon name="sparkle" :size="15" class="awaiting-icon" />
      <span class="awaiting-title">How should I answer this?</span>
    </div>
    <div class="awaiting-choices">
      <button
        v-for="opt in ANSWER_STYLES" :key="opt.key"
        class="choice-btn" :class="{ 'choice-suggested': opt.key === lastUsedStyle }"
        :disabled="loading"
        @click="emit('choose', opt.key)"
      >
        <span class="choice-label">{{ opt.label }}</span>
        <span class="choice-hint">{{ opt.hint }}</span>
      </button>
    </div>
    <label class="awaiting-remember">
      <input type="checkbox" v-model="rememberStyle" />
      <span>Remember my choice and stop asking</span>
    </label>
  </div>
</template>

<script setup>
import Icon from '@/components/Icon.vue'
import { ANSWER_STYLES } from '@/features/chat/answerStyles'

// Awaiting a length — nothing has been generated yet. The reader picks how the
// answer should come back, and that click is what starts generation.
defineProps({
  lastUsedStyle: { type: String, default: '' },
  loading: { type: Boolean, default: false },
})
const emit = defineEmits(['choose'])
const rememberStyle = defineModel('rememberStyle', { type: Boolean, default: false })
</script>

<style scoped>
.bot-awaiting { padding: var(--space-4); }
.awaiting-head { display: flex; align-items: center; gap: var(--space-2); margin-bottom: var(--space-3); }
.awaiting-icon { color: var(--color-accent); }
.awaiting-title { font-size: 13px; font-weight: 600; color: var(--color-text); }

.awaiting-choices {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  gap: var(--space-2);
}
.choice-btn {
  display: flex; flex-direction: column; gap: 2px; text-align: left;
  padding: 10px 12px; cursor: pointer; font-family: inherit;
  background: var(--color-surface-sunken);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  transition: all var(--transition-fast);
}
.choice-btn:hover:not(:disabled) { border-color: var(--color-accent); background: var(--color-accent-weak); }
.choice-btn:disabled { opacity: 0.45; cursor: not-allowed; }
/* The previous pick is highlighted so the common case is one click on the
   button already under the cursor. */
.choice-suggested { border-color: var(--color-accent-border); background: var(--color-accent-weak); }
.choice-label { font-size: 12.5px; font-weight: 600; color: var(--color-text); }
.choice-hint { font-size: 10.5px; color: var(--color-text-faint); }

.awaiting-remember {
  display: flex; align-items: center; gap: 6px; cursor: pointer;
  margin-top: var(--space-3); font-size: 11px; color: var(--color-text-muted);
}
.awaiting-remember input { accent-color: var(--color-accent); cursor: pointer; }
</style>
