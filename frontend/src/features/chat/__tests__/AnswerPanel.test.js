import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import {
  answerStatus, citationSummary, citedEvidence, claimSummary, coverageRows, latencyChips,
} from '@/features/chat/answerStructure'
import AnswerPanel from '@/features/chat/components/AnswerPanel.vue'

const fact = (over = {}) => ({
  fact_id: 'f1', text: 'refund window', label: 'Refund window', kind: 'entity', status: 'supported',
  evidence_ids: ['E1'], conflict_values: {}, reason: '', addressed: true, ...over,
})

const grounded = (over = {}) => ({
  id: 1, role: 'bot', text: 'The refund window is 30 days [E1].', traceId: 'trace_abc12345',
  sources: [], noAnswer: false, noAnswerReason: null,
  grounding: {
    verified: true, grounding_status: 'grounded', verdict_reason: '', claim_count: 2, supported_claim_count: 2,
    unsupported_claim_count: 0, contradicted_claim_count: 0, claim_support_rate: 1, repair_attempts: 0,
    removed_unsupported: [], invalid_citations_removed: 0,
    evidence: [
      { evidence_id: 'E1', chunk_id: 'c1', document_id: 'doc_1', document_name: 'Refund Policy v2.docx', page_number: 3, page_end: 3 },
      { evidence_id: 'E2', chunk_id: 'c2', document_id: 'doc_2', document_name: 'Other.pdf', page_number: 1, page_end: 1 },
    ],
  },
  manifest: { status: 'grounded', counts: {}, facts: [fact()] },
  citationCheck: { markers: 1, removed: 0, reassigned: 0 },
  latency: { retrieval_ms: 320, generation_ms: 3100 },
  ...over,
})

describe('answerStructure', () => {
  it('names the grounding verdict the server reported, strictest source first', () => {
    expect(answerStatus(grounded()).label).toBe('Grounded')
    const partial = grounded({ grounding: { ...grounded().grounding, grounding_status: 'partially_grounded' } })
    expect(answerStatus(partial)).toMatchObject({ key: 'partially_grounded', tone: 'warn' })
  })

  it('falls back to the manifest, then to why no answer was given, and is null when nothing was checked', () => {
    expect(answerStatus({ manifest: { status: 'conflicting_evidence' } }).label).toBe('Sources conflict')
    expect(answerStatus({ noAnswerReason: 'unverified_claims' }).label).toBe('Could not verify')
    expect(answerStatus({ noAnswerReason: 'low_retrieval_relevance' }).key).toBe('insufficient_evidence')
    expect(answerStatus({ text: 'plain answer' })).toBeNull()
  })

  it('lists each part of the question with its support status and what it cites', () => {
    const rows = coverageRows({
      manifest: {
        facts: [
          fact(),
          fact({ fact_id: 'f2', label: 'Credit policy', status: 'unsupported', evidence_ids: [], reason: 'no passage mentions it' }),
          fact({ fact_id: 'f3', label: 'Price', status: 'conflicting', conflict_values: { 'Pricing 2023': ['$10'], 'Pricing 2024': ['$12'] }, addressed: false }),
        ],
      },
    })
    expect(rows.map((r) => r.label)).toEqual(['Supported', 'No evidence', 'Conflicting'])
    expect(rows[0].cites).toEqual(['E1'])
    expect(rows[2].versions).toEqual([{ doc: 'Pricing 2023', values: ['$10'] }, { doc: 'Pricing 2024', values: ['$12'] }])
    expect(rows[2].unaddressed).toBe(true)
  })

  it('summarises claims only when verification ran', () => {
    expect(claimSummary({ grounding: null })).toBeNull()
    expect(claimSummary(grounded())).toMatchObject({ total: 2, supported: 2, rate: 100 })
  })

  it('reports citation validation, and nothing when the server reported none', () => {
    expect(citationSummary({})).toBeNull()
    expect(citationSummary({ citationCheck: { markers: 3, removed: 1, reassigned: 1 } })).toEqual({ markers: 3, removed: 1, reassigned: 1 })
  })

  it('shows only the passages the text actually cites, with their document and page', () => {
    const cited = citedEvidence(grounded())
    expect(cited).toEqual([{ id: 'E1', name: 'Refund Policy v2.docx', where: 'p3' }])
  })

  it('keeps timing chips in pipeline order and skips unmeasured stages', () => {
    expect(latencyChips({ generation_ms: 3100, retrieval_ms: 320, evaluation_ms: null }).map((c) => c.label)).toEqual(['Retrieval', 'Generation'])
  })
})

