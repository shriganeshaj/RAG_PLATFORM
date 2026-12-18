import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'

// Canvas is not available under jsdom, and chart rendering is not what is tested.
vi.mock('vue-chartjs', () => ({ Bar: { render: () => null }, Line: { render: () => null } }))
vi.mock('@/api/admin', () => ({
  adminApi: {
    capabilities: vi.fn(), overview: vi.fn(), observability: vi.fn(), documents: vi.fn(), evaluations: vi.fn(),
    evaluation: vi.fn(), audit: vi.fn(), verifyAudit: vi.fn(), config: vi.fn(), mcpThresholds: vi.fn(),
    setMcpThresholds: vi.fn(),
  },
}))

import { adminApi } from '@/api/admin'
import { useAdminCapsStore } from '@/stores/adminCaps'
import AdminAudit from '@/features/admin/views/AdminAudit.vue'
import AdminConfig from '@/features/admin/views/AdminConfig.vue'
import AdminLayout from '@/features/admin/views/AdminLayout.vue'
import AdminOverview from '@/features/admin/views/AdminOverview.vue'
import AdminRag from '@/features/admin/views/AdminRag.vue'
import { PLATFORM_CAPS, TENANT_ADMIN_CAPS, httpError, settle, signInAs, stubs } from '@/__tests__/helpers'

const stage = (n, p50, p95, p99) => ({ n, mean: p50, p50, p95, p99 })

const overview = (over = {}) => ({
  scope: 'tenant', tenant_id: 'tenant_a', window_days: 7, generated_at: '2026-10-13T10:00:00+00:00',
  users: { total: 12, active_accounts: 11, disabled: 1, active_last_24h: 4, active_last_7d: 9, by_role: {} },
  documents: { total: 20, indexed: 17, processing: 1, failed: 2, failure_rate: 0.1, running_jobs: 1 },
  chat: { requests: 120, blocked: 6, source: 'traces', truncated: false, daily: [{ date: '2026-10-13', requests: 120, blocked: 6 }] },
  latency: {
    available: true, reason: null, samples: 120, truncated: false,
    stages: { retrieval: stage(120, 80, 210, 300), rerank: stage(120, 400, 900, 1200), generation: stage(120, 2000, 5200, 8100) },
  },
  quality: {
    available: true, answers: 120, evaluated: 100, faithfulness: 0.91, context_precision: 0.8, context_recall: 0.7,
    answer_relevance: 0.88, hit_rate: 0.9, mrr: 0.8, ndcg: 0.8, block_rate: 0.05, hallucination_rate: 0.03,
    evaluation_failure_rate: 0,
  },
  health: { available: true, status: 'ok', components: { metadata_db: 'ok', vector_store: 'ok', redis: 'not_configured' }, degraded: [], checked_at: '2026-10-13T10:00:00+00:00' },
  platform: { available: false, reason: 'Platform-wide telemetry and error logs are visible to platform administrators only.' },
  ...over,
})

beforeEach(() => signInAs(TENANT_ADMIN_CAPS))

