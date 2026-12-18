<template>
  <div class="page-header">
    <div>
      <div class="page-eyebrow mono">WORKSPACE · INDEX</div>
      <h1 class="page-title">Collections</h1>
      <p class="page-sub text-muted">Organize documents into collections. Queries are scoped to one collection.</p>
    </div>
    <div class="header-actions">
      <!-- Shown while an upload dialog is minimized: the way back to it. -->
      <button v-if="uploadCount && !uploadOpen" type="button" class="upload-pill" data-test="reopen-upload" @click="emit('reopen-upload')">
        <span class="upload-pill-dot" aria-hidden="true"></span>
        Upload progress · {{ uploadCount }} file{{ uploadCount === 1 ? '' : 's' }}
      </button>
      <button class="new-btn" @click="emit('toggle-create')"><Icon name="plus" :size="14" :stroke-width="2" /> New collection</button>
    </div>
  </div>
</template>

<script setup>
import Icon from '@/components/Icon.vue'

defineProps({
  uploadCount: { type: Number, default: 0 },
  uploadOpen: { type: Boolean, default: false },
})
const emit = defineEmits(['reopen-upload', 'toggle-create'])
</script>

<style scoped>
.page-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  margin-bottom: var(--space-6);
}

.page-eyebrow {
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.14em;
  color: var(--color-text-faint);
  margin-bottom: 6px;
}

.page-title {
  font-size: 24px;
  font-weight: 600;
  line-height: 1.2;
  margin: 0 0 var(--space-1) 0;
}

.page-sub { font-size: 13px; margin: 0; }

.new-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  background: var(--gradient-accent);
  box-shadow: var(--shadow-accent);
  color: var(--color-accent-contrast);
  border: none;
  padding: 9px var(--space-4);
  border-radius: var(--radius-md);
  font-weight: 600;
  font-size: 13px;
  cursor: pointer;
  white-space: nowrap;
  transition: opacity var(--transition-fast);
}
.new-btn:hover { opacity: 0.88; }

.header-actions { display: flex; align-items: center; gap: var(--space-3); flex-wrap: wrap; }
.upload-pill {
  display: inline-flex; align-items: center; gap: 8px; font: inherit; font-size: 12.5px; font-weight: 600; cursor: pointer;
  padding: 8px 14px; border-radius: 999px; color: var(--color-accent); background: var(--color-accent-weak);
  border: 1px solid var(--color-accent-border);
}
.upload-pill:hover { background: var(--color-accent-soft); }
.upload-pill-dot { width: 8px; height: 8px; border-radius: 50%; background: var(--color-accent); animation: upload-pulse 1.4s ease-in-out infinite; }
@keyframes upload-pulse { 50% { opacity: 0.35; } }
@media (prefers-reduced-motion: reduce) { .upload-pill-dot { animation: none; } }
</style>
