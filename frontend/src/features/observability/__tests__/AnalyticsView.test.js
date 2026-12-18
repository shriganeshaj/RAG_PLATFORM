import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'

// Canvas is not available under jsdom, and chart rendering is not what is tested.
vi.mock('vue-chartjs', () => ({
  Bar: { render: () => null }, Line: { render: () => null }, Doughnut: { render: () => null },
}))
vi.mock('@/api/client', () => ({
  default: {
    analyticsOverview: vi.fn(), analyticsUsers: vi.fn(), analyticsUser: vi.fn(),
    analyticsRequests: vi.fn(), analyticsSessions: vi.fn(), analyticsFeatures: vi.fn(),
    analyticsErrors: vi.fn(), analyticsFeedback: vi.fn(), analyticsEndpoints: vi.fn(),
    analyticsActivity: vi.fn(), analyticsRag: vi.fn(), analyticsHealth: vi.fn(),
  },
}))

import api from '@/api/client'
import { httpError, settle } from '@/__tests__/helpers'
import AnalyticsView from '@/features/observability/views/AnalyticsView.vue'

const PARAM_METHODS = [
  'analyticsOverview', 'analyticsUsers', 'analyticsRequests', 'analyticsSessions', 'analyticsFeatures',
  'analyticsErrors', 'analyticsFeedback', 'analyticsEndpoints', 'analyticsActivity', 'analyticsRag',
]

const bucket = (b, extra) => ({ bucket: b, ...extra })

