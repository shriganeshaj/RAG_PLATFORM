import { authHeaders } from './session'
import { session } from './http'

// ── Streaming chat (SSE) ─────────────────────────────────────────────────────
// axios cannot progressively read a response body in the browser, so this uses
// the native fetch + ReadableStream API directly rather than going through the
// `http` instance in ./http. It uses the same cookie credentials, CSRF header
// helper and single-flight refresh as that instance, so a streaming request is
// authorized identically (a 401 before the stream starts is refreshed and
// retried once).
//
// `callbacks` — each optional, called as its named SSE event arrives:
//   onMeta({trace_id})
//   onPlan({stages})                                 — the stage names THIS request will run,
//     in order (e.g. ["spellcheck","retrieval","rerank","generation","evaluation","mcp_gate"] —
//     "spellcheck"/"rewrite"/"rerank" are absent when that feature is off for this request).
//     Sent once, right after onMeta.
//   onStage({stage, status})                          — status is "running"|"done"|"error",
//     one running+done (or running+error) pair per plan entry up through "generation".
//     "evaluation"/"mcp_gate" never get a frame here — see backend/app/api/chat.py's
//     _stream_pipeline docstring for why; callers track those via trace polling instead.
//   onSources({sources})
//   onDelta({text})
//   onDone({trace_id, answer_length[, grounding]})  — raw stream finished.
//     `grounding` (GroundingInfo) is present only when the backend has
//     CLAIM_VERIFICATION_ENABLED on — in that mode the whole answer is
//     resolved before anything streams (see backend/app/api/chat.py's
//     _stream_pipeline docstring), so grounding lands here instead of via
//     trace polling. Absent/undefined otherwise.
//   onReplace({text, reason})                        — the server's final output check changed the answer after
//     tokens were already sent (a secret, personal data not in the sources, a leak of the system prompt, unsafe
//     markup). The client must REPLACE the text it is showing with `text`. Never sent in the buffered policy.
//   onFollowups({followups})                         — suggested next questions; arrives just
//     AFTER `done` (the stream stays open for it), so it never delays the answer.
//   onError({detail})                               — server sent an error frame
//   onCancelled({trace_id, partial_length})          — the user stopped the answer (see cancelChat);
//     any partial text already streamed stays on screen.
//   onNetworkError(err)                              — the connection itself failed
//
// Returns an AbortController; call `.abort()` to cancel an in-flight stream
// (e.g. the user navigates away or asks a new question).
export function streamChat(payload, callbacks = {}) {
  const controller = new AbortController()

  const post = () => fetch('/api/chat/stream', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', ...authHeaders('POST') },
    body: JSON.stringify(payload),
    signal: controller.signal,
  })

  ;(async () => {
    let response
    try {
      const sentEpoch = session.epoch
      response = await post()
      if (response.status === 401) {
        let recovered = true
        try {
          await session.recover(sentEpoch)
        } catch {
          recovered = false
        }
        if (recovered) response = await post() // CSRF header is re-read from the rotated cookie
      }
    } catch (err) {
      if (err.name !== 'AbortError') callbacks.onNetworkError?.(err)
      return
    }

    if (!response.ok) {
      // Pre-flight failures (e.g. 404 collection not found) return plain JSON,
      // not an SSE frame — mirrors the shape axios error handling elsewhere
      // in this app already expects (`e.response.data.detail`).
      let detail = response.status === 401
        ? 'Your session has expired. Please sign in again.'
        : `Request failed (${response.status}).`
      try {
        const body = await response.json()
        if (response.status !== 401) detail = body.detail || detail
      } catch {
        // non-JSON error body — keep the generic message
      }
      callbacks.onError?.({ detail })
      return
    }

    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''

    try {
      while (true) {
        const { done, value } = await reader.read()
        if (done) break
        buffer += decoder.decode(value, { stream: true })

        // SSE frames are separated by a blank line; a network chunk can split
        // a frame anywhere, so only fully-received frames are consumed and
        // the remainder is kept in `buffer` for the next read.
        let sep
        while ((sep = buffer.indexOf('\n\n')) !== -1) {
          const frame = buffer.slice(0, sep)
          buffer = buffer.slice(sep + 2)
          if (!frame.trim()) continue

          let eventName = 'message'
          let dataLine = ''
          for (const line of frame.split('\n')) {
            if (line.startsWith('event: ')) eventName = line.slice(7)
            else if (line.startsWith('data: ')) dataLine = line.slice(6)
          }
          if (!dataLine) continue
          let data
          try {
            data = JSON.parse(dataLine)
          } catch {
            continue
          }

          if (eventName === 'meta') callbacks.onMeta?.(data)
          else if (eventName === 'plan') callbacks.onPlan?.(data)
          else if (eventName === 'stage') callbacks.onStage?.(data)
          else if (eventName === 'sources') callbacks.onSources?.(data)
          else if (eventName === 'delta') callbacks.onDelta?.(data)
          else if (eventName === 'replace') callbacks.onReplace?.(data)
          else if (eventName === 'done') callbacks.onDone?.(data)
          else if (eventName === 'followups') callbacks.onFollowups?.(data)
          else if (eventName === 'error') callbacks.onError?.(data)
          else if (eventName === 'cancelled') callbacks.onCancelled?.(data)
        }
      }
    } catch (err) {
      if (err.name !== 'AbortError') callbacks.onNetworkError?.(err)
    }
  })()

  return controller
}
