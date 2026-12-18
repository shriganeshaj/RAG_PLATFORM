<!--
  The empty-state illustration: a document card carrying a shield, and a smaller card
  with a spark, over a faint dotted field. Pure SVG in theme colours, so it follows the
  accent and the light/dark theme.
-->
<template>
  <svg class="wa" viewBox="0 0 220 130" fill="none" aria-hidden="true" focusable="false">
    <defs>
      <pattern id="wa-dots" width="9" height="9" patternUnits="userSpaceOnUse">
        <circle cx="1.5" cy="1.5" r="1" fill="var(--color-accent)" opacity="0.25" />
      </pattern>
    </defs>
    <rect x="2" y="6" width="150" height="104" rx="10" fill="url(#wa-dots)" />

    <!-- main card -->
    <rect x="34" y="26" width="112" height="82" rx="11" fill="var(--color-surface)" stroke="var(--color-border)" stroke-width="1.5" />
    <rect x="34" y="26" width="112" height="82" rx="11" fill="var(--color-accent-weak)" />
    <path d="M62 52a2 2 0 0 1 2-2h22a2 2 0 0 1 2 2v13c0 9-7.5 14-13 16-5.5-2-13-7-13-16V52Z" fill="var(--color-accent-soft)" stroke="var(--color-accent)" stroke-width="2" stroke-linejoin="round" />
    <path d="m69 63 4 4 7-8" stroke="var(--color-accent)" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" />
    <rect x="98" y="52" width="36" height="5" rx="2.5" fill="var(--color-border-strong)" />
    <rect x="98" y="64" width="30" height="5" rx="2.5" fill="var(--color-border)" />
    <rect x="98" y="76" width="22" height="5" rx="2.5" fill="var(--color-border)" />
    <rect x="52" y="92" width="76" height="5" rx="2.5" fill="var(--color-border)" />

    <!-- spark card -->
    <rect x="124" y="8" width="62" height="46" rx="10" fill="var(--color-surface)" stroke="var(--color-border)" stroke-width="1.5" />
    <rect x="124" y="8" width="62" height="46" rx="10" fill="var(--color-accent-soft)" />
    <path d="m155 18 3.4 8.6 8.6 3.4-8.6 3.4-3.4 8.6-3.4-8.6-8.6-3.4 8.6-3.4L155 18Z" fill="var(--color-accent)" />

    <!-- plus marks -->
    <path d="M178 80v8M174 84h8" stroke="var(--color-accent)" stroke-width="1.8" stroke-linecap="round" opacity="0.5" />
    <path d="M22 18v6M19 21h6" stroke="var(--color-accent)" stroke-width="1.6" stroke-linecap="round" opacity="0.45" />
  </svg>
</template>

<style scoped>
.wa { width: 220px; height: 130px; display: block; }
</style>