function seed() {
  api.analyticsOverview.mockResolvedValue({
    users: { total_users: 41, active_users: 9, dau: 3, wau: 6, mau: 8, new_users: 2, returning_users: 7, inactive_users: 32 },
    requests: { total_requests: 321, successful_requests: 300, failed_requests: 21, success_rate: 93.5, error_rate: 6.5, avg_latency_ms: 120 },
    sessions: { total_sessions: 17, total_chats: 55 },
    errors: {},
    charts: {
      requests_over_time: [bucket('2026-10-12', { requests: 5, avg_latency_ms: 100 }), bucket('2026-10-13', { requests: 8, avg_latency_ms: 140 })],
      active_users_over_time: [bucket('2026-10-12', { active_users: 2 })],
      sessions_over_time: [bucket('2026-10-12', { sessions: 3 })],
      errors_over_time: [bucket('2026-10-12', { errors: 1 })],
    },
  })
  api.analyticsUsers.mockResolvedValue({
    top_by_requests: [{ user_id: 'usr_a', email: 'a@example.com', request_count: 12 }],
    top_by_sessions: [{ user_id: 'usr_a', email: 'a@example.com', session_count: 4 }],
    users: [
      { user_id: 'usr_a', email: 'a@example.com', is_admin: true, request_count: 12, session_count: 4, created_at: '2026-10-01T00:00:00Z', last_active_at: '2026-10-13T10:00:00Z' },
    ],
  })
  api.analyticsRequests.mockResolvedValue({
    totals: { total_requests: 321, successful_requests: 300, failed_requests: 21, success_rate: 93.5, error_rate: 6.5, avg_latency_ms: 120, p50_latency_ms: 90, p95_latency_ms: 400, p99_latency_ms: 800, requests_per_minute: 1.5 },
    by_endpoint: [{ key: '/api/chat', count: 200 }],
    by_status_code: [{ key: '200', count: 300 }, { key: '404', count: 5 }, { key: '500', count: 16 }],
    slowest_requests: [{ request_id: 'req_1', latency_ms: 900, method: 'POST', endpoint: '/api/chat', status_code: 200, user_id: 'usr_a', timestamp: '2026-10-13T10:00:00Z', trace_id: 'trace_abcdefghijkl' }],
  })
  api.analyticsSessions.mockResolvedValue({
    totals: { total_sessions: 17, active_sessions: 2, avg_session_duration_seconds: 125, avg_requests_per_session: 3, avg_chats_per_session: 2 },
  })
  api.analyticsFeatures.mockResolvedValue({
    features: [{ feature: 'chat', usage_count: 50, unique_users: 6, adoption_percent: 40 }],
    over_time: [{ bucket: '2026-10-12', feature: 'chat', count: 5 }, { bucket: '2026-10-13', feature: 'upload', count: 2 }],
  })
  api.analyticsErrors.mockResolvedValue({
    totals: { total_errors: 21, error_rate: 6.5, by_endpoint: [{ key: '/api/chat', count: 21 }], by_type: [{ key: 'TimeoutError', count: 21 }] },
    top_errors: [{ error_type: 'TimeoutError', message: 'LLM timed out', count: 21, affected_users: 3 }],
    recent: [{ error_id: 'err_1', timestamp: '2026-10-13T10:00:00Z', error_type: 'TimeoutError', severity: 'CRITICAL', endpoint: '/api/chat', message: 'LLM timed out', user_id: 'usr_a', request_id: 'req_1', trace_id: 'trace_abcdefghijkl', langfuse_url: 'https://lf.example/trace/1' }],
  })
  api.analyticsFeedback.mockResolvedValue({
    totals: { total_feedback: 4, positive_feedback: 3, negative_feedback: 1, positive_percent: 75, negative_percent: 25, feedback_rate: 10 },
    over_time: [bucket('2026-10-12', { positive: 3, negative: 1 })],
    recent: [{ feedback_id: 'fb_1', timestamp: '2026-10-13T10:00:00Z', is_positive: true, rating: 5, feedback: 'Great', user_id: 'usr_a', request_id: 'req_1', trace_id: 'trace_abcdefghijkl' }],
  })
  api.analyticsEndpoints.mockResolvedValue({
    slowest_endpoint: { endpoint: '/api/chat', p95_latency_ms: 400 },
    most_errors_endpoint: { endpoint: '/api/chat', failure_count: 21 },
    endpoints: [{ endpoint: '/api/chat', request_count: 200, failure_count: 21, error_rate: 10.5, avg_latency_ms: 120, p50_latency_ms: 90, p95_latency_ms: 400, p99_latency_ms: 800 }],
  })
  api.analyticsActivity.mockResolvedValue({
    totals: [{ event_type: 'chat_message', count: 55, unique_users: 6 }],
    events: [{ event_id: 'ev_1', timestamp: '2026-10-13T10:00:00Z', event_type: 'chat_message', feature: 'chat', user_id: 'usr_a', event_data: '{"q":1}', trace_id: 'trace_abcdefghijkl' }],
  })
  api.analyticsRag.mockResolvedValue({
    query_count: 55, answers_generated: 50, answers_failed: 5, success_rate: 90.9, chats_completed: 50, note: 'RAG note text.',
    stage_latency: { avg_retrieval_ms: 80, avg_rerank_ms: 40, avg_generation_ms: 2000, avg_evaluation_ms: 300, rerank_usage_percent: 60, avg_retrieved_count: 8 },
  })
  api.analyticsHealth.mockResolvedValue({
    telemetry: { running: true, queue_depth: 0, written: 900, dropped: 1, failed_flushes: 0, last_error: 'disk full' },
  })
  api.analyticsUser.mockResolvedValue({
    user_id: 'usr_a', email: 'a@example.com', session_count: 4, chat_count: 9, document_upload_count: 2, feedback_count: 1, error_count: 3,
    last_active_at: '2026-10-13T10:00:00Z', requests: { total_requests: 12, avg_latency_ms: 130 },
    features: [{ feature: 'chat', count: 9 }],
    recent_activity: [{ event_id: 'ev_1', timestamp: '2026-10-13T10:00:00Z', event_type: 'chat_message', trace_id: 'trace_abcdefghijkl' }],
  })
}

async function mountView() {
  const w = mount(AnalyticsView)
  await settle()
  return w
}

beforeEach(seed)

