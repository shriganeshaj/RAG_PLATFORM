// ── Grounding (claim verification) ──────────────────────────────────────────
const FAILURE_REASON_LABELS = {
  no_relevant_evidence: 'no relevant evidence was retrieved',
  insufficient_evidence: 'some claims lack supporting evidence',
  contradictory_evidence: 'the evidence contains conflicting information',
  claim_verification_failed: 'claim verification could not complete',
}

export function groundingTitle(grounding) {
  if (!grounding.claim_count) return 'No checkable factual claims in this answer.'
  const rate = grounding.claim_support_rate != null ? Math.round(grounding.claim_support_rate * 100) : null
  const parts = [`${grounding.supported_claim_count} of ${grounding.claim_count} claims supported by evidence${rate != null ? ` (${rate}%)` : ''}.`]
  if (grounding.contradicted_claim_count) parts.push(`${grounding.contradicted_claim_count} contradicted.`)
  if (grounding.repair_attempts) parts.push(`Repaired ${grounding.repair_attempts} time(s).`)
  if (grounding.failure_reason) parts.push(FAILURE_REASON_LABELS[grounding.failure_reason] || grounding.failure_reason)
  return parts.join(' ')
}

export function supportBadgeClass(supportType) {
  if (supportType === 'contradicted') return 'badge-critical'
  if (supportType === 'unsupported' || supportType === 'ambiguous') return 'badge-warning'
  return 'badge-nominal'
}

export function formatOperands(operands) {
  if (!operands) return ''
  return Object.entries(operands).map(([k, v]) => `${k}=${v}`).join(', ')
}

// ── Confidence indicator ────────────────────────────────────────────────────
// One at-a-glance read built from the strongest signal available, in order:
// claim-level support rate (grounded mode) → judged faithfulness (arrives after
// the background evaluation) → best retrieval relevance (available immediately).
export function confidenceInfo(msg) {
  if (msg.noAnswer || msg.isSummary || msg.blocked) return null
  let v = null
  let basis = ''
  if (msg.grounding?.claim_support_rate != null) {
    v = msg.grounding.claim_support_rate; basis = 'claims supported by evidence'
  } else if (msg.metrics?.faithfulness != null) {
    v = msg.metrics.faithfulness; basis = 'faithfulness to retrieved context'
  } else if (msg.topRelevance != null) {
    v = msg.topRelevance; basis = 'relevance of the best retrieved passage'
  }
  if (v == null) return null
  const level = v >= 0.8 ? 'high' : v >= 0.5 ? 'medium' : 'low'
  return {
    level, pct: Math.round(v * 100),
    label: level[0].toUpperCase() + level.slice(1),
    title: `Based on ${basis}.`,
  }
}
