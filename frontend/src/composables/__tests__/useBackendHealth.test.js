import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { flushPromises } from '@vue/test-utils'
import axios from 'axios'
import { useBackendHealth } from '../useBackendHealth'
import { withSetup } from './withSetup'

beforeEach(() => {
  vi.useFakeTimers()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('useBackendHealth', () => {
  it('probes GET /api/health on mount and reports ok', async () => {
    const get = vi.spyOn(axios, 'get').mockResolvedValue({ data: {} })
    const { result, wrapper } = withSetup(useBackendHealth)
    expect(result.backendOk.value).toBe(false) // not known until the first answer
    await flushPromises()
    expect(get).toHaveBeenCalledWith('/api/health')
    expect(result.backendOk.value).toBe(true)
    wrapper.unmount()
  })

  it('reports not-ok when the request fails, and recovers on a later poll', async () => {
    const get = vi.spyOn(axios, 'get').mockRejectedValue(new Error('down'))
    const { result, wrapper } = withSetup(useBackendHealth)
    await flushPromises()
    expect(result.backendOk.value).toBe(false)

    get.mockResolvedValue({ data: {} })
    await vi.advanceTimersByTimeAsync(15000)
    expect(result.backendOk.value).toBe(true)

    get.mockRejectedValue(new Error('down again'))
    await vi.advanceTimersByTimeAsync(15000)
    expect(result.backendOk.value).toBe(false)
    wrapper.unmount()
  })

  it('polls every 15 seconds', async () => {
    const get = vi.spyOn(axios, 'get').mockResolvedValue({ data: {} })
    const { wrapper } = withSetup(useBackendHealth)
    await vi.advanceTimersByTimeAsync(14999)
    expect(get).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(1)
    expect(get).toHaveBeenCalledTimes(2)
    await vi.advanceTimersByTimeAsync(15000)
    expect(get).toHaveBeenCalledTimes(3)
    wrapper.unmount()
  })

  it('clears its timer on unmount', async () => {
    const get = vi.spyOn(axios, 'get').mockResolvedValue({ data: {} })
    const { wrapper } = withSetup(useBackendHealth)
    await flushPromises()
    expect(vi.getTimerCount()).toBe(1)
    wrapper.unmount()
    expect(vi.getTimerCount()).toBe(0)
    await vi.advanceTimersByTimeAsync(60000)
    expect(get).toHaveBeenCalledTimes(1)
  })
})
