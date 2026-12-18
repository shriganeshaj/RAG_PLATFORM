<template>
  <div class="empty-hint"><slot /></div>
</template>

<style scoped>
.empty-hint {
  padding: var(--space-4);
  border: 1px dashed var(--color-border-strong);
  border-radius: var(--radius-md);
  font-size: 13px;
  color: var(--color-text-muted);
  text-align: center;
}
</style>
