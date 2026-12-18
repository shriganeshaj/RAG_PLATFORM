import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'

// Canvas is not available under jsdom, and chart rendering is not what is tested.
vi.mock('vue-chartjs', () => ({ Bar: { render: () => null }, Line: { render: () => null } }))
vi.mock('@/api/admin', () => ({ adminApi: { overview: vi.fn() } }))

import { adminApi } from '@/api/admin'
import AdminOverview from '@/features/admin/views/AdminOverview.vue'
import DonutChart from '@/features/admin/components/DonutChart.vue'
import Sparkline from '@/features/admin/components/Sparkline.vue'
import { PLATFORM_CAPS, settle, signInAs, stubs } from '@/__tests__/helpers'

const stage = (n, p50, p95) => ({ n, mean: p50, p50, p95, p99: p95 })

const overview = (over = {}) => ({
  scope: 'platform', tenant_id: null, window_days: 7, generated_at: '2026-10-13T10:00:00+00:00',
  users: { total: 12, active_accounts: 11, disabled: 1, active_last_24h: 4, active_last_7d: 9, by_role: {} },
  documents: { total: 20, indexed: 17, processing: 1, failed: 0, failure_rate: 0, running_jobs: 0 },
  chat: {
    requests: 100, blocked: 4, source: 'traces', truncated: false,
    daily: [
      { date: '2026-10-12', requests: 40, blocked: 2, faithfulness: 0.9, ndcg: 0.7, generation_p95_ms: 4000 },
      { date: '2026-10-13', requests: 60, blocked: 2, faithfulness: 0.95, ndcg: 0.8, generation_p95_ms: 5000 },
    ],
  },
  latency: {
    available: true, reason: null, samples: 100, truncated: false,
    stages: { retrieval: stage(100, 80, 210), rerank: stage(100, 400, 900), generation: stage(100, 2000, 5200) },
  },
  quality: {
    available: true, answers: 100, evaluated: 100, faithfulness: 0.93, context_precision: 0.8, context_recall: 0.7,
    answer_relevance: 0.88, hit_rate: 0.9, mrr: 0.8, ndcg: 0.8, block_rate: 0.04, hallucination_rate: 0.02,
    evaluation_failure_rate: 0, faithfulness_buckets: { high: 80, medium: 18, low: 2 },
  },
  sources: [
    { collection_id: 'c1', name: 'HR policies', documents: 10, chunks: 200 },
    { collection_id: 'c2', name: 'Runbooks', documents: 5, chunks: 90 },
  ],
  health: { available: true, status: 'ok', components: { metadata_db: 'ok', vector_store: 'ok' }, degraded: [], checked_at: '2026-10-13T10:00:00+00:00' },
  platform: { available: true, requests: { total_requests: 9, error_rate: 0, p50_latency_ms: 1, p95_latency_ms: 2, p99_latency_ms: 3 }, errors: [] },
  ...over,
})

beforeEach(() => signInAs(PLATFORM_CAPS))

const mountOverview = async (body) => {
  adminApi.overview.mockResolvedValue(body)
  const w = mount(AdminOverview, stubs)
  await settle()
  return w
}

describe('Sparkline', () => {
  it('draws a trend from two or more measured points', () => {
    const w = mount(Sparkline, { props: { values: [1, 3, 2] } })
    expect(w.find('[data-test=sparkline]').exists()).toBe(true)
  })

  it('draws nothing for a single point or for no measurements: that is not a trend', () => {
    expect(mount(Sparkline, { props: { values: [5] } }).find('[data-test=sparkline]').exists()).toBe(false)
    expect(mount(Sparkline, { props: { values: [null, null, 4] } }).find('[data-test=sparkline]').exists()).toBe(false)
  })

  it('leaves a gap for an unmeasured day instead of drawing it as zero', () => {
    const d = mount(Sparkline, { props: { values: [1, 2, null, 3, 4] } }).findAll('path')[1].attributes('d')
    expect((d.match(/M/g) || []).length).toBe(2) // two separate runs
  })
})

