import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'

vi.mock('@/api/admin', () => ({
  adminApi: { documents: vi.fn(), jobs: vi.fn(), reindexDocument: vi.fn(), deleteDocument: vi.fn() },
}))

import { adminApi } from '@/api/admin'
import AdminDocuments from '@/features/admin/views/AdminDocuments.vue'
import { PLATFORM_CAPS, TENANT_ADMIN_CAPS, httpError, settle, signInAs, stubs } from '@/__tests__/helpers'

const doc = (over) => ({
  id: 'doc_1', filename: 'report.pdf', collection_id: 'c1', collection_name: 'Policies', status: 'ready', error: null,
  page_count: 10, chunk_count: 40, text_count: 30, table_count: 5, image_count: 5, entity_count: 0,
  created_at: 1760000000, pipeline_version: 'pv1', content_hash: 'abc', cloned_from: null, tenant_id: 'tenant_a',
  job: null, can_reindex: true, ...over,
})
const listing = (documents, total = documents.length) => ({
  documents, total, limit: 25, offset: 0, collections: [{ id: 'c1', name: 'Policies' }],
})

async function mountDocs(documents = [doc({})]) {
  adminApi.documents.mockResolvedValue(listing(documents))
  adminApi.jobs.mockResolvedValue({ jobs: [], active: 0 })
  const w = mount(AdminDocuments, stubs)
  await settle()
  return w
}
const rows = (w) => w.findAll('[data-test=doc-row]')

beforeEach(() => signInAs(TENANT_ADMIN_CAPS))

describe('inventory', () => {
  it('lists documents with status, counts and pipeline version', async () => {
    const w = await mountDocs()
    expect(adminApi.documents).toHaveBeenCalledWith({ limit: 25, offset: 0 })
    const text = rows(w)[0].text()
    expect(text).toContain('report.pdf')
    expect(text).toContain('Policies')
    expect(text).toContain('10 pages')
    expect(text).toContain('pv1')
  })

  it('shows a processing error on failed documents', async () => {
    const w = await mountDocs([doc({ status: 'failed', error: 'parser exploded' })])
    expect(w.get('[data-test=doc-error]').text()).toBe('parser exploded')
    expect(rows(w)[0].get('[data-test=reindex]').text()).toBe('Retry')
  })

  it('filters by status and search, restarting from page one', async () => {
    const w = await mountDocs()
    await w.get('[data-test=search]').setValue(' broken ')
    await w.get('[data-test=status-filter]').setValue('failed')
    await settle()
    expect(adminApi.documents).toHaveBeenLastCalledWith({ limit: 25, offset: 0, q: 'broken', status: 'failed' })
  })

  it('shows an empty state', async () => {
    const w = await mountDocs([])
    expect(w.get('[data-test=empty]').text()).toMatch(/no documents match/i)
  })

  it('shows a load failure and recovers on retry', async () => {
    adminApi.documents.mockRejectedValueOnce(httpError(500))
    adminApi.jobs.mockResolvedValue({ jobs: [] })
    const w = mount(AdminDocuments, stubs)
    await settle()
    expect(w.get('[role=alert]').text()).toMatch(/server hit an error/i)
    adminApi.documents.mockResolvedValueOnce(listing([doc({})]))
    await w.get('[role=alert] button').trigger('click')
    await settle()
    expect(rows(w)).toHaveLength(1)
  })

  it('shows only the ingestion jobs that are running', async () => {
    adminApi.documents.mockResolvedValue(listing([doc({})]))
    adminApi.jobs.mockResolvedValue({
      jobs: [
        { job_id: 'j1', kind: 'ingestion', status: 'running', label: 'big.pdf', stage: 'embedding', percent: 42 },
        { job_id: 'j2', kind: 'summarization', status: 'running', label: 'sum', stage: 'x', percent: 1 },
        { job_id: 'j3', kind: 'ingestion', status: 'done', label: 'old.pdf', stage: 'done', percent: 100 },
      ],
    })
    const w = mount(AdminDocuments, stubs)
    await settle()
    const jobs = w.get('[data-test=jobs]').text()
    expect(jobs).toContain('big.pdf')
    expect(jobs).toContain('42%')
    expect(jobs).not.toContain('sum')
    expect(jobs).not.toContain('old.pdf')
  })

  it('only shows the tenant of a document to a platform admin', async () => {
    expect((await mountDocs()).text()).not.toContain('· tenant_a')
    signInAs(PLATFORM_CAPS)
    expect((await mountDocs()).text()).toContain('· tenant_a')
  })
})

