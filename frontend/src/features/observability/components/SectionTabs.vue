<template>
  <nav class="tabs">
    <button
      v-for="s in sections" :key="s.key"
      class="tab" :class="{ 'tab-active': active === s.key }"
      @click="emit('select', s.key)"
    ><Icon :name="s.icon" :size="14" /> {{ s.label }}</button>
  </nav>
</template>

<script setup>
import Icon from '@/components/Icon.vue'

defineProps({
  sections: { type: Array, required: true },
  active: { type: String, required: true },
})
const emit = defineEmits(['select'])
</script>

<style scoped>
.tabs { display: flex; flex-wrap: wrap; gap: 2px; border-bottom: 1px solid var(--color-border); margin-bottom: var(--space-4); }
.tab {
  display: inline-flex; align-items: center; gap: 6px;
  border: none; background: transparent; cursor: pointer;
  padding: 8px 13px; font-size: 12.5px; font-weight: 600; color: var(--color-text-muted);
  border-bottom: 2px solid transparent; margin-bottom: -1px;
}
.tab:hover { color: var(--color-text); }
.tab-active { color: var(--color-accent); border-bottom-color: var(--color-accent); }
</style>
