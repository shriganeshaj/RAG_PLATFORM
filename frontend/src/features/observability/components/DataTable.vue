<template>
  <div class="table-wrap">
    <table class="data-table"><slot /></table>
  </div>
</template>

<style scoped>
.table-wrap { overflow-x: auto; border: 1px solid var(--color-border); border-radius: var(--radius-md); background: var(--color-surface); margin-bottom: var(--space-4); }
.data-table { width: 100%; border-collapse: collapse; font-size: 12px; }
.data-table :deep(th) {
  text-align: left; padding: 8px 10px; font-size: 10px; font-weight: 700;
  letter-spacing: 0.06em; text-transform: uppercase; color: var(--color-text-muted);
  border-bottom: 1px solid var(--color-border); white-space: nowrap;
}
.data-table :deep(td) { padding: 7px 10px; border-bottom: 1px solid var(--color-border-subtle); vertical-align: middle; }
.data-table :deep(tr:last-child td) { border-bottom: none; }
.data-table :deep(tr:hover td) { background: var(--color-surface-sunken); }
.data-table :deep(.num) { font-family: var(--font-mono); font-weight: 600; color: var(--color-data); text-align: right; font-feature-settings: 'tnum' 1; white-space: nowrap; }
.data-table :deep(.num.bad), .data-table :deep(.bad) { color: var(--color-block); }
.data-table :deep(.ts) { font-size: 11px; color: var(--color-text-muted); white-space: nowrap; }
.data-table :deep(.small) { font-size: 11px; }
.data-table :deep(.msg) { max-width: 340px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--color-text-muted); }
.data-table :deep(.empty) { text-align: center; color: var(--color-text-faint); padding: var(--space-4); font-style: italic; }

.data-table :deep(.tag) {
  display: inline-block; font-size: 9.5px; font-weight: 700; letter-spacing: 0.06em;
  text-transform: uppercase; padding: 2px 6px; border-radius: var(--radius-sm);
  background: var(--color-border); color: var(--color-text-muted); white-space: nowrap;
}
.data-table :deep(.tag-admin) { background: var(--color-accent-weak); color: var(--color-accent); margin-left: 6px; }
.data-table :deep(.tag-good) { background: var(--color-allow-dim); color: var(--color-allow); }
.data-table :deep(.tag-bad) { background: var(--color-block-dim); color: var(--color-block); }
.data-table :deep(.sev-critical) { background: var(--color-block-dim); color: var(--color-block); }

.data-table :deep(.btn-link) { background: none; border: none; padding: 0; color: var(--color-accent); cursor: pointer; font-size: 12px; font-family: inherit; }
.data-table :deep(.btn-link:hover) { text-decoration: underline; }
</style>
