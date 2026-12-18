import api from '@/api/client'

// Detect a whole-document/collection summarization request so it routes to the
// summarize path instead of top-k retrieval (which can't summarize).
export function isSummaryRequest(text) {
  const q = (text || '').trim().toLowerCase()
  if (!q) return false
  if (/\b(summari[sz]e|summari[sz]ation|summary|tl;?dr|overview|key points|main points|gist)\b/.test(q)) return true
  if (/what('?s| is| are)?\s+(this|the)\s+(document|doc|file|pdf|collection)\s+about/.test(q)) return true
  return false
}

// ── Summarization (async) ───────────────────────────────────────────────────
// A whole-document summary is 10-20 minutes of LLM calls on a large book, which
// no browser will hold a connection open for — the synchronous call returned
// net::ERR_EMPTY_RESPONSE. So we start it, then poll the trace for the finished
// summary. Live per-stage progress shows in the global progress panel.
const SUMMARY_POLL_MS = 3000
const SUMMARY_TIMEOUT_MS = 45 * 60 * 1000

export async function runSummary(collectionId, documentId) {
  const started = await api.summarizeDocument({
    collection_id: collectionId,
    document_id: documentId,
    mode: 'async',
  })
  const deadline = Date.now() + SUMMARY_TIMEOUT_MS

  while (Date.now() < deadline) {
    await new Promise(r => setTimeout(r, SUMMARY_POLL_MS))
    let trace
    try {
      trace = await api.getTrace(started.trace_id)
    } catch {
      continue   // the trace only exists once the work finalizes
    }
    if (trace?.answer) {
      return {
        answer: trace.answer,
        blocked: Boolean(trace.blocked),
        trace_id: started.trace_id,
        sources: [],
        metrics: trace.metrics || null,
        latency_ms: {},
      }
    }
  }
  throw new Error('Summarization is taking unusually long — check the server logs.')
}
