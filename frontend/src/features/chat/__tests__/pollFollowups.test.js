import { describe, it, expect, vi } from 'vitest'
import { pollFollowups } from '../composables/pollFollowups'

const instant = () => Promise.resolve()
const flush = async () => { for (let i = 0; i < 20; i++) await Promise.resolve() }

describe('pollFollowups', () => {
  it('retries while pending, then delivers the suggestions once', async () => {
    const fetch = vi.fn()
      .mockResolvedValueOnce({ status: 'pending', followups: [] })
      .mockResolvedValueOnce({ status: 'pending', followups: [] })
      .mockResolvedValueOnce({ status: 'ready', followups: ['a?', 'b?'] })
    const got = vi.fn()
    pollFollowups(fetch, got, { sleep: instant })
    await flush()
    expect(fetch).toHaveBeenCalledTimes(3)
    expect(got).toHaveBeenCalledOnce()
    expect(got).toHaveBeenCalledWith(['a?', 'b?'])
  })

  it.each(['skipped', 'failed'])('stops quietly on %s without showing anything', async (status) => {
    const fetch = vi.fn().mockResolvedValue({ status, followups: [] })
    const got = vi.fn()
    pollFollowups(fetch, got, { sleep: instant })
    await flush()
    expect(fetch).toHaveBeenCalledOnce()
    expect(got).not.toHaveBeenCalled()
  })

  it('gives up on 404 (unknown to this server) instead of polling forever', async () => {
    const fetch = vi.fn().mockRejectedValue({ response: { status: 404 } })
    pollFollowups(fetch, vi.fn(), { sleep: instant })
    await flush()
    expect(fetch).toHaveBeenCalledOnce()
  })

  it('is bounded: stops after the last delay if it is still pending', async () => {
    const fetch = vi.fn().mockResolvedValue({ status: 'pending' })
    pollFollowups(fetch, vi.fn(), { delays: [1, 1, 1], sleep: instant })
    await flush()
    expect(fetch).toHaveBeenCalledTimes(3)
  })

  it('stops when cancelled', async () => {
    const fetch = vi.fn().mockResolvedValue({ status: 'pending' })
    const cancel = pollFollowups(fetch, vi.fn(), { sleep: instant, delays: [1, 1, 1, 1] })
    cancel()
    await flush()
    expect(fetch).not.toHaveBeenCalled()
  })
})
