import { beforeEach, describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { createRouter, createMemoryHistory } from 'vue-router'
import ChatComposer from '@/features/chat/components/ChatComposer.vue'
import ChatIntro from '@/features/chat/components/ChatIntro.vue'
import DocumentPicker from '@/features/chat/components/DocumentPicker.vue'
import EvalStatCards from '@/features/chat/components/EvalStatCards.vue'
import EvidenceSidebar from '@/features/chat/components/EvidenceSidebar.vue'
import { useChatStore } from '@/stores/chat'
import { settle } from '@/__tests__/helpers'

const router = createRouter({
  history: createMemoryHistory(),
  routes: ['/', '/collections', '/mcp', '/traces/:id'].map((path) => ({ path, component: { template: '<div/>' } })),
})
const global = { plugins: [router] }

const docs = [
  { id: 'd1', filename: 'Multilingual Dataset.pdf', page_count: 18 },
  { id: 'd2', filename: 'Marathi NLP.docx', page_count: 12 },
  { id: 'd3', filename: 'Budget.xlsx', page_count: 3 },
]

let chat
beforeEach(() => {
  chat = useChatStore()
  chat.selectedCollectionId = 'c1'
  chat.selectedDocumentId = ''
})

describe('DocumentPicker', () => {
  const mountPicker = () => mount(DocumentPicker, { props: { documents: docs }, global, attachTo: document.body })

  it('numbers documents and shows a type · size subtitle', () => {
    const w = mountPicker()
    expect(w.get('[data-test=doc-count]').text()).toBe('3')
    const text = w.text()
    expect(text).toContain('1. Multilingual Dataset.pdf')
    expect(text).toContain('PDF · 18 pages')
    expect(text).toContain('XLSX · 3 sheets')
    expect(text).toContain('Asking across all 3 documents')
  })

  it('narrows by search while keeping the numbers stable', async () => {
    const w = mountPicker()
    await w.get('[data-test=doc-search]').setValue('marathi')
    expect(w.findAll('[role=option]')).toHaveLength(1)
    expect(w.text()).toContain('2. Marathi NLP.docx')
  })

  it('selects a document to scope questions to it, and clears it on a second click', async () => {
    const w = mountPicker()
    await w.findAll('[role=option]')[1].trigger('click')
    expect(chat.selectedDocumentId).toBe('d2')
    expect(w.text()).toContain('Asking only in 1 of 3 documents')
    await w.findAll('[role=option]')[1].trigger('click')
    expect(chat.selectedDocumentId).toBe('')
  })

  it('offers All documents as an explicit choice that is selected by default and restores the whole scope', async () => {
    const w = mountPicker()
    expect(w.get('[data-test=doc-all]').attributes('aria-pressed')).toBe('true')
    await w.findAll('[role=option]')[0].trigger('click')
    expect(w.get('[data-test=doc-all]').attributes('aria-pressed')).toBe('false')
    expect(w.findAll('[role=option]')[0].attributes('aria-selected')).toBe('true')
    await w.get('[data-test=doc-all]').trigger('click')
    expect(chat.selectedDocumentId).toBe('')
    expect(w.get('[data-test=doc-all]').attributes('aria-pressed')).toBe('true')
  })

  it('filters by file type', async () => {
    const w = mountPicker()
    await w.get('[data-test=doc-filter]').trigger('click')
    const word = w.findAll('[role=menuitemradio]').find((b) => b.text().startsWith('Word'))
    await word.trigger('click')
    expect(w.findAll('[role=option]')).toHaveLength(1)
  })
})

describe('ChatComposer', () => {
  const mountComposer = (props = {}) => mount(ChatComposer, { props: { modelValue: '', documents: docs, ...props }, global, attachTo: document.body })

  it('disables Send until there is a question', async () => {
    const w = mountComposer()
    expect(w.get('[data-test=send]').attributes('disabled')).toBeDefined()
    await w.setProps({ modelValue: 'What is RAG?' })
    expect(w.get('[data-test=send]').attributes('disabled')).toBeUndefined()
  })

  it('offers ready-made prompts when the box starts with a slash, and fills the one chosen', async () => {
    const w = mountComposer({ modelValue: '/' })
    await w.get('[data-test=composer]').trigger('input')
    expect(w.find('[data-test=prompt-menu]').exists()).toBe(true)
    await w.findAll('[data-test=prompt-option]')[0].trigger('mousedown')
    expect(w.emitted('update:modelValue').at(-1)[0]).toMatch(/Summarize/)
  })

  it('scopes the question to one source from the @ menu', async () => {
    const w = mountComposer()
    await w.get('[data-test=tool-source]').trigger('click')
    expect(w.find('[data-test=source-menu]').exists()).toBe(true)
    await w.findAll('[data-test=source-option]')[0].trigger('click')
    expect(chat.selectedDocumentId).toBe('d1')
    await settle()
    expect(w.get('[data-test=scope-chip]').text()).toContain('Multilingual Dataset.pdf')
  })

  it('sends at a chosen length from the split button', async () => {
    const w = mountComposer({ modelValue: 'q' })
    await w.get('[data-test=send-more]').trigger('click')
    expect(w.find('[data-test=length-menu]').exists()).toBe(true)
    await w.findAll('[data-test=length-menu] [role=menuitem]')[0].trigger('click')
    expect(w.emitted('submit').at(-1)).toHaveLength(1)
    expect(typeof w.emitted('submit').at(-1)[0]).toBe('string')
  })

  it('submits on Enter and keeps Shift+Enter for a new line', async () => {
    const w = mountComposer({ modelValue: 'q' })
    await w.get('[data-test=composer]').trigger('keydown', { key: 'Enter', shiftKey: true })
    expect(w.emitted('submit')).toBeUndefined()
    await w.get('[data-test=composer]').trigger('keydown', { key: 'Enter' })
    expect(w.emitted('submit')).toHaveLength(1)
  })
})

describe('EvidenceSidebar', () => {
  const src = (i, relevance) => ({
    chunk_id: `c${i}`, document_id: 'd1', document_name: `Doc ${i}.pdf`, page_number: i, snippet: `passage ${i}`, relevance,
  })
  const mountEvidence = (props = {}) => mount(EvidenceSidebar, { props: { sources: [], ...props }, global })
  // The panel opens on the Answer tab; the source list lives on Citations.
  const mountCitations = async (props = {}) => {
    const w = mountEvidence(props)
    await w.get('[data-test=ev-tab-citations]').trigger('click')
    return w
  }

  it('opens on the Answer tab', () => {
    const w = mountEvidence()
    expect(w.get('[data-test=ev-tab-answer]').attributes('aria-selected')).toBe('true')
    expect(w.find('[data-test=answer-panel]').exists()).toBe(true)
  })

  it('says what will appear when there are no sources yet', async () => {
    const w = await mountCitations()
    expect(w.get('[data-test=ev-empty]').text()).toMatch(/Ask a question/)
    expect(w.get('[data-test=evidence-count]').text()).toBe('0')
  })

  it('lists the best-scored sources first and shows their scores', async () => {
    const w = await mountCitations({ sources: [src(1, 0.4), src(2, 0.92), src(3, null)] })
    const first = w.get('[data-test=ev-source-1]')
    expect(first.text()).toContain('Doc 2.pdf')
    expect(first.text()).toContain('0.92')
    expect(w.get('[data-test=ev-source-3]').text()).toContain('Doc 3.pdf')
    expect(w.get('[data-test=ev-source-3]').text()).not.toMatch(/\d\.\d\d/)
  })

  it('shows five sources and expands to all of them on request', async () => {
    const w = await mountCitations({ sources: [1, 2, 3, 4, 5, 6, 7].map((i) => src(i, 1 - i / 10)) })
    expect(w.findAll('[data-test^=ev-source-]')).toHaveLength(5)
    await w.get('[data-test=ev-all]').trigger('click')
    expect(w.findAll('[data-test^=ev-source-]')).toHaveLength(7)
  })

  it('opens a source and can be closed', async () => {
    const w = await mountCitations({ sources: [src(1, 0.9)] })
    await w.get('[data-test=ev-source-1]').trigger('click')
    expect(w.emitted('open-source')[0][0].chunk_id).toBe('c1')
    await w.get('[data-test=ev-close]').trigger('click')
    expect(w.emitted('close')).toHaveLength(1)
    expect(w.find('[data-test=ev-fold]').exists()).toBe(false)   // open or closed, nothing in between
  })

  it('reports the answer details on the Details tab', async () => {
    const w = mountEvidence({
      sources: [src(1, 0.9)],
      message: { traceId: 'trace_1', metrics: { faithfulness: 1 }, style: 'brief' },
      trace: { versions: { generator_model: 'google/gemma-4-E4B-it' } },
    })
    await w.get('[data-test=ev-tab-details]').trigger('click')
    expect(w.text()).toContain('Allowed')
    expect(w.text()).toContain('gemma-4-E4B-it')
    expect(w.text()).toContain('brief')
  })
})

describe('EvalStatCards and ChatIntro', () => {
  const summary = {
    trend_window_days: 7,
    p90_evaluation_ms: 2000, p95_evaluation_ms: 3500,
    p90_evaluation_ms_recent: 1820, p90_evaluation_ms_previous: 2068,
    p95_evaluation_ms_recent: 3240, p95_evaluation_ms_previous: 3522,
  }

  it('shows P90 and P95 with a green drop against the prior window', () => {
    const w = mount(EvalStatCards, { props: { summary } })
    expect(w.get('[data-test=stat-p90]').text()).toContain('1.82s')
    expect(w.get('[data-test=stat-p90]').text()).toContain('12%')
    expect(w.get('[data-test=stat-p90]').text()).toContain('vs prior 7d')
    expect(w.get('[data-test=stat-p90] .esc-delta').classes()).toContain('is-better')
    expect(w.get('[data-test=stat-p95]').text()).toContain('3.24s')
  })

  it('shows a rise in red', () => {
    const w = mount(EvalStatCards, { props: { summary: { ...summary, p90_evaluation_ms_recent: 2500, p90_evaluation_ms_previous: 2000 } } })
    expect(w.get('[data-test=stat-p90] .esc-delta').classes()).toContain('is-worse')
  })

  it('falls back to the overall figure, without an arrow, when the recent window is empty', () => {
    const w = mount(EvalStatCards, { props: { summary: { ...summary, p90_evaluation_ms_recent: null, p90_evaluation_ms_previous: null } } })
    const card = w.get('[data-test=stat-p90]')
    expect(card.text()).toContain('2.00s')
    expect(card.find('.esc-delta').exists()).toBe(false)
    expect(card.text()).toContain('recent traces')
  })

  it('ChatIntro shows the title and cards, but no cards when there is no latency data', () => {
    const withData = mount(ChatIntro, { props: { title: 'Ask your sources', subtitle: 'Sub', metricsSummary: summary } })
    expect(withData.get('[data-test=intro-title]').text()).toBe('Ask your sources')
    expect(withData.find('.esc').exists()).toBe(true)
    const without = mount(ChatIntro, { props: { title: 'Ask your sources', subtitle: 'Sub', metricsSummary: { p90_evaluation_ms: null, p90_evaluation_ms_recent: null } } })
    expect(without.find('.esc').exists()).toBe(false)
    expect(mount(ChatIntro, { props: { title: 'T', subtitle: 'S' } }).find('.esc').exists()).toBe(false)
  })
})
