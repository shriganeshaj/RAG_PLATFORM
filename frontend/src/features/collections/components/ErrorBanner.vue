<template>
  <div class="error-banner"><Icon name="ban" :size="15" /> {{ message }}</div>
</template>

<script setup>
import Icon from '@/components/Icon.vue'

defineProps({
  message: { type: [String, Object, Array], required: true }, // server detail, verbatim
})
</script>

<style scoped>
.error-banner {
  display: flex;
  align-items: center;
  gap: var(--space-3);
  background: var(--color-block-dim);
  color: var(--color-block);
  border: 1px solid var(--color-block-line);
  border-left: 4px solid var(--color-block);
  border-radius: var(--radius-md);
  padding: var(--space-3) var(--space-4);
  font-size: 12.5px;
  font-weight: 500;
  margin-bottom: var(--space-4);
}
</style>
