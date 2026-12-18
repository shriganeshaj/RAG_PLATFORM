/**
 * Everything about a chat that must outlive the Chat screen:
 *
 *   liveRun          the answer being generated right now. Held here, not in the
 *                    view, so leaving the screen does not lose it: the stream keeps
 *                    writing into the chat store, and coming back shows it still
 *                    running (with its Stop button) instead of an idle composer.
 *   conversations    the signed-in user's saved history, loaded from the server.
 *   autosave         the current thread is saved a moment after it settles, so a
 *                    refresh, a new tab or a new login finds it again.
 *   metrics poller   ONE poller for the background evaluation + MCP verdict of every
 *                    answer. (It used to be started by each visit to the screen and
 *                    never stopped, so the number of pollers grew with every visit.)
 *   user changes     signing out, or in as someone else, clears the thread: a chat
 *                    must never be shown to a different account.
 */
import { spanMs } from '@/utils/trace'
import { defineStore } from 'pinia'
import { reactive, ref, watch } from 'vue'
import api from '@/api/client'
import { useAuthStore } from './auth'
import { useChatStore } from './chat'
import { usePipelineStore } from './pipeline'

const SAVE_DEBOUNCE_MS = 800

// Evaluation + MCP verdict poller pacing.
const POLL_MS = 1000
const FAST_TRIES = 45      // ~45 s at one-second intervals...
const SLOW_EVERY = 5       // ...then every fifth tick
const GIVE_UP_AFTER = 420  // ...and stop asking after ~7 minutes

function message(e, fallback) {
  const detail = e?.response?.data?.detail
  return typeof detail === 'string' && detail ? detail : fallback
}

export function deriveTitle(messages) {
  const first = messages.find((m) => m.role === 'user' && m.text)
  const text = String(first?.text || '').replace(/\s+/g, ' ').trim()
  if (!text) return 'New chat'
  return text.length > 60 ? `${text.slice(0, 59)}…` : text
}

function needsVerdict(m) {
  return m.role === 'bot' && !m.loading && !m.streaming && !m.awaiting && !m.metrics && m.traceId
    && !m.isSummary && !m.noAnswer && !m.route
}

