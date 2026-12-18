<template>
  <div class="alb" role="group" aria-label="Answer length">
    <!-- "Ask each time" (the default) shows the choice inline with each
         question, before anything is generated. Any other value skips that
         prompt and answers straight away. -->
    <span class="alb-label">Answer length</span>
    <div class="alb-group">
      <button
        type="button" class="alb-pill" :class="{ 'is-active': store.answerStyle === 'ask' }" :aria-pressed="store.answerStyle === 'ask'"
        title="Show the length choice with every question" @click="store.setAnswerStyle('ask')"
      >Ask each time</button>
      <button
        v-for="opt in ANSWER_STYLES" :key="opt.key" type="button" class="alb-pill"
        :class="{ 'is-active': store.answerStyle === opt.key }" :aria-pressed="store.answerStyle === opt.key"
        :title="opt.hint" @click="store.setAnswerStyle(opt.key)"
      >{{ opt.label }}<Icon v-if="opt.key === 'auto'" name="star4" :size="13" :stroke-width="1.8" class="alb-auto" /></button>
    </div>
  </div>
</template>

<script setup>
import Icon from '@/components/Icon.vue'
import { ANSWER_STYLES } from '@/features/chat/answerStyles'
import { useChatStore } from '@/stores/chat'

// Default answer length. Reads and writes the chat store directly.
const store = useChatStore()
</script>

<style scoped>
.alb { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 14px; padding: 0 var(--space-1) var(--space-3); flex-shrink: 0; }
.alb-label { font-size: 13.5px; font-weight: 600; color: var(--color-text); }
@media (max-height: 840px) {
  .alb { padding-bottom: var(--space-2); gap: 4px 10px; }
  .alb-pill { height: 30px; padding: 0 12px; font-size: 13px; }
}
.alb-group { display: flex; flex-wrap: wrap; gap: 6px; }
.alb-pill {
  display: inline-flex; align-items: center; gap: 5px; height: 34px; padding: 0 14px; border-radius: var(--radius-full);
  border: 1px solid transparent; background: transparent; cursor: pointer; font: inherit; font-size: 13.5px; font-weight: 500;
  color: var(--color-text-muted); transition: background var(--transition-fast), color var(--transition-fast), border-color var(--transition-fast);
}
.alb-pill:hover { color: var(--color-text); background: var(--color-surface-sunken); }
.alb-pill.is-active { background: var(--color-accent-weak); border-color: var(--color-accent-border); color: var(--color-accent); font-weight: 600; }
.alb-auto { color: var(--color-accent); }
</style>
