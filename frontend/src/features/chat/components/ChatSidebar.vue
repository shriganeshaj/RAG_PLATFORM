<template>
  <aside class="cs" aria-label="Chats and sources">
    <ChatHistory class="cs-chats" @switched="emit('switched')" />
    <div class="cs-sources">
      <CollectionPicker :collections="collections" />
      <DocumentPicker :documents="documents" />
    </div>
  </aside>
</template>

<script setup>
import ChatHistory from './ChatHistory.vue'
import CollectionPicker from './CollectionPicker.vue'
import DocumentPicker from './DocumentPicker.vue'

// The left column of the workspace: saved chats, then the collection and documents the
// next question is asked against. The selection itself lives in the chat store.
defineProps({
  collections: { type: Array, default: () => [] },
  documents: { type: Array, default: () => [] },
})
const emit = defineEmits(['switched'])
</script>

<style scoped>
/* Two regions that each scroll on their own, so neither can push the other off the screen: the chat
   list takes at most a third of the column, the knowledge base and its documents take the rest. Only
   on a very short window does the whole column scroll (each region keeps a usable minimum). */
.cs {
  display: flex; flex-direction: column; gap: var(--space-4); min-height: 0; min-width: 0; overflow-x: hidden; overflow-y: auto;
  padding: var(--space-5) var(--space-4) var(--space-4);
  background: var(--color-surface); border-right: 1px solid var(--color-border);
}
.cs-chats { flex: 0 1 34%; min-height: 214px; }
.cs-sources { display: flex; flex-direction: column; gap: var(--space-3); flex: 1 1 0; min-height: 318px; min-width: 0; padding-top: var(--space-4); border-top: 1px solid var(--color-border-subtle); }

@media (max-width: 1100px) {
  .cs { border-right: 0; border-bottom: 1px solid var(--color-border); max-height: 420px; }
}
</style>
