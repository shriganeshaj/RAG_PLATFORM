import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('@/api/client', () => ({
  default: {
    listConversations: vi.fn(), createConversation: vi.fn(), getConversation: vi.fn(), updateConversation: vi.fn(),
    deleteConversation: vi.fn(), getTrace: vi.fn(),
  },
  http: {}, sessionState: {}, onSessionExpired: vi.fn(),
}))

import { useAuthStore } from '@/stores/auth'
import { useChatStore } from '@/stores/chat'
import { deriveTitle, useChatSessionStore } from '@/stores/chatSession'
import { usePipelineStore } from '@/stores/pipeline'

const httpError = (status, detail) => Object.assign(new Error('x'), { response: { status, data: { detail } } })

// Fresh stores for every test (the setup file gives each test its own Pinia); the session
// store is created before the user is set so its watchers see the sign-in.
async function boot(user = { user_id: 'usr_a' }) {
  const api = (await import('@/api/client')).default
  const authStore = useAuthStore()
  const chat = useChatStore()
  const session = useChatSessionStore()
  const pipeline = usePipelineStore()
  authStore.user = user
  authStore.loading = false
  api.createConversation.mockImplementation(async (p) => ({ id: 'conv_1', updated_at: '2026-10-14T10:00:00Z', message_count: p.messages.length, title: p.title }))
  api.updateConversation.mockImplementation(async (id, p) => ({ id, updated_at: '2026-10-14T10:05:00Z', message_count: (p.messages || []).length, title: p.title || 'T' }))
  return { api, authStore, chat, session, pipeline }
}

const settleTimers = () => vi.advanceTimersByTimeAsync(1000)

beforeEach(() => vi.useFakeTimers())
afterEach(() => vi.useRealTimers())

describe('autosave', () => {
  it('saves a settled chat as a new conversation titled from the first question', async () => {
    const { api, chat, session } = await boot()
    chat.selectedCollectionId = 'coll_1'
    chat.addUserMessage('What is MLOps and why does it matter for production machine learning teams today?')
    const id = chat.addLoadingBot('q')
    chat.resolveBot(id, { text: 'MLOps is ...', traceId: 't1' })
    await settleTimers()

    expect(api.createConversation).toHaveBeenCalledTimes(1)
    const payload = api.createConversation.mock.calls[0][0]
    expect(payload.title.endsWith('…')).toBe(true)
    expect(payload.title.length).toBeLessThanOrEqual(60)
    expect(payload.collection_id).toBe('coll_1')
    expect(payload.messages).toHaveLength(2)
    expect(session.currentId).toBe('conv_1')
    expect(session.conversations[0].id).toBe('conv_1')
  })

  it('never saves transient loading/streaming flags', async () => {
    const { api, chat } = await boot()
    chat.addUserMessage('hi')
    const id = chat.addLoadingBot('hi')
    chat.resolveBot(id, { text: 'hello', traceId: 't1' })
    await settleTimers()
    for (const m of api.createConversation.mock.calls[0][0].messages) {
      expect(m).not.toHaveProperty('loading')
      expect(m).not.toHaveProperty('streaming')
    }
  })

  it('waits while an answer is streaming and saves once it settles', async () => {
    const { api, chat } = await boot()
    chat.addUserMessage('hi')
    const id = chat.addLoadingBot('hi')
    chat.startBotStream(id, 't1', 'brief')
    chat.appendBotDelta(id, 'partial')
    await settleTimers()
    expect(api.createConversation).not.toHaveBeenCalled()

    chat.finishBotStream(id)
    await settleTimers()
    expect(api.createConversation).toHaveBeenCalledTimes(1)
  })

  it('updates the same conversation on later changes instead of creating another', async () => {
    const { api, chat } = await boot()
    chat.addUserMessage('one')
    await settleTimers()
    chat.addUserMessage('two')
    await settleTimers()
    expect(api.createConversation).toHaveBeenCalledTimes(1)
    expect(api.updateConversation).toHaveBeenCalledTimes(1)
    expect(api.updateConversation.mock.calls[0][0]).toBe('conv_1')
    expect(api.updateConversation.mock.calls[0][1].messages).toHaveLength(2)
  })

  it('does not save an unchanged chat again, and never saves an empty one', async () => {
    const { api, chat, session } = await boot()
    await session.saveNow()
    expect(api.createConversation).not.toHaveBeenCalled()
    chat.addUserMessage('one')
    await settleTimers()
    await session.saveNow()
    await session.saveNow()
    expect(api.createConversation).toHaveBeenCalledTimes(1)
    expect(api.updateConversation).not.toHaveBeenCalled()
  })

  it('saves the metrics the evaluation adds after the answer', async () => {
    const { api, chat } = await boot()
    chat.addUserMessage('q')
    const id = chat.addLoadingBot('q')
    chat.resolveBot(id, { text: 'a', traceId: 't1' })
    await settleTimers()
    chat.messages[1].metrics = { faithfulness: 0.9 }
    await settleTimers()
    expect(api.updateConversation.mock.calls.at(-1)[1].messages[1].metrics).toEqual({ faithfulness: 0.9 })
  })

  it('reports a chat that is too large to save, and keeps working', async () => {
    const { api, chat, session } = await boot()
    api.createConversation.mockRejectedValueOnce(httpError(413, 'This conversation is too large to save. Start a new chat.'))
    chat.addUserMessage('q')
    await settleTimers()
    expect(session.saveError).toMatch(/too large/i)
    expect(session.currentId).toBeNull()
  })

  it('does not save when nobody is signed in', async () => {
    const { api, chat, authStore } = await boot()
    authStore.user = null
    chat.addUserMessage('q')
    await settleTimers()
    expect(api.createConversation).not.toHaveBeenCalled()
  })
})

