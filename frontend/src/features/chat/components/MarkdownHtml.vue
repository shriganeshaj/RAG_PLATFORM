<template>
  <div class="markdown" v-html="html"></div>
</template>

<script setup>
// `html` must already be sanitized (see renderMarkdown / renderAnswerHtml in
// @/features/chat/markdown).
defineProps({
  html: { type: String, default: '' },
})
</script>

<style scoped>
/* Rendered Markdown — styled via theme tokens so it reads correctly in both
   light and dark. :deep() is required because v-html content is not scoped. */
.markdown :deep(> *:first-child) { margin-top: 0; }
.markdown :deep(> *:last-child) { margin-bottom: 0; }
.markdown :deep(p) { margin: 0 0 0.7em; }
.markdown :deep(ul),
.markdown :deep(ol) { margin: 0 0 0.7em; padding-left: 1.4em; }
.markdown :deep(li) { margin: 0.25em 0; }
.markdown :deep(li > p) { margin: 0; }
.markdown :deep(strong) { font-weight: 600; color: var(--color-text); }
.markdown :deep(em) { font-style: italic; }
.markdown :deep(h1),
.markdown :deep(h2),
.markdown :deep(h3),
.markdown :deep(h4) {
  /* Prose, not telemetry — headings stay in the sans stack. */
  font-family: var(--font-body);
  font-weight: 600;
  line-height: 1.3;
  margin: 0.9em 0 0.4em;
  color: var(--color-text);
}
.markdown :deep(h1) { font-size: 1.3em; }
.markdown :deep(h2) { font-size: 1.16em; }
.markdown :deep(h3) { font-size: 1.05em; }
.markdown :deep(a) { color: var(--color-accent); text-decoration: underline; text-underline-offset: 2px; }
.markdown :deep(code) {
  font-family: var(--font-mono);
  font-size: 0.86em;
  background: var(--color-surface-sunken);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  padding: 1px 5px;
}
.markdown :deep(pre) {
  background: var(--color-surface-sunken);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  padding: var(--space-3);
  overflow-x: auto;
  margin: 0 0 0.7em;
}
.markdown :deep(pre code) { background: none; border: none; padding: 0; font-size: 0.86em; }
.markdown :deep(blockquote) {
  border-left: 3px solid var(--color-border-strong);
  margin: 0 0 0.7em;
  padding: 2px 0 2px var(--space-3);
  color: var(--color-text-muted);
}
.markdown :deep(table) {
  border-collapse: collapse;
  width: 100%;
  margin: 0 0 0.7em;
  font-size: 0.92em;
}
.markdown :deep(th),
.markdown :deep(td) { border: 1px solid var(--color-border); padding: 6px 9px; text-align: left; }
.markdown :deep(th) { background: var(--color-surface-sunken); font-weight: 600; }
.markdown :deep(hr) { border: none; border-top: 1px solid var(--color-border); margin: var(--space-4) 0; }
</style>
