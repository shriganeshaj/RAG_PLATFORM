<template>
  <!-- One place for the four non-happy states, so every admin section loads,
       fails, is empty and is unavailable in the same way. Precedence: an error
       beats stale data; "unavailable" is the server saying it cannot measure
       this (not a failure, so no retry). -->
  <div v-if="loading && !hasData" class="adm-state" role="status" aria-live="polite">
    <span class="adm-spinner" aria-hidden="true"></span> {{ loadingText }}
  </div>
  <div v-else-if="error" class="adm-state adm-state-error" role="alert">
    <span>{{ error }}</span>
    <button v-if="retryable" type="button" class="adm-btn adm-btn-sm" @click="$emit('retry')">Retry</button>
  </div>
  <div v-else-if="unavailable" class="adm-state adm-state-muted" data-test="unavailable">
    <span>{{ unavailable }}</span>
  </div>
  <div v-else-if="empty" class="adm-state adm-state-muted" data-test="empty">
    <span>{{ emptyText }}</span>
    <slot name="empty-action" />
  </div>
  <slot v-else />
</template>

<script setup>
defineProps({
  loading: { type: Boolean, default: false },
  error: { type: String, default: '' },
  empty: { type: Boolean, default: false },
  hasData: { type: Boolean, default: false },
  unavailable: { type: String, default: '' },
  loadingText: { type: String, default: 'Loading…' },
  emptyText: { type: String, default: 'Nothing to show yet.' },
  retryable: { type: Boolean, default: true },
})
defineEmits(['retry'])
</script>
