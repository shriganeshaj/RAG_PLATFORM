import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'

vi.mock('@/api/client', () => ({
  default: { listProgress: vi.fn(), cancelJob: vi.fn(), listCollections: vi.fn(), listDocuments: vi.fn() },
  http: {}, sessionState: {}, onSessionExpired: vi.fn(),
}))

import api from '@/api/client'
import ProgressPanel from '@/features/collections/components/ProgressPanel.vue'
import UploadProgressModal from '@/features/collections/components/UploadProgressModal.vue'
import { useAuthStore } from '@/stores/auth'
import { useUploadStore } from '@/stores/upload'
import { settle } from '@/__tests__/helpers'

const job = (over = {}) => ({
  job_id: 'doc_1', kind: 'ingestion', label: 'mlops.pdf', stage: 'parsing', status: 'running', percent: 5,
  current: 0, total: 0, cancellable: true, elapsed_seconds: 12, completed_stages: ['upload'], detail: '', ...over,
})
const item = (over = {}) => ({ key: 'k1', name: 'mlops.pdf', id: 'doc_1', uploading: false, error: '', ...over })

let uploadUi
beforeEach(() => {
  vi.clearAllMocks()
  uploadUi = useUploadStore()
  useAuthStore().user = { user_id: 'usr_a' } // the corner panel only polls for a signed-in user
})
afterEach(() => {
  document.body.innerHTML = ''
})

describe('upload dialog placement', () => {
  it('renders on <body>, so a transformed page cannot misplace it', async () => {
    api.listProgress.mockResolvedValue({ jobs: [job()] })
    const host = document.createElement('div')
    host.style.transform = 'translateY(0)' // what the page animation applies
    document.body.appendChild(host)
    const w = mount(UploadProgressModal, {
      props: { open: true, items: [item()] }, attachTo: host, global: { stubs: { transition: false } },
    })
    await settle()

    const backdrop = document.body.querySelector('.backdrop')
    expect(backdrop).not.toBeNull()
    expect(host.contains(backdrop)).toBe(false)
    expect(backdrop.parentElement).toBe(document.body)
    w.unmount()
  })

  it('shows nothing while closed', async () => {
    api.listProgress.mockResolvedValue({ jobs: [] })
    const w = mount(UploadProgressModal, { props: { open: false, items: [] }, attachTo: document.body })
    await settle()
    expect(document.body.querySelector('.backdrop')).toBeNull()
    w.unmount()
  })
})

describe('minimizing', () => {
  async function openModal() {
    api.listProgress.mockResolvedValue({ jobs: [job()] })
    const w = mount(UploadProgressModal, { props: { open: true, items: [item()] }, attachTo: document.body })
    await settle()
    return w
  }

  it.each([
    ['the close button', '.close'],
    ['the Minimize button', '.btn.ghost'],
  ])('emits minimize from %s', async (_name, selector) => {
    const w = await openModal()
    document.body.querySelector(selector).click()
    expect(w.emitted('minimize')).toHaveLength(1)
    expect(w.emitted('close')).toBeUndefined() // minimizing never discards the upload
    w.unmount()
  })

  it('emits minimize when the backdrop is clicked, but not when the dialog itself is', async () => {
    const w = await openModal()
    document.body.querySelector('.modal').click()
    expect(w.emitted('minimize')).toBeUndefined()
    document.body.querySelector('.backdrop').click()
    expect(w.emitted('minimize')).toHaveLength(1)
    w.unmount()
  })
})

describe('getting a minimized upload back', () => {
  async function mountPanel() {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/chat', component: { template: '<div />' } }, { path: '/collections', component: { template: '<div />' } }],
    })
    await router.push('/chat')
    const w = mount(ProgressPanel, { global: { plugins: [router], stubs: { transition: false } } })
    await settle()
    return { w, router }
  }

  it('keeps an upload out of the corner while its dialog is open', async () => {
    uploadUi.items = [item()]
    uploadUi.open = true
    api.listProgress.mockResolvedValue({ jobs: [job()] })
    const { w } = await mountPanel()
    expect(w.find('.progress-panel').exists()).toBe(false)
    w.unmount()
  })

  it('shows a minimized upload in the corner with a View button', async () => {
    uploadUi.items = [item()]
    uploadUi.open = false
    api.listProgress.mockResolvedValue({ jobs: [job()] })
    const { w } = await mountPanel()
    expect(w.get('.progress-panel').text()).toContain('mlops.pdf')
    expect(w.get('[data-test=view-upload]').text()).toBe('View')
    w.unmount()
  })

  it('does not show ingestion jobs the dialog is not following', async () => {
    uploadUi.items = [item({ id: 'doc_other' })]
    api.listProgress.mockResolvedValue({ jobs: [job({ job_id: 'doc_stranger', label: 'someone-elses.pdf' })] })
    const { w } = await mountPanel()
    expect(w.find('.progress-panel').exists()).toBe(false)
    w.unmount()
  })

  it('still shows other long-running work, such as summaries', async () => {
    api.listProgress.mockResolvedValue({ jobs: [job({ job_id: 's1', kind: 'summarization', label: 'summary of report' })] })
    const { w } = await mountPanel()
    expect(w.get('.progress-panel').text()).toContain('summary of report')
    expect(w.find('[data-test=view-upload]').exists()).toBe(false)
    w.unmount()
  })

  it('reopens the dialog and takes the user to Collections from the corner', async () => {
    uploadUi.items = [item()]
    uploadUi.open = false
    api.listProgress.mockResolvedValue({ jobs: [job()] })
    const { w, router } = await mountPanel()
    await w.get('[data-test=view-upload]').trigger('click')
    await settle()
    expect(uploadUi.open).toBe(true)
    expect(router.currentRoute.value.path).toBe('/collections')
    w.unmount()
  })

  it('moves the upload out of the corner again once the dialog is reopened', async () => {
    uploadUi.items = [item()]
    uploadUi.open = false
    api.listProgress.mockResolvedValue({ jobs: [job()] })
    const { w } = await mountPanel()
    expect(w.find('.progress-panel').exists()).toBe(true)
    uploadUi.reopen()
    await settle()
    expect(w.find('.progress-panel').exists()).toBe(false)
    w.unmount()
  })
})

describe('upload session store', () => {
  it('cannot be reopened when there is nothing to show', () => {
    uploadUi.reopen()
    expect(uploadUi.open).toBe(false)
  })

  it('forgets the session on Done', () => {
    uploadUi.items = [item()]
    uploadUi.open = true
    uploadUi.clear()
    expect(uploadUi.items).toEqual([])
    expect(uploadUi.open).toBe(false)
  })
})
