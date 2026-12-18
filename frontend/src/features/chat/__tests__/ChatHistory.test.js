import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'

vi.mock('@/api/client', () => ({
  default: {
    listConversations: vi.fn(), createConversation: vi.fn(), getConversation: vi.fn(), updateConversation: vi.fn(),
    deleteConversation: vi.fn(), getTrace: vi.fn(),
  },
  http: {}, sessionState: {}, onSessionExpired: vi.fn(),
}))

import api from '@/api/client'
import ChatHistory from '@/features/chat/components/ChatHistory.vue'
import { useAuthStore } from '@/stores/auth'
import { useChatStore } from '@/stores/chat'
import { useChatSessionStore } from '@/stores/chatSession'
import { settle } from '@/__tests__/helpers'

const entry = (id, title, over = {}) => ({ id, title, updated_at: new Date().toISOString(), message_count: 2, ...over })

let auth, chat, chatSession
beforeEach(() => {
  vi.clearAllMocks()
  localStorage.clear()
  auth = useAuthStore()
  chat = useChatStore()
  chatSession = useChatSessionStore()
  auth.user = { user_id: 'usr_a' }
})

async function mountHistory(list = []) {
  chatSession.conversations = list
  const w = mount(ChatHistory, { attachTo: document.body })
  await settle()
  return w
}

/** Open the ⋮ menu of the nth row, then return it. */
async function openMenu(w, index = 0) {
  await w.findAll('[data-test=more]')[index].trigger('click')
  await settle()
}

describe('history list', () => {
  it('lists saved chats, newest first as given, with the open one marked', async () => {
    chatSession.currentId = 'c2'
    const w = await mountHistory([entry('c1', 'First chat'), entry('c2', 'Second chat')])
    const rows = w.findAll('.hist-item')
    expect(rows).toHaveLength(2)
    expect(rows[0].text()).toContain('First chat')
    expect(rows[1].classes()).toContain('is-active')
    expect(rows[1].get('[data-test=open]').attributes('aria-current')).toBe('true')
    w.unmount()
  })

  it('explains an empty history', async () => {
    const w = await mountHistory([])
    expect(w.get('[data-test=empty]').text()).toMatch(/saved here as you go/i)
    w.unmount()
  })

  it('shows a failed load with retry', async () => {
    chatSession.listError = 'Could not load your chat history.'
    api.listConversations.mockResolvedValue({ conversations: [entry('c1', 'Back')], total: 1 })
    const w = await mountHistory([])
    expect(w.get('[role=alert]').text()).toContain('Could not load')
    await w.get('[data-test=retry]').trigger('click')
    await settle()
    expect(api.listConversations).toHaveBeenCalled()
    expect(w.text()).toContain('Back')
    w.unmount()
  })

  it('shows a save problem to the user', async () => {
    chatSession.saveError = 'This chat is too large to save. Start a new chat.'
    const w = await mountHistory([entry('c1', 'x')])
    expect(w.get('[data-test=save-error]').text()).toMatch(/too large/i)
    w.unmount()
  })
})

