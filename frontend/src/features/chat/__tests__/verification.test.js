import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import DOMPurify from 'dompurify'
import { marked } from 'marked'
import { answerNotices, degradedNotes, rerankStatus, verificationStatus } from '@/features/chat/verification'
import { linkCitations } from '@/features/chat/citations'
import { citableIds } from '@/features/chat/markdown'
import { useEvidencePanel } from '@/features/chat/composables/useEvidencePanel'
import MessageBadges from '@/features/chat/components/MessageBadges.vue'
import BotAnswer from '@/features/chat/components/BotAnswer.vue'

const done = { traceId: 'trace_abcdef12', text: 'a', streaming: false }
const verifiedGrounding = { verified: true, claim_count: 3, supported_claim_count: 3, evidence: [] }

describe('verificationStatus never overstates', () => {
  it('is verified only when claim verification ran and passed', () => {
    expect(verificationStatus({ ...done, grounding: verifiedGrounding }).key).toBe('verified')
  })
  it.each([
    ['no verification at all', { ...done }],
    ['streamed (provisional)', { ...done, provisional: true, claimVerified: false }],
    ['grounding missing after a timeout', { ...done, provisional: true, grounding: null }],
  ])('is unverified when %s', (_n, msg) => {
    expect(verificationStatus(msg).key).toBe('unverified')
  })
  it('is partial when verification ran but some claims failed', () => {
    expect(verificationStatus({ ...done, grounding: { verified: false } }).key).toBe('partial')
  })
  it('is partial when a verified answer covers only part of the question', () => {
    expect(verificationStatus({ ...done, grounding: verifiedGrounding, manifest: { status: 'partially_grounded' } }).key).toBe('partial')
  })
  it('names conflicting sources', () => {
    expect(verificationStatus({ ...done, manifest: { status: 'conflicting_evidence' }, grounding: verifiedGrounding }).key).toBe('conflicting')
  })
  it.each(['low_retrieval_relevance', 'insufficient_evidence'])('treats %s as insufficient evidence', (r) => {
    expect(verificationStatus({ ...done, noAnswer: true, noAnswerReason: r }).key).toBe('insufficient')
  })
  it('distinguishes a withheld draft from insufficient evidence', () => {
    expect(verificationStatus({ ...done, noAnswer: true, noAnswerReason: 'unverified_claims' }).key).toBe('withheld')
  })
  it('is a draft while streaming and a stored summary for a summary route', () => {
    expect(verificationStatus({ ...done, streaming: true }).key).toBe('streaming')
    expect(verificationStatus({ ...done, route: 'summary:book' }).key).toBe('summary')
  })
})

describe('server-provided status', () => {
  it('is authoritative over local inference', () => {
    const msg = { ...done, grounding: verifiedGrounding, answerRecord: { verification: { status: 'partial', reason: 'insufficient_evidence' } } }
    expect(verificationStatus(msg).key).toBe('partial')
    expect(verificationStatus(msg).blurb).toContain('insufficient evidence')
  })
  it('ignores an unknown status and falls back', () => {
    expect(verificationStatus({ ...done, answerRecord: { verification: { status: 'bogus' } } }).key).toBe('unverified')
  })
})

describe('answerNotices', () => {
  it('flags a draft while streaming', () => {
    expect(answerNotices({ ...done, streaming: true }).map((n) => n.key)).toEqual(['draft'])
  })
  it('says plainly when an answer hit its length limit', () => {
    const keys = answerNotices({ ...done, provisional: true, answerBudget: { answer_truncated: true } }).map((n) => n.key)
    expect(keys).toContain('truncated')
  })
  it('says when passages were left out or the answer was shortened to fit', () => {
    const keys = answerNotices({ ...done, grounding: verifiedGrounding, answerBudget: { answer_budget_reduced: true, evidence_blocks_dropped: 2 } }).map((n) => n.key)
    expect(keys).toEqual(expect.arrayContaining(['shortened', 'trimmed']))
  })
  it('says when ranking or semantic search fell back', () => {
    const keys = answerNotices({ ...done, grounding: verifiedGrounding, degraded: ['rerank_timeout', 'vector_timeout', 'embedding_timeout'] }).map((n) => n.key)
    expect(keys).toEqual(expect.arrayContaining(['degraded-rerank', 'degraded-vector']))
    expect(keys.filter((k) => k === 'degraded-vector')).toHaveLength(1)
  })
  it('has nothing to add for a clean, verified answer', () => {
    expect(answerNotices({ ...done, grounding: verifiedGrounding, answerBudget: { evidence_blocks_dropped: 0 } })).toEqual([])
  })
})

