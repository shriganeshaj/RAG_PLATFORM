<template>
  <transition name="drawer">
    <aside v-if="source" class="source-drawer" role="dialog" aria-label="Source viewer">
      <div class="source-drawer-head">
        <span class="source-drawer-title">{{ sourceDocName(source, documents) }}</span>
        <button class="evidence-panel-close" @click="emit('close')" aria-label="Close source viewer">
          <Icon name="close" :size="14" />
        </button>
      </div>
      <div class="source-drawer-meta mono">
        {{ pageLabel(source) }}
        <span v-if="source.parva"> · {{ source.parva }}</span>
        <span v-if="source.section_no"> · Section {{ source.section_no }}</span>
        <span v-if="source.evidence_id"> · {{ source.evidence_id }}</span>
        <span v-if="source.node_type && source.node_type !== 'text'"> · {{ source.node_type }}</span>
        <span v-if="source.section_path"> · {{ source.section_path }}</span>
      </div>
      <img
        v-if="source.node_type === 'image' && source.asset_url"
        :src="source.asset_url" :alt="source.caption || 'Figure'" class="evidence-panel-image"
      />
      <MarkdownHtml
        v-else-if="source.node_type === 'table' && source.table_markdown"
        :html="renderMarkdown(source.table_markdown)"
      />
      <p v-else class="source-drawer-text">{{ source.snippet }}</p>
      <div v-if="source.entities?.length" class="source-enrich">
        <span v-for="ent in source.entities" :key="ent.entity_id" class="enrich-entity">{{ ent.name }}</span>
      </div>
    </aside>
  </transition>
</template>

<script setup>
import Icon from '@/components/Icon.vue'
import { renderMarkdown } from '@/features/chat/markdown'
import { pageLabel, sourceDocName } from '@/features/chat/sources'
import MarkdownHtml from './MarkdownHtml.vue'

// Source viewer drawer: full snippet + provenance for one source card.
defineProps({
  source: { type: Object, default: null },
  documents: { type: Array, default: () => [] },
})
const emit = defineEmits(['close'])
</script>

<style scoped>
.source-drawer {
  position: fixed; top: 0; right: 0; bottom: 0; width: min(420px, 100vw); z-index: 50;
  overflow-y: auto; padding: var(--space-5);
  background: var(--color-surface); border-left: 1px solid var(--color-border);
  box-shadow: -8px 0 24px rgba(0, 0, 0, 0.12);
}
.source-drawer-head { display: flex; align-items: center; justify-content: space-between; gap: var(--space-3); }
.source-drawer-title { font-weight: 600; font-size: 14px; word-break: break-word; }
.source-drawer-meta { font-size: 11px; color: var(--color-text-muted); margin: var(--space-2) 0 var(--space-4); }
.source-drawer-text { font-size: 13px; line-height: 1.6; white-space: pre-wrap; }
.drawer-enter-active, .drawer-leave-active { transition: transform 0.18s ease; }
.drawer-enter-from, .drawer-leave-to { transform: translateX(100%); }

/* Close button, figure and entity tags — the same look as in the evidence
   panel and source list. */
.evidence-panel-close {
  display: grid; place-items: center;
  background: none; border: none; cursor: pointer;
  color: var(--color-text-faint); padding: 2px; border-radius: var(--radius-sm);
}
.evidence-panel-close:hover { color: var(--color-text); background: var(--color-accent-weak); }
.evidence-panel-image { max-width: 100%; max-height: 240px; border-radius: var(--radius-sm); display: block; }
.source-enrich { display: flex; flex-wrap: wrap; align-items: center; gap: 5px; margin: 3px 0 0 25px; }
.enrich-entity {
  font-size: 9.5px; font-weight: 600;
  padding: 1px 6px; border-radius: var(--radius-full);
  background: var(--color-surface-sunken);
  border: 1px solid var(--color-border-subtle);
  color: var(--color-text-muted);
}
</style>
