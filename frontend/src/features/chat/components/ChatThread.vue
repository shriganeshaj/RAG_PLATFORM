<template>
  <div class="message-thread">
    <!-- Title, subtitle and latency cards: scroll away with the thread once answers fill it -->
    <slot name="intro" />

    <!-- Empty state: what the platform does to every answer -->
    <ChatWelcome v-if="!store.messages.length" :collection-name="collectionName" />

    <!-- Each message -->
    <ChatMessage
      v-for="msg in store.messages" :key="msg.id"
      v-model:remember-style="rememberStyle"
      :msg="msg"
      :evidence="activeEvidence && activeEvidence.msgId === msg.id ? activeEvidence : null"
      :last-used-style="lastUsedStyle"
      @choose-style="(id, style) => emit('choose-style', id, style)"
      @citation-click="(event, m) => emit('citation-click', event, m)"
      @close-evidence="emit('close-evidence')"
      @open-source="emit('open-source', $event)"
      @pick-followup="emit('pick-followup', $event)"
    />

    <div v-if="stopNotice" class="stop-notice" role="status"><Icon name="close" :size="13" /> {{ stopNotice }}</div>
    <div v-if="error" class="error-banner"><Icon name="ban" :size="15" /> {{ error }}</div>
  </div>
</template>

<script setup>
import Icon from '@/components/Icon.vue'
import { useChatStore } from '@/stores/chat'
import ChatMessage from './ChatMessage.vue'
import ChatWelcome from './ChatWelcome.vue'

// The scrolling conversation: welcome card, every message, then any stop notice
// or error. Its root element is the scroll container (see useThreadScroll).
defineProps({
  activeEvidence: { type: Object, default: null },
  lastUsedStyle: { type: String, default: '' },
  collectionName: { type: String, default: '' },
  stopNotice: { type: String, default: '' },
  error: { type: String, default: '' },
})
const emit = defineEmits(['choose-style', 'citation-click', 'close-evidence', 'open-source', 'pick-followup'])
const rememberStyle = defineModel('rememberStyle', { type: Boolean, default: false })

const store = useChatStore()
</script>

<style scoped>
/* Three fixed regions: each pane scrolls on its own; the page itself never
   scrolls. */
.message-thread {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: var(--space-2) 0 var(--space-5);
  display: flex;
  flex-direction: column;
  gap: var(--space-5);
  scroll-behavior: smooth;
}

/* ── Error ────────────────────────────────────────────────────────────────── */
.error-banner {
  display: flex; align-items: center; gap: var(--space-3);
  padding: var(--space-3) var(--space-4);
  border: 1px solid var(--color-block-line);
  border-left: 4px solid var(--color-block);
  background: var(--color-block-dim);
  border-radius: var(--radius-md);
  color: var(--color-block);
  font-size: 13px;
  font-weight: 500;
}

/* ── Stop notice ──────────────────────────────────────────────────────────── */
.stop-notice {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  align-self: flex-start;
  margin: 0 0 var(--space-3);
  padding: 6px 12px;
  border-radius: var(--radius-full);
  background: var(--color-surface-sunken);
  border: 1px solid var(--color-border);
  color: var(--color-text-muted);
  font-size: 12.5px;
  animation: ui-fade-up 0.3s var(--ease-out) both;
}
</style>