export const useChatSessionStore = defineStore('chatSession', () => {
  const auth = useAuthStore()
  const chat = useChatStore()
  const pipeline = usePipelineStore()

  // ── The answer in flight ──────────────────────────────────────────────────
  const liveRun = reactive({
    loading: false, // an answer (or summary) is being produced
    stream: null,   // { botId, controller, traceId(), stopping, settleStopped() }
  })

  // ── Saved conversations ───────────────────────────────────────────────────
  const available = ref(true)     // false once the server says history cannot be kept for this session
  const conversations = ref([])   // newest first: { id, title, updated_at, message_count, ... }
  const total = ref(0)
  const loadingList = ref(false)
  const listError = ref('')
  const currentId = ref(null)     // saved conversation on screen; null = a new, unsaved chat
  const opening = ref(false)
  const saveError = ref('')

  let saveTimer = null
  let saveChain = Promise.resolve()
  let lastSaved = '' // JSON of what the server already has, to skip no-op saves

  /** What gets saved: plain data only, no transient flags or functions. */
  function snapshot() {
    return JSON.parse(JSON.stringify(
      chat.messages.map((m) => {
        const { loading, streaming, ...rest } = m // eslint-disable-line no-unused-vars
        return rest
      }),
    ))
  }

  function upsertListEntry(conversation) {
    const entry = { ...conversation }
    delete entry.messages
    conversations.value = [entry, ...conversations.value.filter((c) => c.id !== entry.id)]
  }

  async function loadConversations() {
    if (!auth.user) return
    loadingList.value = true
    listError.value = ''
    try {
      const data = await api.listConversations({ limit: 100 })
      conversations.value = data.conversations || []
      total.value = data.total ?? conversations.value.length
      available.value = true
    } catch (e) {
      listError.value = message(e, 'Could not load your chat history.')
    } finally {
      loadingList.value = false
    }
  }

  // ── Autosave ──────────────────────────────────────────────────────────────
  function scheduleSave() {
    clearTimeout(saveTimer)
    saveTimer = setTimeout(() => { saveNow() }, SAVE_DEBOUNCE_MS)
  }

  /** Save the current thread now (if it has settled and changed). Resolves when done. */
  function saveNow() {
    clearTimeout(saveTimer)
    if (!auth.user || !available.value || !chat.isSettled) return saveChain
    const messages = snapshot()
    if (!messages.length) return saveChain
    const collection_id = chat.selectedCollectionId || ''
    const document_id = chat.selectedDocumentId || ''
    const body = JSON.stringify([messages, collection_id, document_id])
    if (body === lastSaved) return saveChain

    const targetId = currentId.value
    saveChain = saveChain.then(async () => {
      try {
        let saved
        if (!targetId) {
          saved = await api.createConversation({ title: deriveTitle(messages), collection_id, document_id, messages })
          // Only adopt the new id if the user is still looking at the same thread.
          if (currentId.value === null && chat.messages.length) currentId.value = saved.id
        } else {
          saved = await api.updateConversation(targetId, { messages, collection_id, document_id })
        }
        lastSaved = body
        saveError.value = ''
        upsertListEntry(saved)
      } catch (e) {
        const status = e?.response?.status
        if (status === 413) saveError.value = message(e, 'This chat is too large to save. Start a new chat.')
        else if (status === 404 && targetId) currentId.value = null // deleted elsewhere: next save starts a new one
        else if (status !== 401) saveError.value = message(e, 'Could not save this chat. It will retry on the next change.')
      }
    })
    return saveChain
  }

  watch(() => chat.messages, () => { if (chat.isSettled) scheduleSave() }, { deep: true })
  watch(() => [chat.selectedCollectionId, chat.selectedDocumentId], () => {
    if (currentId.value && chat.isSettled) scheduleSave()
  })

  // ── Switching conversations ───────────────────────────────────────────────
  /** True while switching away would cut off an answer. */
  function isBusy() {
    return liveRun.loading || !chat.isSettled
  }

  async function startNewChat() {
    if (isBusy()) return false
    await saveNow() // keep what is on screen before leaving it
    currentId.value = null
    saveError.value = ''
    lastSaved = ''
    chat.clear()
    return true
  }

  async function openConversation(id) {
    if (isBusy() || id === currentId.value) return false
    await saveNow()
    opening.value = true
    try {
      const conversation = await api.getConversation(id)
      currentId.value = conversation.id
      saveError.value = ''
      chat.replaceMessages(conversation.messages)
      chat.selectedCollectionId = conversation.collection_id || chat.selectedCollectionId
      chat.selectedDocumentId = conversation.document_id || ''
      lastSaved = JSON.stringify([snapshot(), chat.selectedCollectionId || '', chat.selectedDocumentId || ''])
      return true
    } catch (e) {
      listError.value = message(e, 'Could not open that conversation.')
      if (e?.response?.status === 404) conversations.value = conversations.value.filter((c) => c.id !== id)
      return false
    } finally {
      opening.value = false
    }
  }

  async function renameConversation(id, title) {
    const updated = await api.updateConversation(id, { title })
    upsertListEntry(updated)
    // Renaming must not move the chat to the top of the list.
    conversations.value = [...conversations.value].sort((a, b) => (a.updated_at < b.updated_at ? 1 : -1))
    return updated
  }

  async function deleteConversation(id) {
    await api.deleteConversation(id)
    conversations.value = conversations.value.filter((c) => c.id !== id)
    total.value = Math.max(0, total.value - 1)
    if (id === currentId.value) {
      currentId.value = null
      lastSaved = ''
      if (!isBusy()) chat.clear()
    }
  }

  // ── Evaluation + MCP verdict poller ───────────────────────────────────────
  // An answer streams first; its evaluation and gate decision finish afterwards, in
  // the background, and only reach the page through the saved trace. One poller
  // serves every answer, from any screen.
  const tries = new Map()
  let pollTimer = null
  let polling = false

  async function pollOnce() {
    if (polling || !auth.user) return
    polling = true
    try {
      for (const msg of chat.messages) {
        if (!needsVerdict(msg)) continue
        const n = (tries.get(msg.id) || 0) + 1
        tries.set(msg.id, n)
        if (n > GIVE_UP_AFTER || (n > FAST_TRIES && n % SLOW_EVERY)) continue
        try {
          const trace = await api.getTrace(msg.traceId)
          if (!trace || !trace.metrics) continue
          msg.metrics = trace.metrics
          msg.mcp_decision = trace.mcp_decision
          // The only signal that the background evaluation + gate finished.
          if (pipeline.traceId === msg.traceId) pipeline.completeBackgroundStages()
          // The gate runs after the answer streamed; if it blocked, show the fallback.
          msg.blocked = !!trace.blocked
          if (trace.blocked && trace.answer) msg.text = trace.answer
          if (trace.spans) {
            const l = {}
            if (trace.spans.retrieval) l.retrieval_ms = spanMs(trace.spans.retrieval)
            if (trace.spans.generation) l.generation_ms = spanMs(trace.spans.generation)
            if (trace.spans.evaluation) l.evaluation_ms = spanMs(trace.spans.evaluation)
            msg.latency = l
          }
          tries.delete(msg.id)
        } catch {
          // Not saved yet (or a blip): ask again on the next tick.
        }
      }
    } finally {
      polling = false
    }
  }

  /** Idempotent: safe to call from every visit to the Chat screen. */
  function ensureMetricsPoller() {
    if (!pollTimer) pollTimer = setInterval(pollOnce, POLL_MS)
  }

  function stopMetricsPoller() {
    clearInterval(pollTimer)
    pollTimer = null
  }

  // ── A different account on the same tab ───────────────────────────────────
  function resetForUserChange() {
    clearTimeout(saveTimer)
    try { liveRun.stream?.controller?.abort() } catch { /* already finished */ }
    liveRun.stream = null
    liveRun.loading = false
    saveChain = Promise.resolve()
    lastSaved = ''
    tries.clear()
    available.value = true
    conversations.value = []
    total.value = 0
    loadingList.value = false
    listError.value = ''
    currentId.value = null
    opening.value = false
    saveError.value = ''
    chat.clear()
    chat.selectedCollectionId = ''
    chat.selectedDocumentId = ''
  }

  watch(() => auth.user?.user_id, (id, previous) => {
    // Any change away from a known account (sign-out, or a different sign-in) wipes
    // the thread. First sign-in (nobody -> someone) keeps whatever is on screen.
    if (previous && id !== previous) resetForUserChange()
  })

  return {
    liveRun, available, conversations, total, loadingList, listError, currentId, opening, saveError,
    loadConversations, scheduleSave, saveNow, isBusy, startNewChat, openConversation, renameConversation,
    deleteConversation, ensureMetricsPoller, stopMetricsPoller, resetForUserChange,
  }
})
