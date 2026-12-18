<template>
  <div class="docs-col">

    <!-- nothing selected -->
    <div v-if="!activeId" class="select-hint">
      <div class="hint-icon"><Icon name="folder" :size="28" :stroke-width="1.5" /></div>
      <div class="hint-title">Select a collection</div>
      <div class="hint-body">Click a collection on the left to view and upload its documents.</div>
    </div>

    <!-- collection selected -->
    <template v-else>
      <div class="docs-header">
        <div>
          <div class="docs-title">{{ collection?.name }}</div>
          <div class="docs-subtitle text-muted">{{ documents.length }} document{{ documents.length === 1 ? '' : 's' }}</div>
        </div>
      </div>

      <DocumentDropZone
        :is-uploading="isUploading"
        :uploading-name="uploadingName"
        @upload="emit('upload', $event)"
      />

      <ErrorBanner v-if="uploadError" :message="uploadError" />

      <DocumentTable
        v-if="documents.length"
        :documents="documents"
        :deleting-doc-id="deletingDocId"
        :progress-for="progressFor"
        @delete="emit('delete-document', $event)"
      />

      <EmptyHint v-else style="margin-top:16px;">
        No documents yet. Upload one above.
      </EmptyHint>
    </template>
  </div>
</template>

<script setup>
import Icon from '@/components/Icon.vue'
import DocumentDropZone from '@/features/collections/components/DocumentDropZone.vue'
import DocumentTable from '@/features/collections/components/DocumentTable.vue'
import EmptyHint from '@/features/collections/components/EmptyHint.vue'
import ErrorBanner from '@/features/collections/components/ErrorBanner.vue'

defineProps({
  activeId: { type: String, default: '' },
  collection: { type: Object, default: undefined },
  documents: { type: Array, required: true },
  isUploading: { type: Boolean, default: false },
  uploadingName: { type: String, default: '' },
  uploadError: { type: [String, Object, Array], default: '' },
  deletingDocId: { type: String, default: '' },
  progressFor: { type: Function, required: true },
})
const emit = defineEmits(['upload', 'delete-document'])
</script>

<style scoped>
.docs-col {
  min-height: 300px;
}

/* select hint */
.select-hint {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  min-height: 320px;
  border: 1px dashed var(--color-border-strong);
  border-radius: var(--radius-md);
  background: var(--color-surface);
  text-align: center;
  gap: var(--space-2);
  color: var(--color-text-muted);
}
.hint-icon  { display: grid; place-items: center; width: 48px; height: 48px; border-radius: var(--radius-md); border: 1px solid var(--color-border); background: var(--color-surface-sunken); color: var(--color-text-faint); margin-bottom: var(--space-2); }
.hint-title { font-weight: 600; font-size: 14px; color: var(--color-text); }
.hint-body  { font-size: 13px; max-width: 280px; }

/* docs header */
.docs-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: var(--space-3);
  padding-bottom: var(--space-2);
  border-bottom: 1px solid var(--color-border-subtle);
}
.docs-title    { font-weight: 600; font-size: 13px; letter-spacing: 0.06em; text-transform: uppercase; color: var(--color-text); }
.docs-subtitle { font-size: 11px; margin-top: 3px; letter-spacing: 0.04em; }
</style>
