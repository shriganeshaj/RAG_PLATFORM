<template>
  <div class="page">
    <CollectionsHeader
      :upload-count="uploadItems.length"
      :upload-open="uploadModalOpen"
      @reopen-upload="uploadModalOpen = true"
      @toggle-create="showCreate = !showCreate"
    />

    <CreateCollectionForm
      v-if="showCreate"
      v-model:name="newName"
      v-model:description="newDescription"
      v-model:visibility="newVisibility"
      :error="createError"
      :creating="creating"
      @submit="createCollection"
      @cancel="showCreate = false"
    />

    <!-- ── Two-column layout ── -->
    <div class="workspace">
      <CollectionList
        :collections="collections"
        :active-id="activeId"
        @select="activeId = $event"
        @delete="deleteCollection"
        @toggle-visibility="toggleVisibility"
      />

      <DocumentsPanel
        :active-id="activeId"
        :collection="activeCollection"
        :documents="documents"
        :is-uploading="isUploading"
        :uploading-name="uploadingName"
        :upload-error="uploadError"
        :deleting-doc-id="deletingDocId"
        :progress-for="progressFor"
        @upload="uploadFiles"
        @delete-document="deleteDocument($event, loadCollections)"
      />
    </div>

    <!-- Live, step-by-step view of what ingestion is doing for each file. Closing
         it never stops anything: the jobs keep running and stay visible in the
         floating panel and in the table rows. -->
    <UploadProgressModal
      :open="uploadModalOpen"
      :items="uploadItems"
      :documents="documents"
      @minimize="uploadModalOpen = false"
      @close="closeUploadModal"
    />
  </div>
</template>

<script setup>
import { ref, onMounted } from 'vue'
import CollectionsHeader from '@/features/collections/components/CollectionsHeader.vue'
import CreateCollectionForm from '@/features/collections/components/CreateCollectionForm.vue'
import CollectionList from '@/features/collections/components/CollectionList.vue'
import DocumentsPanel from '@/features/collections/components/DocumentsPanel.vue'
import UploadProgressModal from '@/features/collections/components/UploadProgressModal.vue'
import { useCollections } from '@/features/collections/composables/useCollections'
import { useDocuments } from '@/features/collections/composables/useDocuments'
import { useUploadFlow } from '@/features/collections/composables/useUploadFlow'

const activeId = ref('')

const {
  documents, deletingDocId, loadDocuments, clearDocuments, deleteDocument, progressFor, startPolling,
} = useDocuments(activeId)

const {
  collections, activeCollection, loadCollections,
  showCreate, newName, newDescription, newVisibility, creating, createError,
  createCollection, toggleVisibility, deleteCollection,
} = useCollections(activeId, { loadDocuments, clearDocuments })

const {
  uploadModalOpen, uploadItems, isUploading, uploadingName, uploadError, uploadFiles, closeUploadModal,
} = useUploadFlow(activeId, { loadDocuments, loadCollections })

onMounted(async () => {
  await loadCollections()
  await loadDocuments()
  startPolling()
})
</script>

<style scoped>
.page {
  padding: var(--space-7);
  max-width: 1280px;
}

/* ── Two-column workspace ───────────────────────────────────────────────── */
.workspace {
  display: grid;
  grid-template-columns: 280px 1fr;
  gap: var(--space-5);
  align-items: start;
}

/* ── Responsive ─────────────────────────────────────────────────────────── */
@media (max-width: 760px) {
  .workspace { grid-template-columns: 1fr; }
}
</style>
