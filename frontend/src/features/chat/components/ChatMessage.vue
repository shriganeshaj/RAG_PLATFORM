<template>
  <div class="message-row" :class="msg.role">

    <!-- User bubble -->
    <div v-if="msg.role === 'user'" class="bubble user-bubble">{{ msg.text }}</div>

    <!-- Bot card — two-column layout (answer | metrics) -->
    <div v-if="msg.role === 'bot'" class="bot-card" :class="{ blocked: msg.blocked, 'is-loading': msg.loading, 'is-awaiting': msg.awaiting }">

      <!-- Awaiting a length — nothing has been generated yet. -->
      <AnswerStyleChoice
        v-if="msg.awaiting"
        v-model:remember-style="rememberStyle"
        :last-used-style="lastUsedStyle"
        :loading="loading"
        @choose="emit('choose-style', msg.id, $event)"
      />

      <!-- Loading state -->
      <div v-else-if="msg.loading" class="bot-loading">
        <span class="dot"></span><span class="dot"></span><span class="dot"></span>
        <span class="loading-text">
          {{ msg.style && msg.style !== 'auto' ? `Writing a ${styleLabel(msg.style)} answer…` : 'Thinking…' }}
        </span>
      </div>

      <!-- Loaded state — side-by-side -->
      <BotAnswer
        v-else
        :msg="msg"
        :evidence="evidence"
        :loading="loading"
        @choose-style="emit('choose-style', msg.id, $event)"
        @citation-click="emit('citation-click', $event, msg)"
        @close-evidence="emit('close-evidence')"
        @open-source="emit('open-source', $event)"
        @pick-followup="emit('pick-followup', $event)"
      />
    </div><!-- /bot-card -->
  </div>
</template>

<script setup>
import { computed } from 'vue'
import { styleLabel } from '@/features/chat/answerStyles'
import { useChatSessionStore } from '@/stores/chatSession'
import AnswerStyleChoice from './AnswerStyleChoice.vue'
import BotAnswer from './BotAnswer.vue'

// One row of the thread: the reader's question, or the bot's card in whichever
// of its three states it is in (awaiting a length / loading / resolved).
// `evidence` is the open citation panel for THIS message (null when none).
defineProps({
  msg: { type: Object, required: true },
  evidence: { type: Object, default: null },
  lastUsedStyle: { type: String, default: '' },
})
const emit = defineEmits(['choose-style', 'citation-click', 'close-evidence', 'open-source', 'pick-followup'])
const rememberStyle = defineModel('rememberStyle', { type: Boolean, default: false })

const chatSession = useChatSessionStore()
const loading = computed(() => chatSession.liveRun.loading)
</script>

<style scoped>
/* ── Message rows ─────────────────────────────────────────────────────────── */
.message-row { display: flex; }
.message-row.user { justify-content: flex-end; }
.message-row.bot  { justify-content: flex-start; }

/* The reader's question: a solid accent bubble with a small tail. */
.bubble.user-bubble {
  background: var(--color-accent);
  color: var(--color-accent-contrast);
  padding: 12px 16px;
  border-radius: 16px 16px 4px 16px;
  max-width: 70%;
  font-size: 14.5px;
  line-height: 1.55;
  font-weight: 500;
  box-shadow: var(--shadow-accent);
  overflow-wrap: anywhere;
}

/* ── Bot card ─────────────────────────────────────────────────────────────── */
.bot-card {
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-lg);
  padding: var(--space-5);
  width: 100%;
  box-shadow: var(--shadow-xs);
}
/* A gated answer is a fault condition: a red wash fading into the card. */
.bot-card.blocked {
  border-color: var(--color-block-line);
  background: linear-gradient(120deg, var(--color-block-dim), transparent 60%), var(--color-surface);
}
.bot-card.is-awaiting { border-style: dashed; }

/* Loading — soft bouncing dots. */
.bot-loading { display: flex; align-items: center; gap: var(--space-2); padding: 4px 0; }
.loading-text { font-size: 12.5px; color: var(--color-text-faint); margin-left: var(--space-2); }
.dot { width: 7px; height: 7px; border-radius: 50%; background: var(--color-accent); opacity: 0.6; animation: bounce 1.1s infinite ease-in-out; }
.dot:nth-child(2) { animation-delay: 0.15s; }
.dot:nth-child(3) { animation-delay: 0.30s; }
@keyframes bounce { 0%, 80%, 100% { transform: translateY(0); opacity: 0.4; } 40% { transform: translateY(-6px); opacity: 1; } }
</style>
