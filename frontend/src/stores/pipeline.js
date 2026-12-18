/**
 * Live RAG pipeline tracker — a global store, so the sidebar can show "what's
 * happening right now" for the one request currently in flight, regardless of
 * which view is mounted.
 *
 * Fed by two sources that together cover the whole pipeline:
 *   1. The `/api/chat/stream` SSE connection — `plan`/`stage` frames drive
 *      every stage up through "generation" in real time (see client.js's
 *      streamChat doc comment and backend/app/api/chat.py's _stream_pipeline
 *      docstring for the wire contract).
 *   2. Trace polling — "evaluation" and "mcp_gate" run in a background task
 *      AFTER the stream closes, so nothing on the SSE connection can report
 *      them; the chat session's metrics poller (which already polls
 *      GET /api/traces/{trace_id} for every message) calls
 *      completeBackgroundStages() once a poll returns populated metrics.
 */
import { defineStore } from 'pinia'
import { ref } from 'vue'

// Canonical display order/labels. A run's actual `stages` list (from the
// `plan` SSE frame) is always a subset/reordering-free slice of this, since
// the backend emits them in this same order.
const STAGE_LABELS = {
  spellcheck: 'Spell-check',
  rewrite: 'Rewrite query',
  retrieval: 'Retrieval',
  rerank: 'Rerank',
  generation: 'Generation',
  evaluation: 'Evaluation',
  mcp_gate: 'MCP Gate',
}

const isUnfinished = (stage) => stage.status === 'pending' || stage.status === 'running'

export const usePipelineStore = defineStore('pipeline', () => {
  const active = ref(false)       // true from the moment a query is sent until it fully settles
  const traceId = ref(null)
  const stages = ref([])          // [{ key, label, status: 'pending'|'running'|'done'|'error'|'stopped' }]
  const answerReadyAt = ref(null) // ms timestamp: the answer finished streaming (evaluation + gate still to come)

  /** Call when a new query is about to be sent — clears any previous run's state. */
  function reset() {
    active.value = true
    traceId.value = null
    stages.value = []
    answerReadyAt.value = null
  }

  function setTraceId(id) {
    traceId.value = id
  }

  /** From the `plan` SSE frame: lay out every stage this run will go through. */
  function setPlan(stageKeys) {
    stages.value = (stageKeys || []).map((key) => ({
      key, label: STAGE_LABELS[key] || key, status: 'pending',
    }))
  }

  /** From a `stage` SSE frame: advance one stage's status. */
  function setStageStatus(key, status) {
    const stage = stages.value.find((s) => s.key === key)
    if (stage) stage.status = status
    if (key === 'generation' && status === 'done' && !answerReadyAt.value) answerReadyAt.value = Date.now()
  }

  /**
   * Called once trace polling confirms the background evaluation+gate task has
   * finished (trace.metrics populated) — the only signal available for these
   * two stages, since they run after the SSE connection has already closed.
   */
  function completeBackgroundStages() {
    setStageStatus('evaluation', 'done')
    setStageStatus('mcp_gate', 'done')
    active.value = false
  }

  /**
   * The user stopped the run. Work that had not finished is marked stopped, which
   * is deliberately not the failure state: nothing went wrong.
   */
  function stop() {
    for (const stage of stages.value) if (isUnfinished(stage)) stage.status = 'stopped'
    active.value = false
  }

  /**
   * The stream ended (error or dropped connection) before every stage reported
   * in. Whatever was still pending/running didn't get a terminal status from
   * the backend, so mark it failed here rather than leave the tracker spinning
   * forever on a connection that's already gone.
   */
  function failRemaining() {
    for (const stage of stages.value) if (isUnfinished(stage)) stage.status = 'error'
    active.value = false
  }

  return {
    active, traceId, stages, answerReadyAt,
    reset, setTraceId, setPlan, setStageStatus, completeBackgroundStages, stop, failRemaining,
  }
})