describe('Overview', () => {
  const mountOverview = async (body) => {
    adminApi.overview.mockResolvedValue(body)
    const w = mount(AdminOverview, stubs)
    await settle()
    return w
  }

  it('shows the figures the API returned', async () => {
    const w = await mountOverview(overview())
    const text = w.text()
    expect(adminApi.overview).toHaveBeenCalledWith(7)
    expect(text).toContain('12')           // total users
    expect(text).toContain('17')           // indexed documents
    expect(text).toContain('5.20 s')       // generation p95
    expect(text).toContain('0.910')        // faithfulness
    expect(text).toContain('All components responding.')
  })

  it('shows dashes, not zeros, for latency that was never measured', async () => {
    const w = await mountOverview(overview({
      chat: { requests: 0, blocked: 0, source: 'traces', truncated: false, daily: [] },
      latency: { available: false, reason: 'No requests in this window.', stages: {}, samples: 0, truncated: false },
    }))
    const tile = w.findAll('.adm-stat').find((t) => t.text().includes('Generation p95'))
    expect(tile.find('.adm-stat-value').text()).toBe('—')
    expect(w.text()).toContain('No chat requests were recorded')
  })

  it('shows the reason when evaluation data is unavailable instead of metrics', async () => {
    const w = await mountOverview(overview({ quality: { available: false, reason: 'No answers in this window were evaluated.', answers: 3, evaluated: 0 } }))
    expect(w.get('[data-test=unavailable]').text()).toContain('No answers in this window were evaluated.')
    expect(w.text()).not.toContain('Hallucination rate')
  })

  it('tells a tenant admin that error logs are platform-only', async () => {
    const w = await mountOverview(overview())
    expect(w.text()).toContain('visible to platform administrators only')
    expect(w.text()).not.toContain('API traffic')
  })

  it('lists recent errors and API traffic for a platform admin', async () => {
    signInAs(PLATFORM_CAPS)
    const w = await mountOverview(overview({
      scope: 'platform',
      platform: {
        available: true,
        requests: { total_requests: 900, error_rate: 2.5, p50_latency_ms: 40, p95_latency_ms: 300, p99_latency_ms: 800 },
        errors: [{ error_id: 'e1', timestamp: '2026-10-13T09:00:00+00:00', endpoint: '/api/chat', error_type: 'LLMTimeout', severity: 'high', message: 'upstream timed out' }],
      },
    }))
    expect(w.text()).toContain('LLMTimeout')
    expect(w.text()).toContain('upstream timed out')
    expect(w.text()).toContain('2.5%')
  })

  it('flags a degraded dependency', async () => {
    const w = await mountOverview(overview({ health: { available: true, status: 'degraded', components: { vector_store: 'down' }, degraded: ['vector_store'], checked_at: '2026-10-13T10:00:00+00:00' } }))
    expect(w.text()).toContain('Degraded: vector_store.')
  })

  it('shows a failure with retry, then loads', async () => {
    adminApi.overview.mockRejectedValueOnce(httpError(500))
    const w = mount(AdminOverview, stubs)
    await settle()
    expect(w.get('[role=alert]').exists()).toBe(true)
    adminApi.overview.mockResolvedValueOnce(overview())
    await w.get('[role=alert] button').trigger('click')
    await settle()
    expect(w.text()).toContain('Total users')
  })

  it('reloads for a different window', async () => {
    const w = await mountOverview(overview())
    await w.get('#ov-days').setValue(30)
    await settle()
    expect(adminApi.overview).toHaveBeenLastCalledWith(30)
  })
})

describe('RAG quality & latency', () => {
  const obs = (over = {}) => ({
    window_days: 7, samples: 100, truncated: false, evaluation_backend: 'inhouse', langfuse: { enabled: false },
    stages: { retrieval: stage(100, 80, 210, 300), generation: stage(100, 2000, 5200, 8100), spellcheck: stage(0, null, null, null) },
    quality: overview().quality, daily: [],
    grounding: { available: false, reason: 'platform-wide' }, errors: { available: false, reason: 'Error telemetry is platform-wide.' },
    ...over,
  })
  const mountRag = async (body = obs()) => {
    adminApi.observability.mockResolvedValue(body)
    adminApi.documents.mockResolvedValue({ collections: [] })
    adminApi.evaluations.mockResolvedValue({ available: false, reason: 'No evaluation reports have been produced yet.', reports: [] })
    const w = mount(AdminRag, stubs)
    await settle()
    return w
  }

  it('shows a stage latency table with p50/p95/p99 and skips unmeasured stages', async () => {
    const w = await mountRag()
    const table = w.get('[data-test=stage-table]').text()
    expect(table).toContain('generation')
    expect(table).toContain('5.20 s')
    expect(table).toContain('8.10 s')
    expect(table).not.toContain('spellcheck')
  })

  it('warns when percentiles cover a truncated window', async () => {
    const w = await mountRag(obs({ truncated: true }))
    expect(w.text()).toMatch(/most recent 100 requests only/)
  })

  it('explains that errors and grounding are platform-only for a tenant admin', async () => {
    const w = await mountRag()
    await w.get('[data-test=tab-errors]').trigger('click')
    expect(w.text()).toContain('Error telemetry is platform-wide.')
  })

  it('does not request benchmark reports for a tenant admin', async () => {
    await mountRag()
    expect(adminApi.evaluations).not.toHaveBeenCalled()
  })

  it('loads and opens benchmark reports for a platform admin', async () => {
    signInAs(PLATFORM_CAPS)
    adminApi.observability.mockResolvedValue(obs())
    adminApi.documents.mockResolvedValue({ collections: [] })
    adminApi.evaluations.mockResolvedValue({
      available: true,
      reports: [{ name: 'smoke.json', label: 'smoke', profile: 'default', finished_at: '2026-10-13', questions: 6, overall: { answer_fact_recall: 1, judge_faithfulness: 0.93, citation_precision: 0.88 } }],
    })
    adminApi.evaluation.mockResolvedValue({
      name: 'smoke.json', label: 'smoke', k: 5, overall_full: { answer_fact_recall: 1, cand_mrr: 0.9 },
      by_category: { factual: { n: 3, answer_fact_recall: 1, answer_accuracy: 1 } },
    })
    const w = mount(AdminRag, stubs)
    await settle()
    await w.get('[data-test=tab-benchmarks]').trigger('click')
    expect(w.get('[data-test=reports]').text()).toContain('0.930')
    await w.get('[data-test=reports] button').trigger('click')
    await settle()
    expect(adminApi.evaluation).toHaveBeenCalledWith('smoke.json')
    expect(w.text()).toContain('factual')
  })

  it('shows the unavailable reason when no reports exist', async () => {
    signInAs(PLATFORM_CAPS)
    const w = await mountRag()
    await w.get('[data-test=tab-benchmarks]').trigger('click')
    expect(w.text()).toContain('No evaluation reports have been produced yet.')
  })
})