describe('switching conversations', () => {
  const saved = {
    id: 'conv_9', title: 'Old', collection_id: 'coll_9', document_id: 'doc_9',
    messages: [
      { id: 1, role: 'user', text: 'old question' },
      { id: 2, role: 'bot', text: 'old answer', traceId: 't9', metrics: { faithfulness: 1 }, sources: [{ chunk_id: 'c' }] },
      { id: 3, role: 'bot', loading: true, query: 'interrupted question' },
    ],
  }

  it('opens a saved chat with fresh ids, its sources and its collection', async () => {
    const { api, chat, session } = await boot()
    api.getConversation.mockResolvedValue(saved)
    expect(await session.openConversation('conv_9')).toBe(true)

    const messages = chat.messages
    expect(messages).toHaveLength(3)
    expect(new Set(messages.map((m) => m.id)).size).toBe(3)
    expect(messages[1].sources).toEqual([{ chunk_id: 'c' }])
    expect(chat.selectedCollectionId).toBe('coll_9')
    expect(chat.selectedDocumentId).toBe('doc_9')
    expect(session.currentId).toBe('conv_9')
  })

  it('brings an interrupted answer back as a question waiting for a length, not a frozen spinner', async () => {
    const { api, chat, session } = await boot()
    api.getConversation.mockResolvedValue(saved)
    await session.openConversation('conv_9')
    const last = chat.messages[2]
    expect(last.awaiting).toBe(true)
    expect(last.loading).toBe(false)
    expect(last.query).toBe('interrupted question')
  })

  it('does not re-save a conversation just because it was opened', async () => {
    const { api, session } = await boot()
    api.getConversation.mockResolvedValue(saved)
    await session.openConversation('conv_9')
    await settleTimers()
    expect(api.updateConversation).not.toHaveBeenCalled()
    expect(api.createConversation).not.toHaveBeenCalled()
  })

  it('refuses to switch while an answer is running', async () => {
    const { api, chat, session } = await boot()
    chat.addUserMessage('q')
    chat.addLoadingBot('q')
    expect(await session.openConversation('conv_9')).toBe(false)
    expect(await session.startNewChat()).toBe(false)
    expect(api.getConversation).not.toHaveBeenCalled()
    expect(chat.messages).toHaveLength(2)
  })

  it('refuses to switch while the live run flag is set even between messages', async () => {
    const { chat, session } = await boot()
    chat.addUserMessage('q')
    session.liveRun.loading = true
    expect(await session.startNewChat()).toBe(false)
  })

  it('saves the current chat before starting a new one, then clears the screen', async () => {
    const { api, chat, session } = await boot()
    chat.addUserMessage('keep me')
    expect(await session.startNewChat()).toBe(true)
    expect(api.createConversation).toHaveBeenCalledTimes(1)
    expect(chat.messages).toHaveLength(0)
    expect(session.currentId).toBeNull()
  })

  it('a message after "new chat" starts a separate conversation', async () => {
    const { api, chat, session } = await boot()
    chat.addUserMessage('first')
    await session.startNewChat()
    api.createConversation.mockResolvedValueOnce({ id: 'conv_2', updated_at: 'x', message_count: 1, title: 'second' })
    chat.addUserMessage('second')
    await settleTimers()
    expect(api.createConversation).toHaveBeenCalledTimes(2)
    expect(api.updateConversation).not.toHaveBeenCalled()
    expect(session.currentId).toBe('conv_2')
  })

  it('shows a message and drops the entry when a conversation no longer exists', async () => {
    const { api, session } = await boot()
    session.conversations = [{ id: 'conv_gone', title: 'x', updated_at: 'a' }]
    api.getConversation.mockRejectedValue(httpError(404, 'Conversation not found.'))
    expect(await session.openConversation('conv_gone')).toBe(false)
    expect(session.conversations).toEqual([])
    expect(session.listError).toMatch(/not found/i)
  })

  it('deleting the open conversation clears the screen; deleting another leaves it', async () => {
    const { api, chat, session } = await boot()
    chat.addUserMessage('mine')
    await settleTimers()
    session.conversations = [{ id: 'conv_1', title: 'mine' }, { id: 'conv_other', title: 'other' }]
    api.deleteConversation.mockResolvedValue({})

    await session.deleteConversation('conv_other')
    expect(chat.messages).toHaveLength(1)
    await session.deleteConversation('conv_1')
    expect(chat.messages).toHaveLength(0)
    expect(session.currentId).toBeNull()
    expect(api.deleteConversation).toHaveBeenCalledWith('conv_1')
  })

  it('loads the history list for the signed-in user', async () => {
    const { api, session } = await boot()
    api.listConversations.mockResolvedValue({ conversations: [{ id: 'a', title: 'A' }], total: 1 })
    await session.loadConversations()
    expect(session.conversations).toHaveLength(1)
    api.listConversations.mockRejectedValue(httpError(500))
    await session.loadConversations()
    expect(session.listError).toMatch(/could not load/i)
  })
})