describe('tabs, pinning and the long list', () => {
  const many = Array.from({ length: 8 }, (_, i) => entry(`c${i}`, `Chat ${i}`))

  it('shows five chats and expands to all of them', async () => {
    const w = await mountHistory(many)
    expect(w.findAll('.hist-item')).toHaveLength(5)
    await w.get('[data-test=view-all]').trigger('click')
    expect(w.findAll('.hist-item')).toHaveLength(8)
    expect(w.get('[data-test=view-all]').text()).toMatch(/show fewer/i)
    w.unmount()
  })

  it('pins a chat from its menu, and the Pinned tab lists only pinned chats', async () => {
    const w = await mountHistory([entry('c1', 'First'), entry('c2', 'Second')])
    await openMenu(w, 1)
    await w.get('[data-test=pin]').trigger('click')
    await settle()
    expect(JSON.parse(localStorage.getItem('rag_pinned_chats:usr_a'))).toEqual(['c2'])
    await w.get('[data-test=tab-pinned]').trigger('click')
    const rows = w.findAll('.hist-item')
    expect(rows).toHaveLength(1)
    expect(rows[0].text()).toContain('Second')
    w.unmount()
  })

  it('explains an empty Pinned tab', async () => {
    const w = await mountHistory([entry('c1', 'First')])
    await w.get('[data-test=tab-pinned]').trigger('click')
    expect(w.get('[data-test=empty-pinned]').text()).toMatch(/pin a chat/i)
    w.unmount()
  })

  it('says plainly that sharing is not available instead of showing a fake list', async () => {
    const w = await mountHistory([entry('c1', 'First')])
    await w.get('[data-test=tab-shared]').trigger('click')
    expect(w.get('[data-test=empty-shared]').text()).toMatch(/isn't available/i)
    expect(w.findAll('.hist-item')).toHaveLength(0)
    w.unmount()
  })

  it("keeps one account's pins away from another's", async () => {
    localStorage.setItem('rag_pinned_chats:usr_a', JSON.stringify(['c1']))
    auth.user = { user_id: 'usr_b' }
    const w = await mountHistory([entry('c1', 'First')])
    await w.get('[data-test=tab-pinned]').trigger('click')
    expect(w.findAll('.hist-item')).toHaveLength(0)
    w.unmount()
  })
})

describe('opening and starting chats', () => {
  it('opens the clicked chat and tells the screen to refresh', async () => {
    api.getConversation.mockResolvedValue({ id: 'c1', title: 'First', messages: [{ id: 1, role: 'user', text: 'hello' }], collection_id: '', document_id: '' })
    const w = await mountHistory([entry('c1', 'First')])
    await w.get('[data-test=open]').trigger('click')
    await settle()
    expect(api.getConversation).toHaveBeenCalledWith('c1')
    expect(chat.messages[0].text).toBe('hello')
    expect(w.emitted('switched')).toHaveLength(1)
    w.unmount()
  })

  it('disables New chat when there is nothing to leave', async () => {
    const w = await mountHistory([])
    expect(w.get('[data-test=new-chat]').attributes('disabled')).toBeDefined()
    chat.addUserMessage('something')
    await settle()
    expect(w.get('[data-test=new-chat]').attributes('disabled')).toBeUndefined()
    w.unmount()
  })

  it('locks switching while an answer is being generated, with the reason', async () => {
    const w = await mountHistory([entry('c1', 'First'), entry('c2', 'Second')])
    chatSession.currentId = 'c1'
    chat.addUserMessage('q')
    chat.addLoadingBot('q')
    chatSession.liveRun.loading = true
    await settle()
    const newBtn = w.get('[data-test=new-chat]')
    expect(newBtn.attributes('disabled')).toBeDefined()
    expect(newBtn.attributes('title')).toMatch(/wait for the answer/i)
    const opens = w.findAll('[data-test=open]')
    expect(opens[1].attributes('disabled')).toBeDefined() // another chat: locked
    expect(opens[0].attributes('disabled')).toBeUndefined() // the one on screen: still fine
    chatSession.liveRun.loading = false
    w.unmount()
  })
})

describe('renaming and deleting', () => {
  it('renames on Enter and sends the trimmed title', async () => {
    api.updateConversation.mockResolvedValue(entry('c1', 'Better name'))
    const w = await mountHistory([entry('c1', 'First')])
    await openMenu(w)
    await w.get('[data-test=rename]').trigger('click')
    await settle()
    const input = w.get('[data-test=rename-input]')
    await input.setValue('  Better name ')
    await input.trigger('keydown', { key: 'Enter' })
    await settle()
    expect(api.updateConversation).toHaveBeenCalledWith('c1', { title: 'Better name' })
    expect(w.text()).toContain('Better name')
    w.unmount()
  })

  it('cancels a rename on Escape without calling the server', async () => {
    const w = await mountHistory([entry('c1', 'First')])
    await openMenu(w)
    await w.get('[data-test=rename]').trigger('click')
    await settle()
    await w.get('[data-test=rename-input]').setValue('changed')
    await w.get('[data-test=rename-input]').trigger('keydown', { key: 'Escape' })
    await settle()
    expect(api.updateConversation).not.toHaveBeenCalled()
    expect(w.text()).toContain('First')
    w.unmount()
  })

  it('asks before deleting, and does nothing on cancel', async () => {
    const w = await mountHistory([entry('c1', 'First')])
    await openMenu(w)
    await w.get('[data-test=delete]').trigger('click')
    expect(w.get('[role=alert]').text()).toMatch(/delete this chat/i)
    expect(api.deleteConversation).not.toHaveBeenCalled()
    await w.get('[data-test=cancel-delete]').trigger('click')
    expect(api.deleteConversation).not.toHaveBeenCalled()
    expect(w.text()).toContain('First')
    w.unmount()
  })

  it('deletes after confirmation and removes it from the list', async () => {
    api.deleteConversation.mockResolvedValue({})
    const w = await mountHistory([entry('c1', 'First'), entry('c2', 'Second')])
    await openMenu(w)
    await w.get('[data-test=delete]').trigger('click')
    await w.get('[data-test=confirm-delete]').trigger('click')
    await settle()
    expect(api.deleteConversation).toHaveBeenCalledWith('c1')
    expect(w.findAll('.hist-item')).toHaveLength(1)
    expect(w.text()).not.toContain('First')
    w.unmount()
  })

  it('reports a failed delete and keeps the chat', async () => {
    api.deleteConversation.mockRejectedValue(new Error('boom'))
    const w = await mountHistory([entry('c1', 'First')])
    await openMenu(w)
    await w.get('[data-test=delete]').trigger('click')
    await w.get('[data-test=confirm-delete]').trigger('click')
    await settle()
    expect(w.get('[data-test=save-error]').text()).toMatch(/could not delete/i)
    expect(w.text()).toContain('First')
    w.unmount()
  })
})
