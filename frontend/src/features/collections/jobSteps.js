// Turns the backend's raw progress record into the steps a person understands.
//
// The backend reports a free-form `stage` string plus `current`/`total` for that
// stage (see backend/app/services/progress.py). That is the right shape for a
// tracker but a poor one for a screen: nobody wants to read "indexing figures".
// This maps stages onto a short fixed list of steps, derives each step's state
// (done / active / pending / failed) and one overall percentage.
//
// Pure functions, no Vue: easy to test and shared by the upload dialog, the
// floating job panel and anything that comes later.

// `weight` is the share of the overall percentage a step is worth, roughly in
// proportion to where the time really goes (parse and embed dominate).
export const INGESTION_STEPS = [
  { key: 'upload',   label: 'Upload',   weight: 5,  stages: [] },
  { key: 'parse',    label: 'Parse',    weight: 25, stages: ['queued', 'parsing', 'cleaning', 'reusing matching upload'] },
  { key: 'chunk',    label: 'Chunk',    weight: 5,  stages: ['chunking'] },
  { key: 'embed',    label: 'Embed',    weight: 35, stages: ['embedding', 'indexing text & tables', 'copying nodes'] },
  { key: 'index',    label: 'Index',    weight: 10, stages: ['indexing', 'copying vectors'] },
  // Figures, the relationship graph and entities. The document is already
  // searchable before this step starts; it makes answers richer, not possible.
  { key: 'enrich',   label: 'Enrich',   weight: 20, stages: [
    'describing figures', 'indexing figures', 'writing figure indexes', 'linking',
    'linking entities', 'extracting entities',
  ] },
  { key: 'complete', label: 'Complete', weight: 0,  stages: [] },
]

export const SUMMARIZATION_STEPS = [
  { key: 'load',      label: 'Load',      weight: 5,  stages: ['queued', 'loading'] },
  { key: 'summarize', label: 'Summarize', weight: 75, stages: ['summarizing', 'summarizing sections', 'summarizing parts'] },
  { key: 'combine',   label: 'Combine',   weight: 20, stages: ['combining parts'], prefixes: ['combining'] },
  { key: 'complete',  label: 'Complete',  weight: 0,  stages: [] },
]

export const STEP_SETS = { ingestion: INGESTION_STEPS, summarization: SUMMARIZATION_STEPS }

export function stepsFor(kind) {
  return STEP_SETS[kind] || INGESTION_STEPS
}

function stepIndexForStage(steps, stage) {
  const s = String(stage || '').toLowerCase()
  const exact = steps.findIndex((st) => st.stages.includes(s))
  if (exact !== -1) return exact
  return steps.findIndex((st) => (st.prefixes || []).some((p) => s.startsWith(p)))
}

/**
 * @param job  one record from GET /api/progress (or null while only uploading)
 * @param opts { steps, uploading } — `uploading` is true while the HTTP upload
 *             itself is in flight (the backend knows nothing yet).
 * @returns { steps: [{key,label,state}], percent, activeLabel, finished, failed }
 */
export function describeJob(job, { steps = INGESTION_STEPS, uploading = false } = {}) {
  const completeIdx = steps.findIndex((s) => s.key === 'complete')
  const hasUpload = steps[0].key === 'upload'

  let activeIdx = hasUpload ? 0 : -1
  let finished = false
  let failed = false

  // A job the user stopped did not finish and did not fail: it is shown as
  // stopped at the step it reached, and counts as settled.
  const cancelled = !!job && job.status === 'cancelled'

  if (job) {
    failed = job.status === 'failed' || cancelled
    finished = job.status === 'done'
    if (finished) {
      activeIdx = completeIdx
    } else {
      const idx = stepIndexForStage(steps, job.stage)
      // A stage we have never heard of (a backend newer than this screen) must
      // not send the bar backwards: keep the last known position.
      activeIdx = idx !== -1 ? idx : Math.max(activeIdx, hasUpload ? 1 : 0)
    }
  } else if (!uploading && hasUpload) {
    activeIdx = 1
  }

  const states = steps.map((step, i) => {
    if (finished) return 'done'
    if (i < activeIdx) return 'done'
    if (i === activeIdx) return failed ? 'failed' : 'active'
    return 'pending'
  })

  // Overall percentage: finished steps in full, plus the current step's share
  // when the backend gave a count for it. Never claims 100% before it is done.
  const totalWeight = steps.reduce((n, s) => n + s.weight, 0) || 1
  let points = steps.reduce((n, s, i) => n + (states[i] === 'done' ? s.weight : 0), 0)
  if (!finished && activeIdx >= 0 && job && job.total > 0) {
    const within = Math.min(1, Math.max(0, job.current / job.total))
    points += steps[activeIdx].weight * within
  }
  let percent = finished ? 100 : Math.min(99, Math.round((100 * points) / totalWeight))
  if (failed) percent = Math.min(percent, 99)

  return {
    steps: steps.map((s, i) => ({ key: s.key, label: s.label, state: states[i] })),
    percent,
    activeLabel: activeIdx >= 0 ? steps[activeIdx].label : '',
    finished,
    failed,
    cancelled,
  }
}

/** "1m 20s" style, or "" when unknown. */
export function formatEta(seconds) {
  if (seconds == null || !isFinite(seconds) || seconds < 1) return ''
  const s = Math.round(seconds)
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  return m < 60 ? `${m}m ${s % 60}s` : `${Math.floor(m / 60)}h ${m % 60}m`
}

/** "12.4k" style token counts. */
export function formatTokens(n) {
  if (!n) return '0'
  return n >= 1000 ? `${(n / 1000).toFixed(n >= 10000 ? 0 : 1)}k` : String(n)
}
