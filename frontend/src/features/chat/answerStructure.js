// What the Answer panel shows about one resolved answer, derived from fields the
// server already sends: `grounding` (claim verification), `manifest` (which parts of
// the question the retrieved evidence supports), `citationCheck` and `latency`.
// Nothing here is estimated: a part the server did not report is simply absent, and
// the panel says "not checked" rather than implying a pass.
import { pageLabel } from '@/features/chat/sources'

const STATUS = {
  grounded: { label: 'Grounded', tone: 'good', blurb: 'Every part of the question is backed by the retrieved sources.' },
  partially_grounded: { label: 'Partially grounded', tone: 'warn', blurb: 'Part of the question is supported; the rest has no evidence in the sources.' },
  conflicting_evidence: { label: 'Sources conflict', tone: 'warn', blurb: 'The sources disagree with each other. The answer should say which says what.' },
  insufficient_evidence: { label: 'Insufficient evidence', tone: 'bad', blurb: 'The knowledge base does not hold enough to answer this question.' },
  unverified: { label: 'Could not verify', tone: 'bad', blurb: 'The draft answer failed claim verification, so it was withheld or trimmed.' },
}

// The reason a non-answer was returned, when the server sent no grounding status.
const REASON_TO_STATUS = {
  insufficient_evidence: 'insufficient_evidence',
  low_retrieval_relevance: 'insufficient_evidence',
  unverified_claims: 'unverified',
}

const FACT = {
  supported: { label: 'Supported', tone: 'good' },
  partial: { label: 'Partly supported', tone: 'warn' },
  unsupported: { label: 'No evidence', tone: 'bad' },
  conflicting: { label: 'Conflicting', tone: 'warn' },
}

/** { key, label, tone, blurb, reason } or null when nothing was checked. */
export function answerStatus(msg) {
  if (!msg) return null
  const key = msg.grounding?.grounding_status
    || msg.manifest?.status
    || REASON_TO_STATUS[msg.noAnswerReason]
    || (msg.grounding ? (msg.grounding.verified ? 'grounded' : 'partially_grounded') : null)
  const def = STATUS[key]
  if (!def) return null
  return { key, ...def, reason: msg.grounding?.verdict_reason || '' }
}

/** One row per part of the question the evidence was checked against. */
export function coverageRows(msg) {
  const facts = msg?.manifest?.facts || []
  return facts.map((f) => {
    const meta = FACT[f.status] || { label: f.status, tone: 'neutral' }
    return {
      id: f.fact_id,
      text: f.label || f.text,
      status: f.status,
      label: meta.label,
      tone: meta.tone,
      cites: f.evidence_ids || [],
      versions: Object.entries(f.conflict_values || {}).map(([doc, values]) => ({ doc, values })),
      reason: f.reason || '',
      // False = the final answer never spoke to this part (set after generation).
      unaddressed: f.addressed === false,
    }
  })
}

/** Claim-level numbers; null when claim verification did not run for this answer. */
export function claimSummary(msg) {
  const g = msg?.grounding
  if (!g || !g.claim_count) return null
  return {
    total: g.claim_count,
    supported: g.supported_claim_count,
    unsupported: g.unsupported_claim_count,
    contradicted: g.contradicted_claim_count,
    rate: g.claim_support_rate != null ? Math.round(g.claim_support_rate * 100) : null,
    removed: g.removed_unsupported || [],
    repairs: g.repair_attempts || 0,
  }
}

/** Citation-marker validation counts; null when the server reported none. */
export function citationSummary(msg) {
  const c = msg?.citationCheck
  const removed = c?.removed ?? msg?.grounding?.invalid_citations_removed ?? 0
  const reassigned = c?.reassigned ?? msg?.grounding?.citations_reassigned ?? 0
  if (!c && !removed && !reassigned) return null
  return { markers: c?.markers ?? null, removed, reassigned }
}

/** The passages the text actually cites ([E1] ...), with where each one sits. */
export function citedEvidence(msg) {
  const evidence = msg?.grounding?.evidence || []
  if (!evidence.length) return []
  const used = new Set([...(msg.text || '').matchAll(/\[(E\d+)\]/g)].map((m) => m[1]))
  return evidence
    .filter((e) => used.has(e.evidence_id))
    .map((e) => ({
      id: e.evidence_id,
      name: e.document_name || `doc·${String(e.document_id).slice(-6)}`,
      where: pageLabel(e),
    }))
}

/** Stage timings under the answer, in pipeline order, skipping any not measured. */
export function latencyChips(latency) {
  const labels = {
    retrieval_ms: 'Retrieval', rerank_ms: 'Rerank', generation_ms: 'Generation',
    claim_verification_ms: 'Verification', evaluation_ms: 'Evaluation',
  }
  const out = []
  for (const [key, label] of Object.entries(labels)) {
    const v = latency?.[key]
    if (typeof v === 'number' && Number.isFinite(v)) out.push({ key, label, ms: v })
  }
  return out
}
