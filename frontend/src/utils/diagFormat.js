/** Pure presentation helpers for the pipeline-diagnostics screens (unit-tested). */
import { fmtMs } from '@/utils/adminFormat'

const DASH = '—'

/** Tag tone for a stage / trace status. `degraded` is never shown as a success. */
export function statusTone(status) {
  return { success: 'good', skipped: 'neutral', degraded: 'warn', cancelled: 'warn', failed: 'bad' }[status] || 'neutral'
}

export function severityTone(severity) {
  return { critical: 'bad', high: 'bad', medium: 'warn', low: 'accent', info: 'neutral' }[severity] || 'neutral'
}

const SEVERITY_ORDER = ['critical', 'high', 'medium', 'low', 'info']
export function sortFindings(findings) {
  return [...(findings || [])].sort((a, b) => SEVERITY_ORDER.indexOf(a.severity) - SEVERITY_ORDER.indexOf(b.severity))
}

/** 0.0312 -> "3.1%"; null stays a dash (not measured is not zero). */
export function fmtRate(value, digits = 1) {
  if (value === null || value === undefined || Number.isNaN(value)) return DASH
  return `${(Number(value) * 100).toFixed(digits)}%`
}

export function stageLabel(stage) {
  return String(stage || '').replace(/_/g, ' ')
}

/** "p50 120 ms · p95 480 ms" or a dash when there were no samples. */
export function fmtSpread(s) {
  if (!s || !s.n) return DASH
  return `${fmtMs(s.p50)} / ${fmtMs(s.p95)}`
}

/** A change vs a baseline as "x1.8" and the absolute step, or a dash. */
export function fmtRatio(ratio) {
  if (ratio === null || ratio === undefined || Number.isNaN(ratio)) return DASH
  return `×${Number(ratio).toFixed(2)}`
}

/**
 * Waterfall geometry for a trace: each top-level stage's offset and width as a percentage of the
 * trace's measured span. Sub-stages (timestamps placed inside their parent, see ts_basis) are excluded
 * from the bars: their start/end are approximate by definition and would imply precision that is not there.
 */
export function waterfall(stages) {
  const timed = (stages || []).filter((s) => !s.parent && s.start_ts != null && s.end_ts != null && s.end_ts >= s.start_ts)
  if (!timed.length) return []
  const t0 = Math.min(...timed.map((s) => s.start_ts))
  const t1 = Math.max(...timed.map((s) => s.end_ts))
  const span = Math.max(t1 - t0, 1e-9)
  return timed.map((s) => ({
    stage: s.stage,
    label: s.label,
    status: s.status,
    left: ((s.start_ts - t0) / span) * 100,
    width: Math.max(((s.end_ts - s.start_ts) / span) * 100, 0.6),
    duration_ms: s.duration_ms,
  }))
}

/** Which of the fifteen required stages were not observed (for the coverage banner). */
export function uncoveredStages(coverage) {
  return (coverage?.stages || []).filter((s) => s.required && !s.observed_traces).map((s) => s.label)
}
