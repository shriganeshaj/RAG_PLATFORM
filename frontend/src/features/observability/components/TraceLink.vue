<template>
  <span v-if="!traceId" class="muted">—</span>
  <a
    v-else-if="url" :href="url" target="_blank" rel="noopener" class="trace-link mono"
    title="Open the detailed LLM/RAG trace in Langfuse"
  >{{ label }}<span class="ext">↗</span></a>
  <span v-else class="mono small" :title="traceId">{{ label }}</span>
</template>

<script setup>
import { computed } from 'vue'

// A trace id is only clickable when Langfuse is configured with a project id;
// otherwise it is shown as plain text rather than a link that 404s.
const props = defineProps({
  traceId: { type: String, default: '' },
  url: { type: String, default: '' },
})

const label = computed(() => (props.traceId || '').slice(-10))
</script>

<style scoped>
.muted { color: var(--color-text-faint); }
.small { font-size: 11px; }
.trace-link { color: var(--color-accent); text-decoration: none; font-size: 11px; }
.trace-link:hover { text-decoration: underline; }
.ext { margin-left: 3px; font-size: 10px; }
</style>
