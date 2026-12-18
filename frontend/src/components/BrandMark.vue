<!--
  The product mark: three stacked retrieval layers, the top one lit like a
  found passage — a reading of what the platform does (documents -> index ->
  grounded answer). A soft accent tile with the glyph in the accent colour, so
  it follows the accent picker and sits quietly on white.
-->
<template>
  <span class="brand-mark" :style="{ width: `${size}px`, height: `${size}px` }" aria-hidden="true">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" stroke-linecap="round">
      <path d="M12 3.2 20.4 7.6 12 12 3.6 7.6 12 3.2Z" fill="currentColor" fill-opacity="0.22" />
      <path d="M3.6 11.2 12 15.6l8.4-4.4" />
      <path d="M3.6 15.6 12 20l8.4-4.4" />
      <circle cx="12" cy="7.6" r="1.4" fill="currentColor" stroke="none" />
    </svg>
  </span>
</template>

<script setup>
defineProps({
  size: { type: Number, default: 36 },
})
</script>

<style scoped>
.brand-mark {
  display: grid;
  place-items: center;
  flex-shrink: 0;
  border-radius: var(--radius-md);
  background: var(--color-accent-soft);
  color: var(--color-accent);
}
.brand-mark svg {
  width: 58%;
  height: 58%;
}
</style>