describe('numeric [1] citations (default path, no claim verification)', () => {
  const sources = [
    { document_id: 'doc_abc123', document_name: 'mlops.pdf', page_number: 35, page_end: 38, snippet: 'MLOps is ...' },
    { document_id: 'doc_abc123', document_name: 'mlops.pdf', page_number: 2, snippet: 'Cover' },
  ]
  it('links only markers that name a real source position', () => {
    const msg = { text: 'Defined here [1] and [2], but not [7].', sources }
    const html = linkCitations(DOMPurify.sanitize(marked.parse(msg.text)), citableIds(msg))
    const host = document.createElement('div'); host.innerHTML = html
    expect([...host.querySelectorAll('button.citation-ref')].map((b) => b.dataset.evidenceId)).toEqual(['1', '2'])
    expect(host.textContent).toContain('[7]')
  })
  it('opens the cited source with its document name and page range', () => {
    const { activeEvidence, onCitationClick } = useEvidencePanel()
    const target = document.createElement('button'); target.dataset.evidenceId = '1'
    onCitationClick({ target }, { id: 'm1', grounding: null, sources })
    expect(activeEvidence.value.documentName).toBe('mlops.pdf')
    expect(activeEvidence.value.pageLabel).toBe('pp35–38')
    expect(activeEvidence.value.text).toBe('MLOps is ...')
  })
  it('ignores a marker beyond the sources', () => {
    const { activeEvidence, onCitationClick } = useEvidencePanel()
    const target = document.createElement('button'); target.dataset.evidenceId = '9'
    onCitationClick({ target }, { id: 'm1', grounding: null, sources })
    expect(activeEvidence.value).toBeNull()
  })
})

describe('card', () => {
  it('shows a status badge instead of a bare "Allowed"', () => {
    const w = mount(MessageBadges, { props: { msg: { ...done } } })
    expect(w.text()).not.toContain('Allowed')
    expect(w.text()).toContain('Not claim-verified')
  })
  it('shows the provisional and truncation notices under the answer', () => {
    const w = mount(BotAnswer, {
      props: { msg: { ...done, id: 'm1', text: 'cut off', provisional: true, answerBudget: { answer_truncated: true }, sources: [] } },
      global: { stubs: { MetricsPanel: true, RestyleRow: true, EvidencePanel: true, SourceList: true, FollowupList: true } },
    })
    expect(w.find('[data-test=notice-truncated]').exists()).toBe(true)
    expect(w.find('[data-test=notice-provisional]').exists()).toBe(true)
  })
})

describe('passage ranking: completed versus each kind of fallback', () => {
  it('words each fallback differently and never shows internals', () => {
    const text = (code) => degradedNotes({ degraded: [code] })[0]?.text
    expect(text('rerank_timeout')).toMatch(/timed out/)
    expect(text('rerank_queue_full')).toMatch(/busy/)
    expect(text('rerank_breaker_open')).toMatch(/unavailable/)
    expect(text('rerank_cancelled')).toMatch(/cancelled/)
    expect(text('rerank_error')).toMatch(/unavailable/)
    expect(text('score_count_mismatch')).toMatch(/unusable/)
    for (const code of ['rerank_timeout', 'rerank_error', 'vector_timeout']) {
      expect(text(code)).not.toMatch(/Error|exception|http|endpoint|llm|gemma|\d+ ?ms/i)
    }
  })
  it('an unknown rerank_* code still produces an honest generic line', () => {
    expect(degradedNotes({ degraded: ['rerank_something_new'] })[0].text).toMatch(/retrieval order/)
  })
  it('two codes that read the same show once', () => {
    expect(degradedNotes({ degraded: ['vector_timeout', 'embedding_timeout', 'vector_error'] })).toHaveLength(1)
    expect(degradedNotes({ degraded: ['rerank_timeout', 'vector_timeout'] })).toHaveLength(2)
  })
  it('reports how ranking ended for the Details tab, and nothing when it was off', () => {
    expect(rerankStatus({ rerank: { outcome: 'completed', fallback_used: false } })).toMatchObject({ label: 'Ranked by relevance', fallback: false })
    expect(rerankStatus({ rerank: { outcome: 'timed_out', fallback_used: true } })).toMatchObject({ fallback: true })
    expect(rerankStatus({ rerank: { outcome: 'skipped_overloaded', fallback_used: true } }).label).toMatch(/busy/)
    expect(rerankStatus({ rerank: null })).toBeNull()
    expect(rerankStatus({})).toBeNull()
  })
  it('a degraded answer is never shown as verified-clean: the notice sits beside the status, once', () => {
    const msg = { traceId: 't', text: 'a', streaming: false, grounding: verifiedGrounding, degraded: ['rerank_timeout'] }
    const keys = answerNotices(msg).map((n) => n.key)
    expect(keys.filter((k) => k.startsWith('degraded-'))).toEqual(['degraded-rerank'])
    expect(verificationStatus(msg).key).toBe('verified')       // the claims were verified; the notice qualifies the ranking only
  })
})