describe('a different account on the same tab', () => {
  it('clears the thread, the history and the running answer on sign-out', async () => {
    const { chat, session, authStore } = await boot({ user_id: 'usr_a' })
    const abort = vi.fn()
    session.liveRun.stream = { controller: { abort } }
    session.liveRun.loading = true
    chat.addUserMessage("alice's private question")
    session.conversations = [{ id: 'conv_alice', title: 'alice' }]
    session.currentId = 'conv_alice'

    authStore.user = null
    await vi.advanceTimersByTimeAsync(0)

    expect(chat.messages).toHaveLength(0)
    expect(session.conversations).toEqual([])
    expect(session.currentId).toBeNull()
    expect(abort).toHaveBeenCalled()
    expect(session.liveRun.loading).toBe(false)
  })

  it('clears when a different user signs in', async () => {
    const { chat, authStore } = await boot({ user_id: 'usr_a' })
    chat.addUserMessage('alice')
    authStore.user = { user_id: 'usr_b' }
    await vi.advanceTimersByTimeAsync(0)
    expect(chat.messages).toHaveLength(0)
  })

  it('keeps the screen on the first sign-in', async () => {
    const { chat, authStore } = await boot(null)
    chat.addUserMessage('typed before signing in')
    authStore.user = { user_id: 'usr_a' }
    await vi.advanceTimersByTimeAsync(0)
    expect(chat.messages).toHaveLength(1)
  })

  it('never saves one account\'s chat under another account', async () => {
    const { api, chat, authStore } = await boot({ user_id: 'usr_a' })
    chat.addUserMessage('alice')
    authStore.user = { user_id: 'usr_b' }
    await settleTimers()
    expect(api.createConversation).not.toHaveBeenCalled()
  })
})

