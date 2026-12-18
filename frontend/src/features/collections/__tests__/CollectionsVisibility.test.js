import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'

vi.mock('@/api/client', () => ({
  default: {
    listCollections: vi.fn(), listDocuments: vi.fn(), createCollection: vi.fn(),
    setCollectionVisibility: vi.fn(), listProgress: vi.fn(), deleteCollection: vi.fn(), deleteDocument: vi.fn(),
  },
  http: {}, sessionState: {}, onSessionExpired: vi.fn(),
}))

import api from '@/api/client'
import { useAuthStore } from '@/stores/auth'
import CollectionsView from '@/features/collections/views/CollectionsView.vue'
import { httpError, settle } from '@/__tests__/helpers'

const coll = (over) => ({
  id: 'c1', name: 'Mine', description: '', document_count: 0, visibility: 'private', owner_user_id: 'usr_me', ...over,
})

async function mountView(collections, user = { user_id: 'usr_me', role: 'user', is_admin: false }) {
  const auth = useAuthStore()
  auth.user = user
  auth.loading = false
  api.listCollections.mockResolvedValue(collections)
  api.listDocuments.mockResolvedValue([])
  api.listProgress.mockResolvedValue({ jobs: [], active: 0 })
  const w = mount(CollectionsView, { global: { stubs: { UploadProgressModal: true } } })
  await settle()
  return w
}

beforeEach(() => vi.clearAllMocks())

describe('collection visibility in the UI', () => {
  it('creates a private collection unless the user chooses to share it', async () => {
    api.createCollection.mockResolvedValue(coll({ id: 'c9' }))
    const w = await mountView([])
    await w.get('.new-btn').trigger('click')
    expect(w.get('select[aria-label="Who can see this collection"]').element.value).toBe('private')
    await w.get('input[placeholder="Collection name"]').setValue('Notes')
    await w.get('.submit-btn').trigger('click')
    await settle()
    expect(api.createCollection).toHaveBeenCalledWith({ name: 'Notes', description: '', visibility: 'private' })
  })

  it('sends "tenant" when the user picks everyone in the workspace', async () => {
    api.createCollection.mockResolvedValue(coll({ id: 'c9' }))
    const w = await mountView([])
    await w.get('.new-btn').trigger('click')
    await w.get('select[aria-label="Who can see this collection"]').setValue('tenant')
    await w.get('input[placeholder="Collection name"]').setValue('Team docs')
    await w.get('.submit-btn').trigger('click')
    await settle()
    expect(api.createCollection).toHaveBeenCalledWith(expect.objectContaining({ visibility: 'tenant' }))
  })

  it('shows the server refusal when creation is not allowed', async () => {
    api.createCollection.mockRejectedValue(httpError(403, 'Missing permission knowledge_base:create.'))
    const w = await mountView([])
    await w.get('.new-btn').trigger('click')
    await w.get('input[placeholder="Collection name"]').setValue('x')
    await w.get('.submit-btn').trigger('click')
    await settle()
    expect(w.get('[role=alert]').text()).toContain('knowledge_base:create')
  })

  it('labels each collection and offers sharing only to its owner', async () => {
    const w = await mountView([
      coll({ id: 'c1', name: 'Mine' }),
      coll({ id: 'c2', name: 'Shared with me', visibility: 'tenant', owner_user_id: 'usr_other' }),
    ])
    const cards = w.findAll('.coll-card')
    expect(cards[0].get('.vis-badge').text()).toBe('Private')
    expect(cards[0].get('.vis-toggle').text()).toBe('Share')
    expect(cards[1].get('.vis-badge').text()).toBe('Shared')
    expect(cards[1].find('.vis-toggle').exists()).toBe(false)
  })

  it('lets an administrator change the visibility of anyone\'s collection and labels the list as all', async () => {
    const w = await mountView(
      [coll({ id: 'c2', name: 'Theirs', owner_user_id: 'usr_other' })],
      { user_id: 'usr_admin', role: 'admin', is_admin: true },
    )
    expect(w.text()).toContain('All collections in your workspace')
    expect(w.find('.coll-card .vis-toggle').exists()).toBe(true)
  })

  it('toggles visibility through the API and updates the badge', async () => {
    api.setCollectionVisibility.mockResolvedValue(coll({ visibility: 'tenant' }))
    const w = await mountView([coll({})])
    await w.get('.vis-toggle').trigger('click')
    await settle()
    expect(api.setCollectionVisibility).toHaveBeenCalledWith('c1', 'tenant')
    expect(w.get('.vis-badge').text()).toBe('Shared')
    expect(w.get('.vis-toggle').text()).toBe('Make private')
  })

  it('heads a normal user\'s list "Your collections"', async () => {
    expect((await mountView([coll({})])).text()).toContain('Your collections')
  })
})
