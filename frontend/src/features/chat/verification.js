// One answer, one explicit verification status.
//
// The card used to show "Allowed" (the statistical quality gate) as the default state of every answer,
// which reads as "verified" to a reader. This module is the single place that decides what a reader is
// told, and it is conservative on purpose: an answer is only ever `verified` when claim verification
// actually ran and passed. Skipped, timed-out, failed or absent verification is `unverified`.
//
//   verified     claim verification ran and every claim is supported
//   partial      verification ran: some claims are unsupported, or only part of the question has evidence
//   conflicting  the sources disagree with each other
//   insufficient the knowledge base does not hold enough evidence; nothing (or only a refusal) was written
//   withheld     a draft was written but failed verification, so it was not shipped
//   summary      answered from a stored summary (no per-claim verification)
//   streaming    still being written
//   unverified   shown as it was written; its claims were not individually checked

export const STATUS_TEXT = {
  verified: { label: 'Verified', tone: 'ok', blurb: 'Every claim was checked against the cited sources.' },
  partial: { label: 'Partially supported', tone: 'warn', blurb: 'Some claims, or some parts of the question, are not backed by the sources.' },
  conflicting: { label: 'Sources disagree', tone: 'warn', blurb: 'The retrieved sources contradict each other; the answer says so rather than picking one.' },
  insufficient: { label: 'Not enough evidence', tone: 'warn', blurb: 'The knowledge base does not contain enough to answer this.' },
  withheld: { label: "Couldn't verify answer", tone: 'warn', blurb: 'A draft was written but failed claim verification, so it was withheld.' },
  summary: { label: 'Stored summary', tone: 'info', blurb: 'Answered from a stored summary; claims were not re-verified.' },
  streaming: { label: 'Draft in progress', tone: 'info', blurb: 'Checks run once the answer is complete.' },
  unverified: { label: 'Not claim-verified', tone: 'info', blurb: 'Shown as it was written: its claims were not individually verified against the sources.' },
}

const INSUFFICIENT_REASONS = new Set(['low_retrieval_relevance', 'insufficient_evidence'])

/** @returns {{key: string, label: string, tone: string, blurb: string}} */
export function verificationStatus(msg) {
  const make = (key) => ({ key, ...STATUS_TEXT[key] })
  if (!msg) return make('unverified')
  if (msg.streaming) return make('streaming')
  // The server computes the status from the verification it actually ran (answer_record.verification);
  // it is authoritative. The derivation below only serves servers that predate that field.
  const served = msg.answerRecord?.verification
  if (served && STATUS_TEXT[served.status]) {
    return { ...make(served.status), blurb: served.reason ? `${STATUS_TEXT[served.status].blurb} (${served.reason.replace(/_/g, ' ')})` : STATUS_TEXT[served.status].blurb }
  }
  if (msg.route) return make('summary')
  const reason = msg.noAnswerReason
  if (reason === 'unverified_claims') return make('withheld')
  if (INSUFFICIENT_REASONS.has(reason) || (msg.noAnswer && !reason)) return make('insufficient')
  const manifest = msg.manifest?.status
  if (manifest === 'conflicting_evidence') return make('conflicting')
  if (manifest === 'insufficient_evidence') return make('insufficient')
  const g = msg.grounding
  if (g) {
    if (g.verified === true && manifest !== 'partially_grounded') return make('verified')
    return make('partial')
  }
  // No grounding object: verification did not run (or its result never arrived). Never "verified".
  if (manifest === 'partially_grounded') return { ...make('partial'), blurb: STATUS_TEXT.partial.blurb + ' Claims were not individually verified.' }
  return make('unverified')
}

