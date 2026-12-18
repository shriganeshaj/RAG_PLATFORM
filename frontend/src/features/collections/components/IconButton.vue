<template>
  <button class="icon-btn"><slot /></button>
</template>

<style scoped>
/* ── Icon / trash button ─────────────────────────────────────────────────── */
/* Hidden until the surrounding card or table row is hovered (the parent
   reveals it); `danger` is passed by the caller. */
.icon-btn {
  display: grid;
  place-items: center;
  background: none;
  border: none;
  padding: 4px;
  border-radius: var(--radius-sm);
  color: var(--color-text-faint);
  cursor: pointer;
  opacity: 0;
  transition: opacity 0.15s, background 0.15s, color 0.15s;
  line-height: 0;
}
.icon-btn.danger:hover {
  background: var(--color-block-dim);
  color: var(--color-block);
}
.icon-btn:disabled {
  opacity: 0.3;
  cursor: not-allowed;
}
</style>
