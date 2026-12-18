import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { streamChat } from '@/api/chatStream'
import MessageBadges from '@/features/chat/components/MessageBadges.vue'
import { renderMarkdown } from '@/features/chat/markdown'
import { useChatStore } from '@/stores/chat'

// ── streamChat understands the `replace` frame ────────────────────────────────

function sse(...frames) {
  const text = frames.map(([event, data]) => `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`).join('')
  const bytes = new TextEncoder().encode(text)
  let sent = false
  return {
    ok: true, status: 200,
    body: { getReader: () => ({ read: async () => (sent ? { done: true } : ((sent = true), { done: false, value: bytes })) }) },
  }
}

describe('streamChat: replace frame', () => {
  beforeEach(() => { globalThis.fetch = vi.fn() })
  afterEach(() => { delete globalThis.fetch })

  it('hands the corrected text to onReplace, between deltas and done', async () => {
    fetch.mockResolvedValue(sse(
      ['delta', { text: 'key AKIA' }], ['replace', { text: 'key [redacted aws access key]', reason: 'output_guardrail' }],
      ['done', { provisional: true, claim_verified: false }],
    ))
    const seen = []
    await new Promise((resolve) => {
      streamChat({ query: 'q', collection_id: 'c' }, {
        onDelta: () => seen.push('delta'), onReplace: (d) => seen.push(['replace', d.text]),
        onDone: (d) => { seen.push(['done', d.provisional, d.claim_verified]); resolve() },
      })
    })
    expect(seen).toEqual(['delta', ['replace', 'key [redacted aws access key]'], ['done', true, false]])
  })

  it('surfaces a guardrail refusal (422) with the server message', async () => {
    fetch.mockResolvedValue({ ok: false, status: 422, json: async () => ({ detail: 'Your question is too long. Please shorten it and try again.' }) })
    const err = await new Promise((resolve) => streamChat({ query: 'q', collection_id: 'c' }, { onError: resolve }))
    expect(err.detail).toMatch(/too long/)
  })
})

// ── the store replaces, never appends, and remembers it ───────────────────────

describe('chat store', () => {
  it('replaces the whole text and marks the answer corrected', () => {
    const store = useChatStore()
    store.addUserMessage('q')
    const id = store.addLoadingBot('q')
    store.startBotStream(id, 't1', 'auto')
    store.appendBotDelta(id, 'secret AKIAIOSFODNN7EXAMPLE')
    store.replaceBotText(id, 'secret [redacted aws access key]')
    const msg = store.messages.find((m) => m.id === id)
    expect(msg.text).toBe('secret [redacted aws access key]')
    expect(msg.corrected).toBe(true)
  })

  it('keeps provisional and claim-verified from the done frame', () => {
    const store = useChatStore()
    store.addUserMessage('q')
    const id = store.addLoadingBot('q')
    store.startBotStream(id, 't1', 'auto')
    store.setBotExtras(id, { provisional: true, claimVerified: false })
    const msg = store.messages.find((m) => m.id === id)
    expect([msg.provisional, msg.claimVerified]).toEqual([true, false])
  })
})

// ── the card does not present a streamed answer as verified ───────────────────

describe('MessageBadges', () => {
  const base = { traceId: 'trace_abcdef12', text: 'a', streaming: false }

  it('says a streamed answer was not claim-verified', () => {
    const w = mount(MessageBadges, { props: { msg: { ...base, provisional: true } } })
    expect(w.find('[data-test=badge-unverified]').exists()).toBe(true)
  })

  it('does not say it for a grounded (verified) answer, a refusal or while streaming', () => {
    expect(mount(MessageBadges, { props: { msg: { ...base, provisional: true, grounding: { verified: true, claim_count: 1, supported_claim_count: 1 } } } }).find('[data-test=badge-unverified]').exists()).toBe(false)
    expect(mount(MessageBadges, { props: { msg: { ...base, provisional: true, noAnswer: true } } }).find('[data-test=badge-unverified]').exists()).toBe(false)
    expect(mount(MessageBadges, { props: { msg: { ...base, provisional: true, streaming: true } } }).find('[data-test=badge-unverified]').exists()).toBe(false)
  })

  it('tells the reader when a safety check edited the answer', () => {
    const w = mount(MessageBadges, { props: { msg: { ...base, corrected: true } } })
    expect(w.get('[data-test=badge-corrected]').text()).toContain('Edited by safety check')
  })
})

// ── rendering is a second line of defence ─────────────────────────────────────

describe('renderMarkdown', () => {
  it('drops remote images, which could carry data out in their address', () => {
    const html = renderMarkdown('![x](https://evil.example/p?q=secret) text')
    expect(html).not.toContain('evil.example')
    expect(html).toContain('text')
  })

  it('keeps ordinary links but makes them safe to open', () => {
    const html = renderMarkdown('[policy](https://intranet.mkcl.org/p)')
    expect(html).toContain('href="https://intranet.mkcl.org/p"')
    expect(html).toContain('rel="noopener noreferrer"')
  })

  it('removes script and javascript: links', () => {
    expect(renderMarkdown('<script>alert(1)</script> hello')).not.toMatch(/<script/i)
    const link = renderMarkdown('see [x](javascript:alert(1)) now')
    expect(link).not.toMatch(/javascript:/i)
    expect(link).toContain('x')
  })
})