describe('AnswerPanel', () => {
  const mountPanel = (message, metrics = []) => mount(AnswerPanel, { props: { message, metrics } })

  it('says what will appear before any answer exists', () => {
    expect(mountPanel(null).get('[data-test=ap-empty]').text()).toMatch(/No answer yet/)
  })

  it('shows the answer text, the verdict, coverage, checks and the cited source', () => {
    const w = mountPanel(grounded(), [{ key: 'faithfulness', label: 'Faithfulness', value: 0.93 }])
    expect(w.get('[data-test=ap-answer]').text()).toContain('The refund window is 30 days')
    expect(w.get('[data-test=ap-status]').text()).toContain('Grounded')
    expect(w.findAll('[data-test=ap-fact]')).toHaveLength(1)
    expect(w.get('[data-test=ap-claims]').text()).toContain('2 of 2')
    expect(w.findAll('[data-test=ap-cited]')).toHaveLength(1)
    expect(w.text()).toContain('Refund Policy v2.docx')
    expect(w.text()).toContain('0.93')
    expect(w.text()).toContain('3.10s')
  })

  it('does not call an unchecked answer grounded', () => {
    const w = mountPanel({ id: 1, role: 'bot', text: 'An answer with no verification.', sources: [] })
    expect(w.find('[data-test=ap-status]').exists()).toBe(false)
    expect(w.get('[data-test=ap-unchecked]').text()).toMatch(/not checked/)
  })

  it('shows which parts have no evidence and what was left out as unverified', () => {
    const msg = grounded({
      manifest: { status: 'partially_grounded', counts: {}, facts: [fact(), fact({ fact_id: 'f2', label: 'Credit policy', status: 'unsupported', evidence_ids: [], reason: 'no passage mentions it' })] },
      grounding: { ...grounded().grounding, grounding_status: 'partially_grounded', removed_unsupported: ['Credits expire after 90 days.'] },
    })
    const w = mountPanel(msg)
    expect(w.get('[data-test=ap-status]').text()).toContain('Partially grounded')
    const rows = w.findAll('[data-test=ap-fact]').map((r) => r.text())
    expect(rows[1]).toContain('No evidence')
    expect(rows[1]).toContain('no passage mentions it')
    expect(w.get('[data-test=ap-removed]').text()).toContain('Credits expire after 90 days.')
  })

  it('shows an insufficient-evidence answer as such, with its text', () => {
    const w = mountPanel({
      id: 1, role: 'bot', text: 'The sources do not contain this.', noAnswer: true, noAnswerReason: 'insufficient_evidence',
      manifest: { status: 'insufficient_evidence', counts: {}, facts: [fact({ status: 'unsupported', evidence_ids: [] })] },
    })
    expect(w.get('[data-test=ap-answer]').text()).toContain('The sources do not contain this.')
    expect(w.get('[data-test=ap-status]').text()).toContain('Insufficient evidence')
  })

  it('shows a waiting state, not an empty answer, while the answer is still starting', () => {
    expect(mountPanel({ id: 1, role: 'bot', loading: true }).find('[data-test=ap-pending]').exists()).toBe(true)
    expect(mountPanel({ id: 1, role: 'bot', streaming: true, text: '' }).find('[data-test=ap-pending]').exists()).toBe(true)
  })
})