// What a reader is told when a stage fell back. One line per KIND, never the exception or the endpoint.
// Codes come from the backend (retrieval fallbacks and RerankStats.fallbacks).
const DEGRADED_TEXT = {
  rerank_timeout: 'Passage ranking timed out, so the passages are in retrieval order and the best ones may not have been chosen.',
  rerank_deadline: 'Passage ranking timed out, so the passages are in retrieval order and the best ones may not have been chosen.',
  rerank_queue_full: 'The ranking service was busy, so the passages are in retrieval order.',
  rerank_breaker_open: 'The ranking service was unavailable, so the passages are in retrieval order.',
  rerank_cancelled: 'Passage ranking was cancelled, so the passages are in retrieval order.',
  rerank_error: 'Passage ranking was unavailable, so the passages are in retrieval order.',
  score_count_mismatch: 'Passage ranking returned an unusable result, so the passages are in retrieval order.',
  vector_timeout: 'Semantic search was unavailable for this question; the answer used keyword search only.',
  vector_error: 'Semantic search was unavailable for this question; the answer used keyword search only.',
  embedding_timeout: 'Semantic search was unavailable for this question; the answer used keyword search only.',
  embedding_error: 'Semantic search was unavailable for this question; the answer used keyword search only.',
  bm25_timeout: 'Keyword search was unavailable for this question; the answer used semantic search only.',
  bm25_error: 'Keyword search was unavailable for this question; the answer used semantic search only.',
}
// An unknown rerank_* / vector_* code still gets an honest generic line rather than silence.
const DEGRADED_FALLBACK = {
  rerank: 'Passage ranking was unavailable, so the passages are in retrieval order.',
  vector: 'Semantic search was unavailable for this question; the answer used keyword search only.',
  embedding: 'Semantic search was unavailable for this question; the answer used keyword search only.',
  bm25: 'Keyword search was unavailable for this question; the answer used semantic search only.',
}

/** Plain-language notes for stages that fell back (deduplicated by wording, so two codes that read the same show once). */
export function degradedNotes(msg) {
  const seen = new Set()
  const out = []
  for (const code of msg?.degraded || []) {
    const c = String(code)
    const text = DEGRADED_TEXT[c] || DEGRADED_FALLBACK[c.split('_')[0]]
    if (text && !seen.has(text)) {
      seen.add(text)
      out.push({ key: `degraded-${c.split('_')[0]}`, tone: 'warn', text })
    }
  }
  return out
}

const RERANK_LABEL = {
  completed: 'Ranked by relevance',
  skipped: 'Not needed',
  timed_out: 'Retrieval order (ranking timed out)',
  cancelled: 'Retrieval order (ranking cancelled)',
  skipped_overloaded: 'Retrieval order (ranking service busy)',
  provider_error: 'Retrieval order (ranking unavailable)',
}

/** One Details-tab line for how passage ranking ended, or null when it was off / not reported. */
export function rerankStatus(msg) {
  const r = msg?.rerank
  if (!r || !r.outcome) return null
  return { label: RERANK_LABEL[r.outcome] || 'Retrieval order', fallback: Boolean(r.fallback_used), outcome: r.outcome }
}

/** Notices that belong directly under the answer text (empty list when there is nothing to say). */
export function answerNotices(msg) {
  const notices = []
  if (!msg || msg.isSummary) return notices
  if (msg.streaming) {
    notices.push({ key: 'draft', tone: 'info', text: 'Draft — the answer is being written and has not been checked yet.' })
    return notices
  }
  const budget = msg.answerBudget
  if (budget?.answer_truncated) {
    notices.push({
      key: 'truncated', tone: 'warn',
      text: 'This answer reached its length limit and may end mid-sentence. Ask for a "detailed" answer or a narrower question to get the rest.',
    })
  } else if (budget?.answer_budget_reduced) {
    notices.push({
      key: 'shortened', tone: 'info',
      text: "The answer was kept shorter than requested to fit the model's context window.",
    })
  }
  if (budget?.evidence_blocks_dropped > 0) {
    notices.push({
      key: 'trimmed', tone: 'info',
      text: `${budget.evidence_blocks_dropped} lower-priority passage(s) were left out to fit the model's context window.`,
    })
  }
  notices.push(...degradedNotes(msg))
  const status = verificationStatus(msg)
  if (status.key === 'unverified' && msg.provisional) {
    notices.push({ key: 'provisional', tone: 'info', text: status.blurb })
  } else if (status.key === 'partial' || status.key === 'conflicting') {
    notices.push({ key: status.key, tone: 'warn', text: status.blurb })
  }
  return notices
}
