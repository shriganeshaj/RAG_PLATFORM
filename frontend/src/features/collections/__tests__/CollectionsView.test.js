import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'

vi.mock('@/api/client', () => ({
  default: {
    listCollections: vi.fn(), listDocuments: vi.fn(), createCollection: vi.fn(), setCollectionVisibility: vi.fn(),
    listProgress: vi.fn(), deleteCollection: vi.fn(), deleteDocument: vi.fn(),
    uploadDocument: vi.fn(), uploadDocumentsBulk: vi.fn(),
  },
  http: {}, sessionState: {}, onSessionExpired: vi.fn(),
}))

import api from '@/api/client'
import { useAuthStore } from '@/stores/auth'
import { useUploadStore } from '@/stores/upload'
import CollectionsView from '@/features/collections/views/CollectionsView.vue'
import { httpError, settle } from '@/__tests__/helpers'

const coll = (over) => ({
  id: 'c1', name: 'Mine', description: '', document_count: 0, visibility: 'private', owner_user_id: 'usr_me', ...over,
})
const doc = (over) => ({ id: 'd1', filename: 'report.pdf', status: 'ready', page_count: 3, chunk_count: 9, ...over })
const file = (name) => new File(['x'], name)

async function mountView({ collections = [coll()], documents = [] } = {}) {
  const auth = useAuthStore()
  auth.user = { user_id: 'usr_me', role: 'user', is_admin: false }
  auth.loading = false
  api.listCollections.mockResolvedValue(collections)
  api.listDocuments.mockResolvedValue(documents)
  api.listProgress.mockResolvedValue({ jobs: [], active: 0 })
  const w = mount(CollectionsView, { global: { stubs: { UploadProgressModal: true } } })
  await settle()
  return w
}

beforeEach(() => vi.clearAllMocks())
afterEach(() => vi.unstubAllGlobals())

describe('creating a collection', () => {
  it('sends the trimmed name and description, then selects the new collection', async () => {
    api.createCollection.mockResolvedValue(coll({ id: 'c9', name: 'Notes' }))
    const w = await mountView({ collections: [] })
    api.listCollections.mockResolvedValue([coll({ id: 'c9', name: 'Notes' })])
    await w.get('.new-btn').trigger('click')
    await w.get('input[placeholder="Collection name"]').setValue('  Notes ')
    await w.get('input[placeholder="Description (optional)"]').setValue(' about stuff ')
    await w.get('.submit-btn').trigger('click')
    await settle()
    expect(api.createCollection).toHaveBeenCalledWith({ name: 'Notes', description: 'about stuff', visibility: 'private' })
    expect(w.find('.create-panel').exists()).toBe(false)
    expect(w.get('.coll-card').classes()).toContain('selected')
    expect(api.listDocuments).toHaveBeenLastCalledWith('c9')
  })

  it('keeps Create disabled until a name is typed', async () => {
    const w = await mountView({ collections: [] })
    await w.get('.new-btn').trigger('click')
    expect(w.get('.submit-btn').attributes('disabled')).toBeDefined()
    await w.get('.cancel-btn').trigger('click')
    expect(w.find('.create-panel').exists()).toBe(false)
  })
})

describe('deleting a collection', () => {
  it('asks first and does nothing when declined', async () => {
    vi.stubGlobal('confirm', vi.fn(() => false))
    const w = await mountView({ collections: [coll({ document_count: 2 })] })
    await w.get('.coll-card .icon-btn').trigger('click')
    expect(confirm).toHaveBeenCalledWith('Delete "Mine" and all 2 document(s) inside it? This cannot be undone.')
    expect(api.deleteCollection).not.toHaveBeenCalled()
  })

  it('deletes through the API, clears the selection and reloads', async () => {
    vi.stubGlobal('confirm', vi.fn(() => true))
    api.deleteCollection.mockResolvedValue({})
    const w = await mountView()
    expect(w.find('.docs-title').exists()).toBe(true)
    api.listCollections.mockResolvedValue([])
    await w.get('.coll-card .icon-btn').trigger('click')
    await settle()
    expect(confirm).toHaveBeenCalledWith('Delete collection "Mine"? This cannot be undone.')
    expect(api.deleteCollection).toHaveBeenCalledWith('c1')
    expect(w.find('.coll-card').exists()).toBe(false)
    expect(w.find('.select-hint').exists()).toBe(true)
  })

  it('alerts with the server detail when the delete fails', async () => {
    vi.stubGlobal('confirm', vi.fn(() => true))
    vi.stubGlobal('alert', vi.fn())
    api.deleteCollection.mockRejectedValue(httpError(403, 'Not yours.'))
    const w = await mountView()
    await w.get('.coll-card .icon-btn').trigger('click')
    await settle()
    expect(alert).toHaveBeenCalledWith('Not yours.')
  })
})