describe('DonutChart', () => {
  it('shows each share of the total and the total itself', () => {
    const w = mount(DonutChart, {
      props: { caption: 'Evaluations', segments: [{ label: 'Good', value: 75, tone: 'good' }, { label: 'Bad', value: 25, tone: 'bad' }] },
    })
    expect(w.text()).toContain('100')
    expect(w.text()).toContain('75.0%')
    expect(w.text()).toContain('25.0%')
  })

  it('shows dashes, not 0%, when there is nothing to split', () => {
    const w = mount(DonutChart, { props: { segments: [{ label: 'Good', value: 0, tone: 'good' }] } })
    expect(w.text()).not.toContain('0.0%')
    expect(w.find('.adm-donut-total').text()).toBe('—')
  })
})

describe('Overview dashboard panels', () => {
  it('lists the knowledge bases the API returned as the top data sources', async () => {
    const w = await mountOverview(overview())
    const text = w.text()
    expect(text).toContain('HR policies')
    expect(text).toContain('Runbooks')
  })

  it('computes the answer pass rate from allowed over answered', async () => {
    const w = await mountOverview(overview())
    const tile = w.findAll('.adm-stat').find((t) => t.text().includes('Answer pass rate'))
    expect(tile.find('.adm-stat-value').text()).toBe('96.0%')
  })

  it('shows a dash, not 0%, for the pass rate when nothing was asked', async () => {
    const w = await mountOverview(overview({ chat: { requests: 0, blocked: 0, source: 'traces', truncated: false, daily: [] } }))
    const tile = w.findAll('.adm-stat').find((t) => t.text().includes('Answer pass rate'))
    expect(tile.find('.adm-stat-value').text()).toBe('—')
  })

  it('marks each pipeline stage from what was measured', async () => {
    const w = await mountOverview(overview({
      documents: { total: 20, indexed: 15, processing: 0, failed: 5, failure_rate: 0.25, running_jobs: 0 },
      health: { available: true, status: 'degraded', components: { vector_store: 'down' }, degraded: ['vector_store'], checked_at: '2026-10-13T10:00:00+00:00' },
      latency: { available: true, reason: null, samples: 100, truncated: false, stages: { retrieval: stage(100, 80, 210) } },
    }))
    const steps = w.findAll('.adm-pipe-step').map((s) => s.text())
    expect(steps[0]).toContain('Warning')          // ingestion: documents failed
    expect(steps[1]).toContain('Down')             // indexing: vector store down
    expect(steps[2]).toContain('Healthy')          // retrieval: measured
    expect(steps[3]).toContain('No data')          // generation: never measured, not "healthy"
  })

  it('raises alerts only for conditions the data shows', async () => {
    const calm = await mountOverview(overview())
    expect(calm.find('[data-test=no-alerts]').exists()).toBe(true)

    const w = await mountOverview(overview({
      documents: { total: 20, indexed: 17, processing: 0, failed: 3, failure_rate: 0.15, running_jobs: 0 },
      health: { available: true, status: 'degraded', components: { vector_store: 'down' }, degraded: ['vector_store'], checked_at: '2026-10-13T10:00:00+00:00' },
    }))
    const text = w.get('[data-test=alerts]').text()
    expect(text).toContain('vector store is not responding')
    expect(text).toContain('3 documents failed to ingest')
  })

  it('splits evaluated answers into grounded / partly / low faithfulness', async () => {
    const w = await mountOverview(overview())
    const text = w.text()
    expect(text).toContain('80.0%')
    expect(text).toContain('18.0%')
    expect(text).toContain('2.0%')
  })

  it('explains, rather than draws, panels that depend on evaluation when none ran', async () => {
    const w = await mountOverview(overview({
      quality: { available: false, reason: 'No answers in this window were evaluated.', answers: 3, evaluated: 0 },
    }))
    expect(w.findAll('[data-test=unavailable]').length).toBeGreaterThanOrEqual(3)
    expect(w.text()).not.toContain('Hallucination rate')
  })
})