describe('evaluation + gate poller', () => {
  const pending = (chat) => {
    chat.addUserMessage('q')
    const id = chat.addLoadingBot('q')
    chat.resolveBot(id, { text: 'answer', traceId: 'trace_1' })
  }

  it('starts exactly one poller however many times the screen asks', async () => {
    const { session } = await boot()
    const spy = vi.spyOn(globalThis, 'setInterval')
    session.ensureMetricsPoller()
    session.ensureMetricsPoller()
    session.ensureMetricsPoller()
    expect(spy.mock.calls.filter(([, ms]) => ms === 1000)).toHaveLength(1)
    session.stopMetricsPoller()
  })

  it('fills in the verdict, completes the pipeline and stops asking', async () => {
    const { api, chat, session, pipeline } = await boot()
    pending(chat)
    pipeline.reset()
    pipeline.setTraceId('trace_1')
    pipeline.setPlan(['generation', 'evaluation', 'mcp_gate'])
    api.getTrace.mockResolvedValue({ metrics: { faithfulness: 0.9 }, mcp_decision: { allowed: true }, blocked: false, spans: { evaluation: { start_ts: 100, end_ts: 101.2 } } })
    session.ensureMetricsPoller()
    await vi.advanceTimersByTimeAsync(1100)

    const msg = chat.messages[1]
    expect(msg.metrics).toEqual({ faithfulness: 0.9 })
    expect(msg.latency.evaluation_ms).toBe(1200)
    const status = Object.fromEntries(pipeline.stages.map((s) => [s.key, s.status]))
    expect(status.evaluation).toBe('done')
    expect(status.mcp_gate).toBe('done')
    expect(pipeline.active).toBe(false)

    await vi.advanceTimersByTimeAsync(3000)
    expect(api.getTrace).toHaveBeenCalledTimes(1)
    session.stopMetricsPoller()
  })

  it('swaps in the fallback answer when the gate blocked it', async () => {
    const { api, chat, session } = await boot()
    pending(chat)
    api.getTrace.mockResolvedValue({ metrics: { faithfulness: 0.1 }, blocked: true, answer: 'I cannot answer that reliably.' })
    session.ensureMetricsPoller()
    await vi.advanceTimersByTimeAsync(1100)
    expect(chat.messages[1].blocked).toBe(true)
    expect(chat.messages[1].text).toBe('I cannot answer that reliably.')
    session.stopMetricsPoller()
  })

  it('keeps asking quietly when the trace is not saved yet', async () => {
    const { api, chat, session } = await boot()
    pending(chat)
    api.getTrace.mockRejectedValueOnce(httpError(404)).mockResolvedValue({ metrics: { faithfulness: 1 } })
    session.ensureMetricsPoller()
    await vi.advanceTimersByTimeAsync(2200)
    expect(chat.messages[1].metrics).toEqual({ faithfulness: 1 })
    session.stopMetricsPoller()
  })

  it('does not poll for summaries, refusals, routed answers or answers still streaming', async () => {
    const { api, chat, session } = await boot()
    for (const extra of [{ isSummary: true }, { noAnswer: true }, { route: 'summary:book' }]) {
      const id = chat.addLoadingBot('q')
      chat.resolveBot(id, { text: 'a', traceId: 't', ...extra })
    }
    const id = chat.addLoadingBot('q')
    chat.startBotStream(id, 't_stream', 'brief')
    session.ensureMetricsPoller()
    await vi.advanceTimersByTimeAsync(3100)
    expect(api.getTrace).not.toHaveBeenCalled()
    session.stopMetricsPoller()
  })

  it('does not poll when nobody is signed in', async () => {
    const { api, chat, session, authStore } = await boot()
    pending(chat)
    authStore.user = null
    session.ensureMetricsPoller()
    await vi.advanceTimersByTimeAsync(2100)
    expect(api.getTrace).not.toHaveBeenCalled()
    session.stopMetricsPoller()
  })
})

describe('deriveTitle', () => {
  it('uses the first question, collapsed and shortened', async () => {
    expect(deriveTitle([{ role: 'user', text: '  hello\n  world ' }])).toBe('hello world')
    expect(deriveTitle([{ role: 'bot', text: 'x' }])).toBe('New chat')
    expect(deriveTitle([{ role: 'user', text: 'a'.repeat(100) }])).toHaveLength(60)
  })
})
