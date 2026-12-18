import { ref } from 'vue'
import { storeToRefs } from 'pinia'
import api from '@/api/client'
import { useUploadStore } from '@/stores/upload'

// A single file uses /upload; multiple files use /upload/bulk (one request,
// all queued for async background ingestion). Documents return as "processing".
// Held in a shared store (stores/upload.js) rather than here, so minimizing the
// dialog or leaving this page does not lose track of the upload, and the corner
// panel can bring the dialog back.
// One entry per file: { key, name, id, uploading, error }. `id` is the document
// id, known once the upload returns; the progress tracker is keyed by it.
export function useUploadFlow(activeId, { loadDocuments, loadCollections }) {
  const upload = useUploadStore()
  const { open: uploadModalOpen, items: uploadItems } = storeToRefs(upload)

  const isUploading = ref(false)
  const uploadingName = ref('')
  const uploadError = ref('')

  function closeUploadModal() {
    upload.clear()
  }

  async function uploadFiles(files) {
    if (!files.length) return
    uploadError.value   = ''
    isUploading.value   = true
    uploadingName.value = files.length === 1 ? files[0].name : `${files.length} files`
    uploadItems.value = files.map((f, i) => ({
      key: `${Date.now()}-${i}`, name: f.name, id: null, uploading: true, error: '',
    }))
    uploadModalOpen.value = true
    try {
      const result = files.length === 1
        ? [await api.uploadDocument(activeId.value, files[0])]
        : await api.uploadDocumentsBulk(activeId.value, files)
      // Match each returned document to its file by name, falling back to position
      // (a duplicate upload returns the EXISTING document, which still matches).
      uploadItems.value = uploadItems.value.map((item, i) => {
        const doc = result.find((d) => d.filename === item.name) || result[i]
        return { ...item, id: doc ? doc.id : null, uploading: false }
      })
      await loadDocuments()
      await loadCollections()
    } catch (err) {
      const message = err.response?.data?.detail || 'Upload failed. Please try again.'
      uploadError.value = message
      uploadItems.value = uploadItems.value.map((item) => ({ ...item, uploading: false, error: message }))
    } finally {
      isUploading.value   = false
      uploadingName.value = ''
    }
  }

  return {
    uploadModalOpen, uploadItems, isUploading, uploadingName, uploadError,
    uploadFiles, closeUploadModal,
  }
}
