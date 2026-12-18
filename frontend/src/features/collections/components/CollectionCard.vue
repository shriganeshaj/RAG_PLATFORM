<template>
  <div
    class="coll-card"
    :class="{ selected }"
    @click="emit('select')"
  >
    <div class="coll-card-top">
      <div class="coll-name">{{ collection.name }}</div>
      <IconButton
        class="danger"
        title="Delete collection"
        @click.stop="emit('delete')"
      ><Icon name="trash" :size="15" /></IconButton>
    </div>
    <div class="coll-desc text-muted">{{ collection.description || 'No description' }}</div>
    <div class="coll-meta">
      <Icon name="fileText" :size="13" class="coll-meta-icon" />
      <span class="doc-count">{{ collection.document_count }} doc{{ collection.document_count === 1 ? '' : 's' }}</span>
      <span class="vis-badge" :class="`vis-${collection.visibility}`" :title="visibilityHelp(collection)">{{ visibilityLabel(collection) }}</span>
      <button
        v-if="canShare(collection)" class="vis-toggle" type="button"
        :title="collection.visibility === 'private' ? 'Let everyone in your workspace see it' : 'Make it visible to only you again'"
        @click.stop="emit('toggle-visibility')"
      >{{ collection.visibility === 'private' ? 'Share' : 'Make private' }}</button>
    </div>
  </div>
</template>

<script setup>
import Icon from '@/components/Icon.vue'
import IconButton from '@/features/collections/components/IconButton.vue'
import { useCollectionVisibility } from '@/features/collections/composables/useCollectionVisibility'

defineProps({
  collection: { type: Object, required: true },
  selected: { type: Boolean, default: false },
})
const emit = defineEmits(['select', 'delete', 'toggle-visibility'])

const { canShare, visibilityLabel, visibilityHelp } = useCollectionVisibility()
</script>

<style scoped>
.coll-card {
  padding: var(--space-3);
  border: 1px solid var(--color-border);
  border-left: 2px solid transparent;
  border-radius: var(--radius-md);
  background: var(--color-surface);
  cursor: pointer;
  transition: border-color var(--transition-fast), background var(--transition-fast);
}
.coll-card:hover { border-color: var(--color-border-strong); background: var(--color-surface-raised); }
/* Selected reads as the armed channel — same accent gradient wash as the nav rail. */
.coll-card.selected {
  border-color: var(--color-accent-border);
  border-left-color: var(--color-accent);
  background: var(--gradient-accent-soft), var(--color-surface);
}

.coll-card-top {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: var(--space-2);
  margin-bottom: 3px;
}
.coll-name  { font-weight: 600; font-size: 13px; }
.coll-desc  { font-size: 11.5px; margin-bottom: 8px; line-height: 1.4; }
.coll-meta  { display: flex; align-items: center; gap: 5px; color: var(--color-text-faint); }
.coll-meta-icon { color: var(--color-text-faint); }
.doc-count  { font-size: 11px; color: var(--color-data); font-family: var(--font-mono); font-weight: 600; }

.coll-card:hover .icon-btn {
  opacity: 1;
}

.vis-badge {
  margin-left: auto; font-size: 10px; font-weight: 700; letter-spacing: 0.05em; text-transform: uppercase;
  padding: 2px 7px; border-radius: var(--radius-sm); background: var(--color-border); color: var(--color-text-muted);
}
.vis-tenant { background: var(--color-accent-weak); color: var(--color-accent); }
.vis-toggle {
  font: inherit; font-size: 11px; font-weight: 600; padding: 2px 8px; border-radius: var(--radius-sm); cursor: pointer;
  background: none; border: 1px solid var(--color-border); color: var(--color-text-muted);
}
.vis-toggle:hover { border-color: var(--color-accent); color: var(--color-accent); }
</style>
