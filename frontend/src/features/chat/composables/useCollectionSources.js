import { computed, ref, watch } from 'vue'
import api from '@/api/client'
import { useChatStore } from '@/stores/chat'

// The collection list, the selected collection's ready documents, and the
// titles derived from the current scope.
export function useCollectionSources() {
  const store = useChatStore()

  const collections = ref([])
  const documents = ref([])

  const selectedDocName = computed(() => documents.value.find((d) => d.id === store.selectedDocumentId)?.filename || '')
  const scopeTitle = computed(() => (store.selectedDocumentId ? selectedDocName.value : 'Ask your sources'))
  const scopeSubtitle = computed(() => (
    store.selectedDocumentId
      ? 'Answers are drawn only from this document, then scored and gated before delivery.'
      : 'Answers are grounded in every document in this collection, scored and gated before delivery.'
  ))
  const activeCollectionName = computed(() => {
    const c = collections.value.find(c => c.id === store.selectedCollectionId)
    return c ? c.name : ''
  })

  // Load collections on mount (non-destructive — keeps existing chat).
  async function loadCollections() {
    collections.value = await api.listCollections()
    const stillThere = collections.value.some((c) => c.id === store.selectedCollectionId)
    if (collections.value.length && (!store.selectedCollectionId || !stillThere)) {
      store.selectedCollectionId = collections.value[0].id
    } else if (!collections.value.length) {
      store.selectedCollectionId = ''
    }
  }

  // Load the selected collection's ready documents for the document picker.
  async function loadDocuments() {
    documents.value = []
    if (!store.selectedCollectionId) return
    try {
      const docs = await api.listDocuments(store.selectedCollectionId)
      documents.value = docs.filter(d => d.status === 'ready')
    } catch (e) {
      documents.value = []
    }
    // Clear a stale document selection that isn't in the new collection.
    if (store.selectedDocumentId && !documents.value.some(d => d.id === store.selectedDocumentId)) {
      store.selectedDocumentId = ''
    }
  }

  // Reload documents whenever the collection changes.
  watch(() => store.selectedCollectionId, loadDocuments)

  return {
    collections, documents, scopeTitle, scopeSubtitle, activeCollectionName,
    loadCollections, loadDocuments,
  }
}
