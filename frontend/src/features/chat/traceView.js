// Turning a trace (and the message it belongs to) into what the workspace shows: the stage
// timings in the "Latest trace" bar, a status word, and the citation-alignment figure.
// Pure functions, so they can be tested without a component.

import { spanMs } from '@/utils/trace'

export { spanMs }

const QUERY_SPANS = ['query_classification', 'spellcheck', 'rewrite', 'retrieval_planning']

const STRATEGY_LABELS = {
  hybrid_rrf: 'Hybrid retrieval',
  hybrid_weighted: 'Hybrid (weighted)',
  dense: 'Dense retrieval',
  sparse: 'Keyword (BM25)',
}

function titleCase(text) {
  return String(text || '').replace(/[_-]+/g, ' ').replace(/^\p{L}/u, (c) => c.toUpperCase())
}

/** "google/gemma-4-E4B-it" -> "gemma-4-E4B-it": the part after the last slash. */
export function shortModel(name) {
  const raw = String(name || '').trim()
  return raw ? raw.split('/').pop() : ''
}

/**
 * The pipeline as five stages with their durations and a short descriptor each. A stage is
 * left out when the trace has no span for it (a stored-summary answer never retrieves).
 */
export function buildStages(trace) {
  if (!trace || !trace.spans) return []
  const spans = trace.spans
  const stages = []

  const queryMs = QUERY_SPANS.map((k) => spanMs(spans[k])).filter((v) => v != null)
  if (queryMs.length) {
    const cls = spans.query_classification?.data?.query_class
    stages.push({
      key: 'query', label: 'Query', ms: queryMs.reduce((a, b) => a + b, 0),
      detail: cls ? titleCase(cls) : 'Understand',
    })
  }

  if (spans.retrieval) {
    const strategy = spans.retrieval.data?.strategy
    stages.push({
      key: 'retrieval', label: 'Retrieval', ms: spanMs(spans.retrieval),
      detail: STRATEGY_LABELS[strategy] || (strategy ? titleCase(strategy) : 'Retrieval'),
    })
  }

  if (spans.rerank) {
    const d = spans.rerank.data || {}
    const detail = Number.isFinite(d.final_count) && Number.isFinite(d.candidates_in)
      ? `${d.final_count} of ${d.candidates_in} kept` : 'LLM reranker'
    stages.push({ key: 'rerank', label: 'Rerank', ms: spanMs(spans.rerank), detail })
  }

  if (spans.generation) {
    stages.push({
      key: 'generation', label: 'Generation', ms: spanMs(spans.generation),
      detail: shortModel(trace.versions?.generator_model) || 'Answer',
    })
  }

  if (spans.evaluation) {
    stages.push({ key: 'evaluation', label: 'Evaluation', ms: spanMs(spans.evaluation), detail: 'Judge + gate' })
  }
  return stages
}

export function totalMs(stages) {
  return stages.reduce((sum, s) => sum + (s.ms || 0), 0)
}

/** A status word and its colour family for the latest answer. */
export function runStatus(msg, trace) {
  if (!msg) return { label: '', tone: 'none' }
  const blocked = trace?.blocked ?? msg.blocked
  if (blocked) return { label: 'Blocked', tone: 'block' }
  if (msg.noAnswer) return { label: 'No answer', tone: 'warn' }
  if (msg.metrics || trace?.metrics) return { label: 'Success', tone: 'allow' }
  if (msg.streaming || msg.loading) return { label: 'Generating', tone: 'info' }
  return { label: 'Evaluating', tone: 'info' }
}

/** "#8f3a1c7e" from "trace_a1b2c3d48f3a1c7e": the last eight characters of the id. */
export function shortTraceId(id) {
  const raw = String(id || '').replace(/^trace_/, '')
  return raw ? `#${raw.slice(-8)}` : ''
}

/** "Today, 10:24:18 AM", "Yesterday, 4:02:11 PM", or "12 Oct, 9:15:00 AM". */
export function formatWhen(epochSeconds, now = new Date()) {
  if (!epochSeconds) return ''
  const d = new Date(epochSeconds * 1000)
  if (Number.isNaN(d.getTime())) return ''
  const time = d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit', second: '2-digit' })
  const startOfDay = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime()
  const days = Math.round((startOfDay(now) - startOfDay(d)) / 86400000)
  if (days === 0) return `Today, ${time}`
  if (days === 1) return `Yesterday, ${time}`
  return `${d.toLocaleDateString(undefined, { day: 'numeric', month: 'short' })}, ${time}`
}

/**
 * Share of the answer's citations that survived validation (0-1), or null when the answer
 * had none to check. Taken from the claim-verification path when it ran, else from the
 * citation report the stream's `done` event carries.
 */
export function citationAlignment(msg) {
  const checks = msg?.grounding?.citation_checks
  if (Array.isArray(checks) && checks.length) {
    const kept = checks.filter((c) => c.action === 'kept' || c.action === 'reassigned').length
    return kept / checks.length
  }
  const cc = msg?.citationCheck
  if (cc && cc.markers > 0) return Math.max(0, (cc.markers - (cc.removed || 0)) / cc.markers)
  return null
}

/** The five figures in the bar under the workspace, each 0-1 or null. */
export function barMetrics(msg, trace) {
  const m = msg?.metrics || trace?.metrics || null
  return [
    { key: 'faithfulness', label: 'Faithfulness', value: m ? m.faithfulness : null },
    { key: 'context_precision', label: 'Context Precision', value: m ? m.context_precision : null },
    { key: 'context_recall', label: 'Context Recall', value: m ? m.context_recall : null },
    { key: 'answer_relevance', label: 'Answer Relevance', value: m ? m.answer_relevance : null },
    { key: 'citation_alignment', label: 'Citation Alignment', value: citationAlignment(msg) },
  ]
}
