<template>
  <div class="sources-wrap">
    <!-- Sources — rendered per modality, so a figure shows the actual image and
         a table shows the actual table. -->
    <SectionLabel>Sources</SectionLabel>
    <div class="sources-list">
      <div
        class="source-item"
        :class="['source-' + (s.node_type || 'text'), { 'source-graph': s.from_graph }]"
        v-for="(s, i) in sources"
        :key="s.chunk_id"
      >
        <div class="source-chip source-chip-btn" :title="s.snippet" role="button" tabindex="0"
             @click="emit('open', s)" @keydown.enter="emit('open', s)">
          <!-- Evidence id (E1, E2, ...) when claim verification assigned one —
               the same id claims/citations refer to; falls back to a plain
               position number. -->
          <span class="chip-num">{{ s.evidence_id || (i + 1) }}</span>
          <Icon :name="modalityIcon(s.node_type)" :size="13" class="chip-icon" />
          <span class="chip-doc mono">doc·{{ s.document_id.slice(-6) }}</span>
          <span class="chip-page mono">{{ pageLabel(s) }}</span>
          <span class="chip-snippet">{{ sourceLabel(s) }}</span>
          <span v-if="s.node_type && s.node_type !== 'text'" class="chip-kind">
            {{ s.node_type }}
          </span>
          <!-- A node the graph attached is not a search hit; say so rather than
               letting it read as independent evidence. -->
          <span v-if="s.from_graph" class="chip-kind chip-context" title="Added by relationship expansion — this node is structurally attached to a retrieved one, it did not match the query itself">
            context
          </span>
        </div>

        <!-- Section path + entity mentions — enrichment fields the backend has
             long sent but nothing rendered. -->
        <div v-if="s.section_path || s.entities?.length" class="source-enrich">
          <span v-if="s.section_path" class="enrich-section">{{ s.section_path }}</span>
          <span v-for="ent in s.entities" :key="ent.entity_id" class="enrich-entity" :title="ent.entity_type">
            {{ ent.name }}
          </span>
        </div>

        <!-- Figure -->
        <a
          v-if="s.node_type === 'image' && s.asset_url"
          class="source-figure"
          :href="s.asset_url"
          target="_blank"
          rel="noopener"
        >
          <img :src="s.asset_url" :alt="s.caption || 'Figure from source document'" loading="lazy" />
        </a>

        <!-- Table -->
        <MarkdownHtml
          v-else-if="s.node_type === 'table' && s.table_markdown"
          class="source-table"
          :html="renderMarkdown(s.table_markdown)"
        />
      </div>
    </div>
  </div>
</template>

<script setup>
import Icon from '@/components/Icon.vue'
import { renderMarkdown } from '@/features/chat/markdown'
import { modalityIcon, pageLabel, sourceLabel } from '@/features/chat/sources'
import MarkdownHtml from './MarkdownHtml.vue'
import SectionLabel from './SectionLabel.vue'

defineProps({
  sources: { type: Array, required: true },
})
const emit = defineEmits(['open'])
</script>

<style scoped>
.sources-wrap { margin-bottom: var(--space-4); }
.sources-list { display: flex; flex-direction: column; gap: 3px; }
.source-item { display: flex; flex-direction: column; }
.source-chip {
  display: grid;
  grid-template-columns: auto auto auto auto 1fr auto auto;
  align-items: center;
  gap: 8px;
  background: var(--color-surface-sunken);
  border: 1px solid var(--color-border-subtle);
  border-radius: var(--radius-sm);
  padding: 5px 9px;
  font-size: 11.5px;
}
.source-chip-btn { cursor: pointer; }
.chip-num  { display: grid; place-items: center; width: 17px; height: 17px; border-radius: var(--radius-sm); background: var(--color-accent-weak); color: var(--color-accent); font-weight: 700; font-size: 10px; font-family: var(--font-mono); }
.chip-icon { color: var(--color-text-faint); }
.chip-doc  { color: var(--color-text-muted); }
.chip-page { color: var(--color-data); font-weight: 600; }
.chip-snippet { font-size: 11px; color: var(--color-text-faint); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }

/* Modality tag — makes it obvious at a glance that an answer stood on a table
   or a figure rather than on prose. */
.chip-kind {
  font-size: 9px;
  font-weight: 700;
  letter-spacing: 0.08em;
  text-transform: uppercase;
  padding: 2px 6px;
  border-radius: var(--radius-sm);
  background: var(--color-accent-weak);
  color: var(--color-accent);
  white-space: nowrap;
}
.chip-context { background: var(--color-border); color: var(--color-text-muted); }
.source-graph .source-chip { border-style: dashed; }

/* Section path + entity mentions, shown under the chip. */
.source-enrich { display: flex; flex-wrap: wrap; align-items: center; gap: 5px; margin: 3px 0 0 25px; }
.enrich-section { font-size: 10px; color: var(--color-text-faint); font-style: italic; }
.enrich-entity {
  font-size: 9.5px; font-weight: 600;
  padding: 1px 6px; border-radius: var(--radius-full);
  background: var(--color-surface-sunken);
  border: 1px solid var(--color-border-subtle);
  color: var(--color-text-muted);
}

/* Figure preview — the actual image the citation points at. Capped so a tall
   figure can't push the answer off screen; click opens it full size. */
.source-figure {
  display: block;
  margin: 4px 0 2px 25px;
  border: 1px solid var(--color-border-subtle);
  border-radius: var(--radius-sm);
  overflow: hidden;
  background: #fff;
  max-width: 340px;
  transition: border-color var(--transition-base);
}
.source-figure:hover { border-color: var(--color-accent); }
.source-figure img { display: block; width: 100%; max-height: 220px; object-fit: contain; }

/* Table preview — rendered as a real table, scrollable when wide. */
.source-table {
  margin: 4px 0 2px 25px;
  max-width: 100%;
  overflow-x: auto;
  border: 1px solid var(--color-border-subtle);
  border-radius: var(--radius-sm);
  background: var(--color-surface-sunken);
  padding: var(--space-2);
}
.source-table :deep(table) { border-collapse: collapse; font-size: 11px; width: max-content; min-width: 100%; }
.source-table :deep(th), .source-table :deep(td) {
  border: 1px solid var(--color-border-subtle);
  padding: 3px 7px;
  text-align: left;
  white-space: nowrap;
}
.source-table :deep(th) { background: var(--color-accent-weak); color: var(--color-text); font-weight: 600; }
.source-table :deep(td) { color: var(--color-text-muted); font-family: var(--font-mono); font-feature-settings: 'tnum' 1; }
.source-table :deep(em) { color: var(--color-text-faint); font-size: 10px; }
</style>
