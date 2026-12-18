import { ref, watch, onUnmounted } from 'vue'
import api from '@/api/client'

// Documents of the active collection: loading, deleting, and the live
// ingestion progress that decorates rows while they are processing.
export function useDocuments(activeId) {
  const documents = ref([])
  const deletingDocId = ref('')
  let pollHandle = null

  async function loadDocuments() {
    if (!activeId.value) { documents.value = []; return }
    documents.value = await api.listDocuments(activeId.value)
  }

  function clearDocuments() {
    documents.value = []
  }

  // `afterDelete` lets the caller refresh whatever else shows document counts.
  async function deleteDocument(doc, afterDelete) {
    if (!confirm(`Delete "${doc.filename}"? This cannot be undone.`)) return
    deletingDocId.value = doc.id
    try {
      await api.deleteDocument(doc.id)
      await loadDocuments()
      await afterDelete?.()
    } catch (err) {
      alert(err.response?.data?.detail || 'Delete failed.')
    } finally {
      deletingDocId.value = ''
    }
  }

  // ── Live ingestion progress ────────────────────────────────────────────────
  // Jobs are keyed by document_id, so a row can show the stage its own ingestion
  // is on. Failures are ignored: progress is a nicety, and the table must keep
  // working if the endpoint is unavailable.
  const progressJobs = ref([])

  async function loadProgress() {
    try {
      const data = await api.listProgress()
      progressJobs.value = (data.jobs || []).filter(j => j.kind === 'ingestion')
    } catch {
      progressJobs.value = []
    }
  }

  function progressFor(documentId) {
    return progressJobs.value.find(j => j.job_id === documentId && j.status === 'running') || null
  }

  function startPolling() {
    pollHandle = setInterval(() => {
      if (documents.value.some(d => d.status === 'processing')) {
        loadDocuments()
        loadProgress()
      } else if (progressJobs.value.length) {
        // One final read so a just-finished job clears its stage text.
        loadProgress()
      }
    }, 2000)
  }

  function stopPolling() {
    if (pollHandle) clearInterval(pollHandle)
  }

  watch(activeId, loadDocuments)
  onUnmounted(stopPolling)

  return {
    documents, deletingDocId,
    loadDocuments, clearDocuments, deleteDocument,
    progressFor, startPolling,
  }
}
