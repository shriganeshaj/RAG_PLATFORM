<template>
  <section><slot /></section>
</template>

<style scoped>
section :deep(.section-title) {
  font-size: 11px; font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase;
  color: var(--color-text-muted); margin: var(--space-5) 0 var(--space-3);
}
section > :deep(.section-title:first-child) { margin-top: 0; }
section :deep(.stat-grid) { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: var(--space-2); margin-bottom: var(--space-4); }
section :deep(.chart-grid) { display: grid; grid-template-columns: repeat(auto-fit, minmax(340px, 1fr)); gap: var(--space-3); margin-bottom: var(--space-4); }
section :deep(.two-col) { display: grid; grid-template-columns: repeat(auto-fit, minmax(380px, 1fr)); gap: var(--space-4); }
</style>