describe('Audit log', () => {
  const event = (id, over = {}) => ({
    id, ts: '2026-10-13T09:00:00+00:00', actor_type: 'user', actor_id: 'usr_1', actor_role: 'admin', action: 'user.update',
    target_type: 'user', target_id: 'usr_2', outcome: 'success', ip: '10.0.0.1', detail: { role: 'manager' }, ...over,
  })

  it('lists events and pages back with the cursor', async () => {
    adminApi.audit.mockResolvedValueOnce({ events: [event(10), event(9)], next_before_id: 9 })
    const w = mount(AdminAudit, stubs)
    await settle()
    expect(w.findAll('[data-test=event-row]')).toHaveLength(2)
    adminApi.audit.mockResolvedValueOnce({ events: [event(8)], next_before_id: null })
    await w.get('[data-test=older]').trigger('click')
    await settle()
    expect(adminApi.audit).toHaveBeenLastCalledWith({ limit: 50, before_id: 9 })
    expect(w.findAll('[data-test=event-row]')).toHaveLength(3)
    expect(w.find('[data-test=older]').exists()).toBe(false)
  })

  it('sends the action and outcome filters', async () => {
    adminApi.audit.mockResolvedValue({ events: [], next_before_id: null })
    const w = mount(AdminAudit, stubs)
    await settle()
    await w.get('[data-test=action]').setValue('user.*')
    await w.get('select[aria-label="Filter by outcome"]').setValue('denied')
    await settle()
    expect(adminApi.audit).toHaveBeenLastCalledWith({ limit: 50, action: 'user.*', outcome: 'denied' })
    expect(w.get('[data-test=empty]').text()).toMatch(/no audit events/i)
  })

  it('reports the integrity verdict, including a failure', async () => {
    adminApi.audit.mockResolvedValue({ events: [event(1)], next_before_id: null })
    adminApi.verifyAudit.mockResolvedValueOnce({ ok: true, checked: 120, first_break: null })
    const w = mount(AdminAudit, stubs)
    await settle()
    await w.get('[data-test=verify]').trigger('click')
    await settle()
    expect(w.get('[data-test=verdict]').text()).toContain('Chain intact')
    adminApi.verifyAudit.mockResolvedValueOnce({ ok: false, checked: 5, first_break: { id: 3, reason: 'row contents do not match their hash: it was edited' } })
    await w.get('[data-test=verify]').trigger('click')
    await settle()
    expect(w.get('[data-test=verdict]').text()).toMatch(/FAILED at event 3/)
  })

  it('shows a load error with retry', async () => {
    adminApi.audit.mockRejectedValueOnce(httpError(403, 'Admin access required.'))
    const w = mount(AdminAudit, stubs)
    await settle()
    expect(w.get('[role=alert]').text()).toContain('Admin access required.')
  })
})