describe('documents', () => {
  it('lists the active collection\'s documents and selects the first collection', async () => {
    const w = await mountView({ documents: [doc()] })
    expect(api.listDocuments).toHaveBeenCalledWith('c1')
    expect(w.get('.filename-text').text()).toBe('report.pdf')
    expect(w.get('.badge-base').text()).toBe('ready')
    expect(w.get('.docs-subtitle').text()).toBe('1 document')
  })

  it('says so when a collection has no documents', async () => {
    const w = await mountView()
    expect(w.text()).toContain('No documents yet. Upload one above.')
  })

  it('deletes a document after confirmation and reloads', async () => {
    vi.stubGlobal('confirm', vi.fn(() => true))
    api.deleteDocument.mockResolvedValue({})
    const w = await mountView({ documents: [doc()] })
    api.listDocuments.mockResolvedValue([])
    await w.get('.doc-table .icon-btn').trigger('click')
    await settle()
    expect(confirm).toHaveBeenCalledWith('Delete "report.pdf"? This cannot be undone.')
    expect(api.deleteDocument).toHaveBeenCalledWith('d1')
    expect(w.find('.doc-table').exists()).toBe(false)
  })

  it('does not delete a document when declined', async () => {
    vi.stubGlobal('confirm', vi.fn(() => false))
    const w = await mountView({ documents: [doc()] })
    await w.get('.doc-table .icon-btn').trigger('click')
    expect(api.deleteDocument).not.toHaveBeenCalled()
  })
})

describe('uploading', () => {
  it('uploads a single dropped file with uploadDocument and tracks it in the upload store', async () => {
    api.uploadDocument.mockResolvedValue(doc({ id: 'd7', filename: 'a.pdf', status: 'processing' }))
    const w = await mountView()
    const f = file('a.pdf')
    await w.get('.drop-zone').trigger('drop', { dataTransfer: { files: [f] } })
    await settle()
    expect(api.uploadDocument).toHaveBeenCalledWith('c1', f)
    expect(api.uploadDocumentsBulk).not.toHaveBeenCalled()
    const upload = useUploadStore()
    expect(upload.open).toBe(true)
    expect(upload.items).toEqual([expect.objectContaining({ name: 'a.pdf', id: 'd7', uploading: false, error: '' })])
  })

  it('sends several files in one bulk request', async () => {
    api.uploadDocumentsBulk.mockResolvedValue([doc({ id: 'd1', filename: 'a.pdf' }), doc({ id: 'd2', filename: 'b.pdf' })])
    const w = await mountView()
    const files = [file('a.pdf'), file('b.pdf')]
    await w.get('.drop-zone').trigger('drop', { dataTransfer: { files } })
    await settle()
    expect(api.uploadDocumentsBulk).toHaveBeenCalledWith('c1', files)
    expect(useUploadStore().items.map((i) => i.id)).toEqual(['d1', 'd2'])
  })

  it('shows the server error and marks each item failed when the upload fails', async () => {
    api.uploadDocument.mockRejectedValue(httpError(413, 'Too large.'))
    const w = await mountView()
    await w.get('.drop-zone').trigger('drop', { dataTransfer: { files: [file('a.pdf')] } })
    await settle()
    expect(w.get('.error-banner').text()).toContain('Too large.')
    expect(useUploadStore().items[0]).toMatchObject({ uploading: false, error: 'Too large.' })
    expect(w.find('.drop-zone.uploading').exists()).toBe(false)
  })

  it('offers a pill to reopen a minimized upload dialog', async () => {
    const w = await mountView()
    const upload = useUploadStore()
    upload.items = [{ key: 'k', name: 'a.pdf', id: 'd1', uploading: false, error: '' }]
    upload.open = false
    await settle()
    const pill = w.get('[data-test=reopen-upload]')
    expect(pill.text()).toContain('1 file')
    await pill.trigger('click')
    expect(upload.open).toBe(true)
  })
})
