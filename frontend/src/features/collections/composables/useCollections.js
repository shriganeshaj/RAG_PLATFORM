import { ref, computed } from 'vue'
import api from '@/api/client'

// The collection list, the create panel's state, and collection-level actions.
// `loadDocuments` / `clearDocuments` come from useDocuments: creating or
// deleting a collection changes which documents are showing.
export function useCollections(activeId, { loadDocuments, clearDocuments }) {
  const collections = ref([])
  const newVisibility = ref('private') // private by default: sharing is a choice
  const createError = ref('')
  const showCreate  = ref(false)
  const newName     = ref('')
  const newDescription = ref('')
  const creating    = ref(false)

  const activeCollection = computed(() =>
    collections.value.find(c => c.id === activeId.value)
  )

  async function loadCollections() {
    collections.value = await api.listCollections()
    if (!activeId.value && collections.value.length) {
      activeId.value = collections.value[0].id
    }
  }

  // ── Collection creation ────────────────────────────────────────────────────
  async function createCollection() {
    if (!newName.value.trim() || creating.value) return
    creating.value = true
    createError.value = ''
    try {
      const created = await api.createCollection({
        name: newName.value.trim(),
        description: newDescription.value.trim(),
        visibility: newVisibility.value,
      })
      newName.value = ''
      newDescription.value = ''
      newVisibility.value = 'private'
      showCreate.value = false
      await loadCollections()
      activeId.value = created.id
      await loadDocuments()
    } catch (e) {
      createError.value = e?.response?.data?.detail || 'Could not create the collection. Please try again.'
    } finally {
      creating.value = false
    }
  }

  // ── Visibility ─────────────────────────────────────────────────────────────
  async function toggleVisibility(c) {
    const next = c.visibility === 'private' ? 'tenant' : 'private'
    try {
      const updated = await api.setCollectionVisibility(c.id, next)
      c.visibility = updated.visibility
    } catch (e) {
      createError.value = e?.response?.data?.detail || 'Could not change who can see this collection.'
      showCreate.value = true
    }
  }

  // ── Deletion ───────────────────────────────────────────────────────────────
  async function deleteCollection(coll) {
    const msg = coll.document_count > 0
      ? `Delete "${coll.name}" and all ${coll.document_count} document(s) inside it? This cannot be undone.`
      : `Delete collection "${coll.name}"? This cannot be undone.`
    if (!confirm(msg)) return
    try {
      await api.deleteCollection(coll.id)
      if (activeId.value === coll.id) {
        activeId.value = ''
        clearDocuments()
      }
      await loadCollections()
    } catch (err) {
      alert(err.response?.data?.detail || 'Delete failed.')
    }
  }

  return {
    collections, activeCollection, loadCollections,
    showCreate, newName, newDescription, newVisibility, creating, createError,
    createCollection, toggleVisibility, deleteCollection,
  }
}