describe('Configuration', () => {
  const config = () => ({
    editable: ['mcp_thresholds'],
    groups: [{ title: 'Deployment', items: [{ key: 'app_env', value: 'production' }, { key: 'rbac_enabled', value: true }] }],
    secrets: [{ key: 'jwt_secret', configured: true }, { key: 'analytics_admin_token', configured: false }],
  })

  async function mountConfig(caps = PLATFORM_CAPS) {
    signInAs(caps)
    adminApi.config.mockResolvedValue(config())
    adminApi.mcpThresholds.mockResolvedValue({ context_precision_min: 0.3, faithfulness_min: 0.4 })
    const w = mount(AdminConfig, stubs)
    await settle()
    return w
  }

  it('shows settings and only whether secrets are set', async () => {
    const w = await mountConfig()
    expect(w.text()).toContain('production')
    const secrets = w.get('[data-test=secrets]').text()
    expect(secrets).toContain('configured')
    expect(secrets).toContain('not set')
  })

  it('blocks saving an out-of-range threshold and explains why', async () => {
    const w = await mountConfig()
    await w.get('[data-test=cp]').setValue('1.5')
    expect(w.get('[data-test=draft-error]').text()).toMatch(/between 0 and 1/)
    expect(w.get('[data-test=save]').attributes('disabled')).toBeDefined()
  })

  it('requires confirmation before changing the platform gate, then saves', async () => {
    adminApi.setMcpThresholds.mockResolvedValue({ context_precision_min: 0.5, faithfulness_min: 0.4 })
    const w = await mountConfig()
    await w.get('[data-test=cp]').setValue('0.5')
    await w.get('form').trigger('submit')
    expect(w.get('[role=dialog]').text()).toMatch(/every tenant immediately/)
    expect(adminApi.setMcpThresholds).not.toHaveBeenCalled()
    await w.get('[data-test=confirm]').trigger('click')
    await settle()
    expect(adminApi.setMcpThresholds).toHaveBeenCalledWith({ context_precision_min: 0.5, faithfulness_min: 0.4 })
    expect(w.text()).toContain('Thresholds updated.')
  })

  it('shows the server refusal when saving fails', async () => {
    adminApi.setMcpThresholds.mockRejectedValue(httpError(403, 'Platform administrator access required.'))
    const w = await mountConfig()
    await w.get('[data-test=cp]').setValue('0.5')
    await w.get('form').trigger('submit')
    await w.get('[data-test=confirm]').trigger('click')
    await settle()
    expect(w.get('[role=dialog] [role=alert]').text()).toContain('Platform administrator')
  })

  it('is read-only without the capability', async () => {
    const w = await mountConfig({ ...PLATFORM_CAPS, can: { ...PLATFORM_CAPS.can, edit_mcp_thresholds: false } })
    expect(w.find('[data-test=save]').exists()).toBe(false)
    expect(w.get('[data-test=cp]').attributes('disabled')).toBeDefined()
  })
})

describe('Layout', () => {
  const links = (w) => w.findAll('.adm-nav-link').map((a) => a.text())
  const testRouter = () => createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/:rest(.*)*', component: { template: '<div />' } }],
  })
  const mountLayout = async (caps) => {
    useAdminCapsStore().reset()
    adminApi.capabilities.mockResolvedValue({ role: caps.role, tenant_id: caps.tenant_id, scope: caps.scope, can: caps.can })
    const router = testRouter()
    await router.push('/admin')
    const w = mount(AdminLayout, {
      global: { plugins: [router], stubs: { teleport: true, RouterView: { template: '<div data-test="view" />' } } },
    })
    await settle()
    return w
  }

  it('shows a tenant admin only the sections their role includes', async () => {
    const w = await mountLayout(TENANT_ADMIN_CAPS)
    expect(links(w)).toEqual(['Overview', 'Users', 'Documents', 'RAG quality & latency', 'Diagnostics', 'Audit log'])
    expect(w.get('[data-test=scope]').text()).toBe('Tenant · tenant_a')
  })

  it('shows a platform admin configuration and platform telemetry', async () => {
    const w = await mountLayout(PLATFORM_CAPS)
    expect(links(w)).toEqual(expect.arrayContaining(['Configuration', 'Product analytics', 'Token usage']))
    expect(w.get('[data-test=scope]').text()).toBe('Platform · all tenants')
  })

  it('blocks the page and offers retry when permissions cannot be loaded', async () => {
    useAdminCapsStore().reset()
    adminApi.capabilities.mockRejectedValue(httpError(403, 'Admin access required.'))
    const router = testRouter()
    await router.push('/admin')
    const w = mount(AdminLayout, {
      global: { plugins: [router], stubs: { teleport: true, RouterView: { template: '<div data-test="view" />' } } },
    })
    await settle()
    expect(w.get('[role=alert]').text()).toContain('Admin access required.')
    expect(w.find('[data-test=view]').exists()).toBe(false)
    expect(useAdminCapsStore().loaded).toBe(false)

    adminApi.capabilities.mockResolvedValue({ role: 'admin', tenant_id: 't', scope: 'tenant', can: TENANT_ADMIN_CAPS.can })
    await w.get('[role=alert] button').trigger('click')
    await settle()
    expect(w.find('[data-test=view]').exists()).toBe(true)
  })
})
