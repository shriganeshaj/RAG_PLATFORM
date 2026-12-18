import { http } from '@/api/http'

// Collections and their documents.
export const collectionsApi = {
  listCollections() {
    return http.get('/collections').then((r) => r.data)
  },
  createCollection(payload) {
    return http.post('/collections', payload).then((r) => r.data)
  },
  setCollectionVisibility(collectionId, visibility) {
    return http.patch(`/collections/${collectionId}/visibility`, { visibility }).then((r) => r.data)
  },
  deleteCollection(collectionId) {
    return http.delete(`/collections/${collectionId}`)
  },
  listDocuments(collectionId) {
    return http.get('/documents', { params: { collection_id: collectionId } }).then((r) => r.data)
  },
  uploadDocument(collectionId, file) {
    const form = new FormData()
    form.append('file', file)
    return http
      .post('/upload', form, {
        params: { collection_id: collectionId },
        headers: { 'Content-Type': 'multipart/form-data' },
      })
      .then((r) => r.data)
  },
  uploadDocumentsBulk(collectionId, files) {
    const form = new FormData()
    for (const f of files) form.append('files', f)
    return http
      .post('/upload/bulk', form, {
        params: { collection_id: collectionId },
        headers: { 'Content-Type': 'multipart/form-data' },
      })
      .then((r) => r.data)
  },
  deleteDocument(documentId) {
    return http.delete(`/documents/${documentId}`)
  },
}