describe('AnalyticsView', () => {
  it('loads every section once, with the same date range, on mount', async () => {
    const w = await mountView()
    const params = api.analyticsOverview.mock.calls[0][0]
    expect(params.start_date).toMatch(/^\d{4}-\d{2}-\d{2}$/)
    expect(params.end_date).toMatch(/^\d{4}-\d{2}-\d{2}$/)
    for (const m of PARAM_METHODS) {
      expect(api[m], m).toHaveBeenCalledTimes(1)
      expect(api[m], m).toHaveBeenCalledWith(params)
    }
    expect(api.analyticsHealth).toHaveBeenCalledTimes(1)
    expect(api.analyticsHealth).toHaveBeenCalledWith()
    expect(w.text()).toContain('Application Analytics')
    expect(w.text()).not.toContain('Loading analytics')
  })

  it('renders each section from its endpoint', async () => {
    const w = await mountView()
    const text = w.text()
    expect(text).toContain('321')                    // overview / requests
    expect(text).toContain('a@example.com')          // users
    expect(text).toContain('Slowest endpoint:')      // requests
    expect(text).toContain('/api/chat')
    expect(text).toContain('2m 5s')                  // features: session duration
    expect(text).toContain('chat_message')           // activity
    expect(text).toContain('RAG note text.')         // health
    expect(text).toContain('Last telemetry error: disk full')
    expect(text).toContain('LLM timed out')          // errors
    expect(text).toContain('positive (5)')           // feedback
    expect(w.findAll('section')).toHaveLength(8)
  })

  it('shows only the active section and switches on tab click', async () => {
    const w = await mountView()
    const hidden = () => w.findAll('section').map((s) => (s.attributes('style') || '').includes('display: none'))
    expect(hidden().filter((h) => !h)).toHaveLength(1)
    const tabs = w.findAll('.tab')
    expect(tabs).toHaveLength(8)
    expect(tabs[0].classes()).toContain('tab-active')
    await tabs[5].trigger('click')
    expect(tabs[5].classes()).toContain('tab-active')
    expect(hidden()[5]).toBe(false)
    expect(hidden()[0]).toBe(true)
  })

  it('reloads with the chosen preset and with a custom range', async () => {
    const w = await mountView()
    const presets = w.findAll('.preset')
    expect(presets).toHaveLength(5)
    expect(presets[2].classes()).toContain('preset-active')   // 7d by default
    await presets[0].trigger('click')                         // today
    await settle()
    expect(api.analyticsOverview).toHaveBeenCalledTimes(2)
    const today = api.analyticsOverview.mock.calls[1][0]
    expect(today.start_date).toBe(today.end_date)
    expect(presets[0].classes()).toContain('preset-active')

    const input = w.findAll('input.date-input')[0]
    await input.setValue('2026-10-01')
    await settle()
    expect(api.analyticsOverview).toHaveBeenCalledTimes(3)
    expect(api.analyticsOverview.mock.calls[2][0].start_date).toBe('2026-10-01')
    expect(w.findAll('.preset-active')).toHaveLength(0)
  })

  it('refreshes from the header button', async () => {
    const w = await mountView()
    await w.get('.page-head .btn-ghost').trigger('click')
    await settle()
    expect(api.analyticsOverview).toHaveBeenCalledTimes(2)
    expect(api.analyticsHealth).toHaveBeenCalledTimes(2)
  })

  it('opens and closes the user drill-down', async () => {
    const w = await mountView()
    await w.findAll('.btn-link').find((b) => b.text() === 'Drill down').trigger('click')
    await settle()
    expect(api.analyticsUser).toHaveBeenCalledWith('usr_a', api.analyticsOverview.mock.calls[0][0])
    const drawer = w.get('.drawer')
    expect(drawer.text()).toContain('a@example.com')
    expect(drawer.text()).toContain('Features used')
    await w.get('.drawer-head .icon-btn').trigger('click')
    expect(w.find('.drawer').exists()).toBe(false)
  })

  it('tells a non-admin that analytics needs admin access', async () => {
    api.analyticsOverview.mockRejectedValue(httpError(403))
    const w = await mountView()
    expect(w.get('.error-banner').text()).toContain('Analytics requires admin access')
  })

  it('shows the server message when loading fails', async () => {
    api.analyticsUsers.mockRejectedValue(httpError(500, 'boom'))
    const w = await mountView()
    expect(w.get('.error-banner').text()).toContain('boom')
  })
})
