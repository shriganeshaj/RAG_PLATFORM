import { computed, ref } from 'vue'
import { isSummaryRequest, runSummary } from '@/features/chat/summary'
import { useChatStore } from '@/stores/chat'

// Sending a question, regenerating an answer at another length, and summarising
// a document. The streaming itself is useChatStream's job.
export function useChatSend({ stream, scrollBottom, documents, activeEvidence, rememberChoice, resetInput }) {
  const store = useChatStore()
  const { error, loading, activeStream, runChat } = stream

  const query = ref('')

  const canSubmit = computed(() =>
    query.value.trim().length > 0 && store.selectedCollectionId && !loading.value
  )

  function askFollowup(text) {
    if (loading.value) return
    query.value = text
    submitQuery()
  }

  // ── Submit ─────────────────────────────────────────────────────────────────
  // `styleOverride` (from the composer's send menu) answers THIS question at that length without
  // asking and without changing the saved default.
  async function submitQuery(styleOverride) {
    if (!canSubmit.value) return
    const chosenStyle = typeof styleOverride === 'string' ? styleOverride : null
    const text = query.value.trim()
    query.value = ''
    resetInput()
    error.value = ''

    store.addUserMessage(text)

    // The length choice happens BEFORE anything is generated: park the question
    // in an awaiting slot and let the reader pick. Summaries skip this — their
    // length is governed by the document, not by a style directive.
    if (!chosenStyle && store.answerStyle === 'ask' && !isSummaryRequest(text)) {
      store.addAwaitingBot(text)
      scrollBottom()
      return
    }

    const botId = store.addLoadingBot(isSummaryRequest(text) ? null : text)
    scrollBottom()
    loading.value = true

    try {
      if (isSummaryRequest(text)) {
        // "summarize"-type query -> summarize the selected document, or the whole
        // collection when no specific document is selected. No button needed.
        const res = await runSummary(store.selectedCollectionId, store.selectedDocumentId || null)
        store.resolveBot(botId, {
          text: res.answer, blocked: res.blocked, traceId: res.trace_id,
          sources: res.sources, metrics: res.metrics, latency: res.latency_ms,
          isSummary: true,
        })
      } else {
        await runChat(botId, text, chosenStyle || store.answerStyle)
      }
    } catch (e) {
      store.removeMessage(botId)
      error.value = e.response?.data?.detail || 'Request failed. Check the backend.'
    } finally {
      loading.value = false
      activeStream.value = null
      scrollBottom()
    }
  }

  /**
   * Start (or re-run) generation for one message at the chosen length.
   * Used both by the pre-generation prompt and by the pills on a finished answer,
   * so re-asking at a different length needs no retyping.
   */
  async function answerWithStyle(botId, style) {
    const msg = store.messages.find(m => m.id === botId)
    if (!msg || loading.value) return
    const text = msg.query
    if (!text) return

    rememberChoice(style)

    // Re-answering reuses the same message id, so a citation panel left open
    // from the PREVIOUS answer would otherwise reappear once loading finishes,
    // showing evidence/claims that no longer match the freshly regenerated text.
    if (activeEvidence.value?.msgId === botId) activeEvidence.value = null
    store.setBotLoading(botId, style)
    scrollBottom()
    loading.value = true
    error.value = ''
    try {
      await runChat(botId, text, style)
    } catch (e) {
      // Return the card to the choice state rather than deleting the question.
      store.setBotAwaiting(botId)
      error.value = e.response?.data?.detail || 'Request failed. Check the backend.'
    } finally {
      loading.value = false
      activeStream.value = null
      scrollBottom()
    }
  }

  // ── Summarize the selected document (bypasses retrieval + MCP gate) ───────
  async function summarizeDocument() {
    if (!store.selectedDocumentId || loading.value) return
    const doc = documents.value.find(d => d.id === store.selectedDocumentId)
    error.value = ''

    store.addUserMessage(`Summarize "${doc ? doc.filename : 'document'}"`)
    const botId = store.addLoadingBot()
    scrollBottom()
    loading.value = true

    try {
      const res = await runSummary(store.selectedCollectionId, store.selectedDocumentId)
      store.resolveBot(botId, {
        text:    res.answer,
        blocked: res.blocked,
        traceId: res.trace_id,
        sources: res.sources,
        metrics: res.metrics,
        latency: res.latency_ms,
        isSummary: true,
      })
    } catch (e) {
      store.removeMessage(botId)
      error.value = e.response?.data?.detail || 'Summarization failed. Check the backend.'
    } finally {
      loading.value = false
      scrollBottom()
    }
  }

  return { query, canSubmit, submitQuery, askFollowup, answerWithStyle, summarizeDocument }
}