describe('actions', () => {
  it('has no retry/re-index while a document is processing', async () => {
    const w = await mountDocs([doc({ status: 'processing' })])
    expect(rows(w)[0].find('[data-test=reindex]').exists()).toBe(false)
  })

  it('disables re-index, with the reason, when the original upload is gone', async () => {
    const w = await mountDocs([doc({ can_reindex: false })])
    const btn = rows(w)[0].get('[data-test=reindex]')
    expect(btn.attributes('disabled')).toBeDefined()
    expect(btn.attributes('title')).toMatch(/no longer stored/i)
  })

  it('warns that re-indexing removes the current chunks, then runs it on confirmation', async () => {
    adminApi.reindexDocument.mockResolvedValue({ status: 'processing' })
    const w = await mountDocs()
    await w.get('[data-test=reindex]').trigger('click')
    expect(w.get('[role=dialog]').text()).toMatch(/missing from search results/i)
    expect(adminApi.reindexDocument).not.toHaveBeenCalled()
    await w.get('[data-test=confirm]').trigger('click')
    await settle()
    expect(adminApi.reindexDocument).toHaveBeenCalledWith('doc_1')
    expect(w.get('[data-test=notice]').text()).toContain('restarted')
  })

  it('requires confirmation before deleting, and says it is permanent', async () => {
    const w = await mountDocs()
    await w.get('[data-test=delete]').trigger('click')
    const dialog = w.get('[role=dialog]')
    expect(dialog.text()).toMatch(/permanently delete "report\.pdf"/i)
    expect(dialog.text()).toMatch(/cannot be undone/i)
    expect(adminApi.deleteDocument).not.toHaveBeenCalled()
    await w.get('[data-test=cancel]').trigger('click')
    expect(adminApi.deleteDocument).not.toHaveBeenCalled()
  })

  it('deletes after confirmation and refreshes the list', async () => {
    adminApi.deleteDocument.mockResolvedValue({})
    const w = await mountDocs()
    await w.get('[data-test=delete]').trigger('click')
    await w.get('[data-test=confirm]').trigger('click')
    await settle()
    expect(adminApi.deleteDocument).toHaveBeenCalledWith('doc_1')
    expect(adminApi.documents).toHaveBeenCalledTimes(2)
    expect(w.find('[role=dialog]').exists()).toBe(false)
  })

  it('shows the server refusal inside the dialog and leaves the document alone', async () => {
    adminApi.deleteDocument.mockRejectedValue(httpError(404, 'Document not found'))
    const w = await mountDocs()
    await w.get('[data-test=delete]').trigger('click')
    await w.get('[data-test=confirm]').trigger('click')
    await settle()
    expect(w.get('[role=dialog] [role=alert]').text()).toContain('Document not found')
    expect(adminApi.documents).toHaveBeenCalledTimes(1)
  })

  it('reports a conflict from the server when re-indexing is refused', async () => {
    adminApi.reindexDocument.mockRejectedValue(httpError(409, 'This document is already being processed.'))
    const w = await mountDocs()
    await w.get('[data-test=reindex]').trigger('click')
    await w.get('[data-test=confirm]').trigger('click')
    await settle()
    expect(w.get('[role=dialog] [role=alert]').text()).toContain('already being processed')
  })
})
