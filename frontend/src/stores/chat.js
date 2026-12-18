/**
 * Chat thread store — lives for the whole browser session, so it is never
 * destroyed when ChatView unmounts (i.e. the user navigates to another page).
 *
 * A bot message is in exactly one of three states:
 *   awaiting  — the question is asked, waiting for the reader to pick a length
 *   loading   — generating
 *   resolved  — has an answer
 *
 * Message shape:
 *   { id, role, text, blocked, traceId, sources, metrics, latency, loading,
 *     awaiting, query, style, grounding }
 * `grounding` is optional (only when CLAIM_VERIFICATION_ENABLED): GroundingInfo
 *   { verified, task_type, claim_count, supported_claim_count,
 *     unsupported_claim_count, contradicted_claim_count, claim_support_rate,
 *     repair_attempts, claims, failure_reason }
 */
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

const ANSWER_STYLE_KEY = 'rag_answer_style'

let lastMessageId = 0
const nextId = () => ++lastMessageId

export const useChatStore = defineStore('chat', () => {
  const messages = ref([])
  const selectedCollectionId = ref('')
  const selectedDocumentId = ref('')   // '' = all documents in the collection
  const mode = ref('async')            // async only — the answer streams back, evaluation + gating follow
  // 'ask' = prompt for a length on every question (the default). Anything else
  // is a fixed style applied straight away.
  const answerStyle = ref(localStorage.getItem(ANSWER_STYLE_KEY) || 'ask')

  /** True when no answer is being generated or streamed. */
  const isSettled = computed(() => !messages.value.some((m) => m.loading || m.streaming))

  const indexOf = (id) => messages.value.findIndex((m) => m.id === id)
  const byId = (id) => messages.value.find((m) => m.id === id)

  function setAnswerStyle(style) {
    answerStyle.value = style
    localStorage.setItem(ANSWER_STYLE_KEY, style)
  }

  function addUserMessage(text) {
    const id = nextId()
    messages.value.push({ id, role: 'user', text })
    return id
  }

  function addLoadingBot(query = null) {
    const id = nextId()
    messages.value.push({ id, role: 'bot', loading: true, query })
    return id
  }

  /** A bot slot holding the question, waiting for the reader to choose a length. */
  function addAwaitingBot(query) {
    const id = nextId()
    messages.value.push({ id, role: 'bot', awaiting: true, loading: false, query })
    return id
  }

  /** Return a slot to the choice state, keeping its question — used when
   *  generation fails, so a failed request never costs the reader their typing. */
  function setBotAwaiting(id) {
    const idx = indexOf(id)
    if (idx === -1) return
    messages.value[idx] = { id, role: 'bot', awaiting: true, loading: false, query: messages.value[idx].query }
  }

  /** Flip an awaiting/resolved slot back to loading, keeping its question. */
  function setBotLoading(id, style) {
    const idx = indexOf(id)
    if (idx === -1) return
    messages.value[idx] = {
      id, role: 'bot', loading: true, awaiting: false, query: messages.value[idx].query, style,
    }
  }

  // ── Streaming (time-to-first-token) ───────────────────────────────────────
  // A streamed message passes through loading -> streaming -> resolved (no
  // metrics yet) -> resolved (metrics filled by the metrics poller). The last
  // step is NOT special-cased here: a streamed message that finishes with a
  // traceId and no metrics is indistinguishable from an async /api/chat
  // response, so the poller picks it up automatically.

  /** First event of a stream: the request is confirmed and has a trace_id.
   *  Text starts empty and grows with each appendBotDelta call. */
  function startBotStream(id, traceId, style) {
    const idx = indexOf(id)
    if (idx === -1) return
    const previous = messages.value[idx]
    messages.value[idx] = {
      id, role: 'bot', loading: false, awaiting: false, streaming: true,
      query: previous.query, style: style ?? previous.style,
      text: '', sources: [], traceId, blocked: false,
    }
  }

  /** Sources arrive as their own event, before any answer text — render
   *  citation chips immediately rather than waiting for the full answer. */
  function setBotSources(id, sources) {
    const msg = byId(id)
    if (msg) msg.sources = sources
  }

  /** Grounding (claim verification summary) arrives on the `done` event only
   *  when CLAIM_VERIFICATION_ENABLED — undefined/null otherwise, which the
   *  template treats as "not available" rather than "not yet loaded". */
  function setBotGrounding(id, grounding) {
    const msg = byId(id)
    if (msg) msg.grounding = grounding || null
  }

  /** Guardrail + confidence signals from the `done` event. `noAnswerReason` is set
   *  when retrieval found nothing relevant enough and the backend refused to
   *  generate; `topRelevance` is the best retrieval score (0-1 when reranked). */
  function setBotExtras(id, { noAnswerReason, topRelevance, route, citationCheck, manifest, provisional, claimVerified, answerBudget, answerRecord, degraded, rerank } = {}) {
    const msg = byId(id)
    if (!msg) return
    // {status, counts, facts[], version_families}: which parts of the question the retrieved
    // evidence supports (supported / partial / unsupported / conflicting). Shown in the
    // Answer panel; null when the server did not build one.
    msg.manifest = manifest || null

    msg.noAnswer = Boolean(noAnswerReason)
    // Why nothing was shipped: "low_retrieval_relevance" (nothing relevant found) or
    // "unverified_claims" (found passages, but the draft failed validation).
    msg.noAnswerReason = noAnswerReason || null
    msg.topRelevance = topRelevance ?? null
    // "summary:book" | "summary:part" — answered from a stored summary, so no
    // retrieval, evaluation or MCP verdict will ever follow.
    msg.route = route || null
    // {markers, removed, reassigned, invalid_locations}: how many of the answer's citation
    // markers survived validation. Streamed answers cannot be edited after the fact, so this
    // report is what tells the reader which markers to distrust.
    msg.citationCheck = citationCheck || null
    // A token-streamed answer is shown before its claims are checked; the server says so, and the card
    // must not present it as verified. Absent (undefined) for every other kind of answer.
    msg.provisional = Boolean(provisional)
    msg.claimVerified = claimVerified === true
    // {answer_truncated, answer_budget_reduced, evidence_blocks_dropped, ...}: sizes only. Lets the card say
    // plainly that an answer hit its length limit or that passages were left out to fit the context window.
    msg.answerBudget = answerBudget || null
    // The structured record (direct answer, checked claims, missing evidence, conflicts, ONE status).
    msg.answerRecord = answerRecord || null
    // Stages that fell back for this answer (vector_timeout, rerank_timeout, ...): the answer was still
    // produced, but with less than the full pipeline behind it.
    msg.degraded = Array.isArray(degraded) ? degraded : []
    // {outcome, fallback_used, error_category}: how passage ranking ended (completed | timed_out | ...).
    msg.rerank = rerank || null
  }

  /** The server's final output check changed an answer that was already streaming: replace the whole
   *  text (never append) and remember that it was corrected, so the card can say so. */
  function replaceBotText(id, text) {
    const msg = byId(id)
    if (!msg) return
    msg.text = text
    msg.corrected = true
  }

  /** Suggested follow-up questions (arrive just after `done`). */
  function setBotFollowups(id, followups) {
    const msg = byId(id)
    if (msg) msg.followups = Array.isArray(followups) ? followups : []
  }

  /** Append one token/delta. In-place mutation (not a full message replace) so
   *  Vue's reactivity updates just the text, which is what keeps this smooth at
   *  the ~10-40 deltas/second a real stream produces. */
  function appendBotDelta(id, text) {
    const msg = byId(id)
    if (msg) msg.text += text
  }

  /** The raw stream finished. Evaluation/MCP have NOT run yet — msg.metrics
   *  stays unset on purpose, which is what the poller uses to know a verdict is
   *  still pending (same contract async /api/chat has always used). */
  function finishBotStream(id) {
    const msg = byId(id)
    if (msg) msg.streaming = false
  }

  /** A stream ended before completion (network drop, server-side error). The
   *  card returns to the choice state — like a failed request — rather than
   *  being left showing a truncated, silently-incomplete answer. */
  function failBotStream(id) {
    setBotAwaiting(id)
  }

  function resolveBot(id, data) {
    const idx = indexOf(id)
    if (idx === -1) return
    // Keep the question on the resolved message so the answer can be regenerated
    // at a different length without the reader retyping it.
    const previous = messages.value[idx]
    messages.value[idx] = {
      id, role: 'bot', loading: false, awaiting: false,
      query: previous.query, style: previous.style, ...data,
    }
  }

  function removeMessage(id) {
    const idx = indexOf(id)
    if (idx !== -1) messages.value.splice(idx, 1)
  }

  function clear() {
    messages.value.splice(0)
  }

  /**
   * Put saved messages back into the thread (opening a conversation). Ids are
   * reissued so they cannot collide with messages created in this session. A bot
   * message that was mid-answer when saved has no answer to show, so it comes back
   * as a question waiting for a length rather than as a frozen spinner.
   */
  function replaceMessages(saved) {
    const restored = (Array.isArray(saved) ? saved : []).map((m) => {
      const { loading, streaming, awaiting, ...rest } = m
      const id = nextId()
      if (m.role === 'bot' && (loading || streaming)) {
        return { id, role: 'bot', awaiting: true, loading: false, query: m.query }
      }
      return { ...rest, id, loading: false, streaming: false, awaiting: Boolean(awaiting) }
    })
    messages.value.splice(0, messages.value.length, ...restored)
  }

  return {
    messages, selectedCollectionId, selectedDocumentId, mode, answerStyle, isSettled,
    setAnswerStyle, addUserMessage, addLoadingBot, addAwaitingBot, setBotAwaiting, setBotLoading,
    startBotStream, setBotSources, setBotGrounding, setBotExtras, setBotFollowups, appendBotDelta, replaceBotText,
    finishBotStream, failBotStream, resolveBot, removeMessage, clear, replaceMessages,
  }
})
