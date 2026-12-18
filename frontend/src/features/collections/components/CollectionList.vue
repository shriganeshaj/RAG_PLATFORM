<template>
  <div class="collections-col">
    <div class="col-label">{{ isAdmin ? 'All collections in your workspace' : 'Your collections' }}</div>

    <EmptyHint v-if="!collections.length" style="margin-top:12px;">
      No collections yet. Click <strong>New collection</strong> above.
    </EmptyHint>

    <CollectionCard
      v-for="c in collections"
      :key="c.id"
      :collection="c"
      :selected="c.id === activeId"
      @select="emit('select', c.id)"
      @delete="emit('delete', c)"
      @toggle-visibility="emit('toggle-visibility', c)"
    />
  </div>
</template>

<script setup>
import { storeToRefs } from 'pinia'
import { useAuthStore } from '@/stores/auth'
import CollectionCard from '@/features/collections/components/CollectionCard.vue'
import EmptyHint from '@/features/collections/components/EmptyHint.vue'

defineProps({
  collections: { type: Array, required: true },
  activeId: { type: String, default: '' },
})
const emit = defineEmits(['select', 'delete', 'toggle-visibility'])

const { isAdmin } = storeToRefs(useAuthStore())
</script>

<style scoped>
.collections-col {
  display: flex;
  flex-direction: column;
  gap: var(--space-2);
}

.col-label {
  font-size: 10px;
  letter-spacing: 0.1em;
  text-transform: uppercase;
  color: var(--color-text-faint);
  font-weight: 600;
  padding: 0 4px;
  margin-bottom: var(--space-1);
}
</style>
