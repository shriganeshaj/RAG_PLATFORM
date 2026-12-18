import { computed, ref } from 'vue'
import api, { streamChat } from '@/api/client'
import { useChatStore } from '@/stores/chat'
import { useChatSessionStore } from '@/stores/chatSession'
import { usePipelineStore } from '@/stores/pipeline'
import { pollFollowups } from './pollFollowups'

// The streamed answer: start it, stop it, and keep the card in step with the
// events the server sends. The run itself (loading flag + active stream) lives
// in the session store.
export function useChatStream({ scrollBottom }) {
  const store = useChatStore()
  const chatSession = useChatSessionStore()
  const pipeline = usePipelineStore()

  const stopNotice = ref('')
  const error = ref('')
  // The answer in flight lives in the session store, not in the view: leaving the screen
  // must not lose it, and coming back must still show Stop instead of an idle composer.
  const activeStream = computed({ get: () => chatSession.liveRun.stream, set: (v) => { chatSession.liveRun.stream = v } })
  const loading = computed({ get: () => chatSession.liveRun.loading, set: (v) => { chatSession.liveRun.loading = v } })

  // ── Generation (streamed) ─────────────────────────────────────────────────
  // Tokens render as the model produces them (POST /api/chat/stream) instead of
  // waiting for the full answer — measured ~66% faster to first visible output
  // against this deployment. Evaluation/MCP run AFTER the stream closes; the
  // resolved message is left with no `metrics`, which is the exact state the
  // chat session store's metrics poller already watches for, so the verdict
  // (and the "swap to the fallback text if blocked" behavior) arrives the same
  // way it always has for async /api/chat.
  function runChat(botId, text, style) {
    return new Promise((resolve, reject) => {
      let traceId = null
      let gotAnyContent = false
      pipeline.reset()

      const controller = streamChat({
        query: text,
        collection_id: store.selectedCollectionId,
        document_id: store.selectedDocumentId || null,
        answer_style: style === 'ask' ? 'auto' : style,
      }, {
        onMeta(data) {
          traceId = data.trace_id
          pipeline.setTraceId(traceId)
          if (activeStream.value?.botId === botId) activeStream.value.traceId = () => traceId
        },
        onCancelled(data) {
          // The user stopped it. Keep whatever streamed, mark the card as stopped
          // rather than failed, and leave the pipeline showing where it stopped.
          store.finishBotStream(botId)
          stopNotice.value = gotAnyContent
            ? 'Stopped. The partial answer is kept.'
            : 'Stopped before an answer was produced.'
          pipeline.stop()
          resolve()
        },
        onPlan(data) {
          pipeline.setPlan(data.stages)
        },
        onStage(data) {
          pipeline.setStageStatus(data.stage, data.status)
        },
        onSources(data) {
          // Citations render here, before a single answer token has arrived —
          // this is also where the card visibly switches from "Thinking…" dots
          // to the live-typing state.
          store.startBotStream(botId, traceId, style)
          store.setBotSources(botId, data.sources || [])
          scrollBottom()
        },
        onDelta(data) {
          gotAnyContent = true
          store.appendBotDelta(botId, data.text || '')
          scrollBottom()
        },
        onReplace(data) {
          // The final safety check corrected text that had already streamed in.
          store.replaceBotText(botId, data.text || '')
          scrollBottom()
        },
        onDone(data) {
          // Present only when the backend has claim verification enabled
          // (the whole answer is resolved before it streams in that mode —
          // see client.js's streamChat doc comment); undefined otherwise.
          store.setBotGrounding(botId, data?.grounding)
          store.setBotExtras(botId, {
            noAnswerReason: data?.no_answer_reason, topRelevance: data?.top_relevance,
            route: data?.route, citationCheck: data?.citation_check,
            manifest: data?.manifest,
            provisional: data?.provisional, claimVerified: data?.claim_verified,
            answerBudget: data?.answer_budget, answerRecord: data?.answer_record, degraded: data?.degraded, rerank: data?.rerank,
          })
          store.finishBotStream(botId)
          // Suggestions are produced after the answer, not inside the stream: fetch them when ready.
          if (data?.followups_status?.status === 'pending' && data?.trace_id) {
            pollFollowups(
              () => api.getFollowups(data.trace_id),
              (list) => { store.setBotFollowups(botId, list); scrollBottom() },
            )
          }
          // A refusal or a stored-summary answer has no evaluation or MCP verdict
          // coming — nothing to wait on.
          if (data?.no_answer_reason || data?.route) {
            pipeline.completeBackgroundStages()
            resolve()
            return
          }
          // The stream itself is done, but evaluation + the MCP gate still run
          // in a background task (see _stream_pipeline's docstring) — mark them
          // "running" now; the metrics poller flips them to "done" once the
          // trace poll confirms the task has actually finished.
          pipeline.setStageStatus('evaluation', 'running')
          pipeline.setStageStatus('mcp_gate', 'running')
          resolve()
        },
        onFollowups(data) {
          store.setBotFollowups(botId, data?.followups)
          scrollBottom()
        },
        onError(data) {
          if (gotAnyContent) {
            // Tokens already reached the reader and cannot be un-sent — keep
            // them visible rather than discarding a partial answer, and surface
            // the interruption as a banner instead of erasing the card.
            store.finishBotStream(botId)
            error.value = data.detail || 'The answer was interrupted before it finished.'
            pipeline.failRemaining()
            resolve()
          } else {
            pipeline.failRemaining()
            reject(new Error(data.detail || 'The answer could not be generated.'))
          }
        },
        onNetworkError(err) {
          pipeline.failRemaining()
          reject(err)
        },
      })

      activeStream.value = {
        botId,
        controller,
        traceId: () => null,
        stopping: false,
        settleStopped() {
          store.finishBotStream(botId)
          pipeline.stop()
          resolve()
        },
      }
    })
  }

  // Stop asks the server to end the answer at its next checkpoint, then the
  // server's `cancelled` event settles the card. If the request cannot reach the
  // server, the stream is aborted here and the card is settled locally instead.
  function stopGeneration() {
    const s = activeStream.value
    if (!s || s.stopping) return
    s.stopping = true
    stopNotice.value = ''
    const id = s.traceId()
    if (id) {
      api.cancelChat(id).catch(() => {
        s.controller.abort()
        s.settleStopped()
      })
    } else {
      s.controller.abort()
      s.settleStopped()
    }
  }

  return { stopNotice, error, activeStream, loading, runChat, stopGeneration }
}
