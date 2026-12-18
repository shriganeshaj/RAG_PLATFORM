export function fmt(val) {
  return val != null ? val.toFixed(0) + 'ms' : '—'
}

export function metricsDisplay(m) {
  const pct   = v => Math.round((v ?? 0) * 100)
  const color = v => v >= 0.75 ? 'var(--color-allow)' : v >= 0.5 ? 'var(--color-warn)' : 'var(--color-block)'
  return [
    { label: 'Context Precision', pct: pct(m.context_precision), color: color(m.context_precision) },
    { label: 'Context Recall',    pct: pct(m.context_recall),    color: color(m.context_recall) },
    { label: 'Faithfulness',      pct: pct(m.faithfulness),      color: color(m.faithfulness) },
    { label: 'Answer Relevance',  pct: pct(m.answer_relevance),  color: color(m.answer_relevance) },
    { label: 'Hit Rate',          pct: pct(m.hit_rate),          color: color(m.hit_rate) },
    { label: 'MRR',               pct: pct(m.mrr),               color: color(m.mrr) },
    { label: 'NDCG',              pct: pct(m.ndcg),              color: color(m.ndcg) },
  ]
}

export function latencyLabel(key) {
  const map = { retrieval_ms: 'Retrieval', generation_ms: 'Generation', evaluation_ms: 'Evaluation' }
  return map[key] || key
}

/** "1.82s" from 1820, "480ms" from 480, an em dash when there is no value. */
export function formatDuration(ms) {
  if (ms == null || Number.isNaN(ms)) return '—'
  if (ms >= 1000) return `${(ms / 1000).toFixed(2)}s`
  return `${Math.round(ms)}ms`
}

/**
 * How latency moved between two windows. Lower is better, so a drop is "better".
 * Null when either window is missing or there is nothing to compare against.
 */
export function latencyDelta(recent, previous) {
  if (recent == null || previous == null || previous <= 0) return null
  const change = ((recent - previous) / previous) * 100
  const pct = Math.round(Math.abs(change))
  return { pct, down: change <= 0, better: change <= 0 }
}

/** A 0-1 score as the two-decimal figure the evidence list shows ("0.92"). */
export function scoreLabel(value) {
  return value == null || Number.isNaN(value) ? '—' : Number(value).toFixed(2)
}

/** Which colour family a 0-1 score belongs to: strong, fair or weak. */
export function scoreTone(value) {
  if (value == null) return 'none'
  return value >= 0.7 ? 'high' : value >= 0.4 ? 'mid' : 'low'
}
