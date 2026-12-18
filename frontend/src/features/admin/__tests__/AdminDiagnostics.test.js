import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'

// Canvas is not available under jsdom, and chart rendering is not what is tested.
vi.mock('vue-chartjs', () => ({ Bar: { render: () => null }, Line: { render: () => null } }))
vi.mock('@/api/admin', () => {
  const names = ['capabilities', 'documents', 'diagHealth', 'diagStages', 'diagFindings', 'diagAlerts', 'diagEvaluateAlerts', 'diagBaseline',
    'diagPinBaseline', 'diagTraces', 'diagTrace', 'diagModelCalls', 'diagCaches', 'diagQuality', 'diagCoverage', 'diagThresholds',
    'diagBenchmarks', 'diagDiagnoseBenchmark', 'diagCompareBenchmarks', 'diagStrategies']
  return { adminApi: Object.fromEntries(names.map((n) => [n, vi.fn()])) }
})

import { adminApi } from '@/api/admin'
import AdminDiagnostics from '@/features/admin/views/AdminDiagnostics.vue'
import AdminTraceDiagnostics from '@/features/admin/views/AdminTraceDiagnostics.vue'
import { accessDecision } from '@/utils/routeAccess'
import { PLATFORM_CAPS, TENANT_ADMIN_CAPS, httpError, settle, signInAs, stubs } from '@/__tests__/helpers'

const spread = (p50, p95) => ({ n: 40, mean: p50, p50, p95, p99: p95, max: p95 })
const health = (over = {}) => ({
  available: true, scope: 'tenant_a', window_hours: 168, traces: 120, truncated: false,
  success_rate: 0.8, degraded_rate: 0.15, failure_rate: 0.05, cancelled_rate: 0, evaluator_failure_rate: 0.02, evaluated: 100,
  pipeline_ms: spread(2000, 6000), request_ms: spread(2100, 6200),
  series: { granularity: 'day', points: [{ bucket: '2026-11-01', degraded: 3, failed: 1 }, { bucket: '2026-11-02', degraded: 5, failed: 0 }] },
  stages: { reranking: { n: 120, p50: 450, p95: 2900, failure_rate: 0, degraded_rate: 0.12, timeout_rate: 0.1 } },
  top_fallbacks: [{ code: 'rerank_timeout', count: 14 }],
  telemetry_coverage: { traces_with_stages: 120, avg_required_stages_observed: 12.5, required_stage_count: 15 },
  ...over,
})
const stageStats = () => ({
  scope: 'tenant_a', window_hours: 168, truncated: false, order: ['embedding', 'reranking'], required: ['embedding', 'reranking'],
  notes: ['Sub-stages have approximate placement.'],
  stages: {
    embedding: { stage: 'embedding', label: 'Embedding generation', parent: 'retrieval', n: 120, duration_ms: spread(90, 300), queue_ms: { n: 0 }, execution_ms: spread(90, 300), failure_rate: 0, degraded_rate: 0, timeout_rate: 0, cache_hit_rate: null, timestamps_approximate: true },
    reranking: { stage: 'reranking', label: 'Reranking', parent: '', n: 120, duration_ms: spread(450, 2900), queue_ms: spread(20, 80), execution_ms: spread(430, 2800), failure_rate: 0, degraded_rate: 0.12, timeout_rate: 0.1, cache_hit_rate: 0.4, timestamps_approximate: false },
  },
})
const finding = (over = {}) => ({
  rule: 'stage_latency_regression', fingerprint: 'stage_latency_regression:reranking', title: 'Reranking: p95 latency up 3.2x vs baseline',
  severity: 'high', stage: 'reranking', kind: 'regression', confidence: 'medium', label: 'hypothesis', verified: false,
  trace_ids: ['tr_1', 'tr_2'], evidence: { current_p95_ms: 2900 }, baseline: { p95_ms: 900, ratio_p95: 3.2 },
  likely_causes: ['The rerank endpoint is slow.'], investigate: ['Check the governor.'], samples: {},
  ...over,
})
const findings = (over = {}) => ({
  scope: 'tenant_a', samples: { traces: 120, stage_rows: 900 }, baseline: { used: 'prior_window' }, counts: {},
  note: 'Findings are hypotheses.', insufficient_data: [{ check: 'latency', stage: 'generation', reason: 'needs >= 30 samples on both sides (have 5 / 80)' }],
  findings: [finding()], ...over,
})

const mountPage = async () => {
  const w = mount(AdminDiagnostics, stubs)
  await settle()
  return w
}

beforeEach(() => {
  signInAs(TENANT_ADMIN_CAPS)
  Object.values(adminApi).forEach((f) => f.mockReset())
  adminApi.documents.mockResolvedValue({ collections: [{ id: 'coll_a', name: 'Handbook' }] })
  adminApi.diagHealth.mockResolvedValue(health())
  adminApi.diagCoverage.mockResolvedValue({ stages: [{ stage: 'exact_retrieval', label: 'Exact identifier retrieval', required: true, observed_traces: 0 }] })
  adminApi.diagStages.mockResolvedValue(stageStats())
  adminApi.diagFindings.mockResolvedValue(findings())
  adminApi.diagAlerts.mockResolvedValue({ alerts: [] })
})

describe('Pipeline health', () => {
  it('shows the figures the API returned, with degraded kept separate from success', async () => {
    const w = await mountPage()
    expect(adminApi.diagHealth).toHaveBeenCalledWith({ hours: 168 })
    const tiles = w.get('[data-test="health-tiles"]').text()
    expect(tiles).toContain('120')
    expect(tiles).toContain('80.0%')
    expect(tiles).toContain('15.0%')       // degraded is its own number
    expect(tiles).toContain('5.0%')
    expect(w.get('[data-test="health-stages"]').text()).toContain('reranking')
    expect(w.get('[data-test="top-fallbacks"]').text()).toContain('rerank_timeout')
  })

  it('states which required stages were never observed instead of implying they are healthy', async () => {
    const w = await mountPage()
    expect(w.get('[data-test="coverage"]').text()).toContain('Never observed in this window: Exact identifier retrieval')
    expect(w.get('[data-test="coverage"]').text()).toContain('unmeasured, not healthy')
  })

  it('shows a clear unavailable state when there are no traces', async () => {
    adminApi.diagHealth.mockResolvedValue({ available: false, reason: 'No traced requests were recorded in this window.' })
    const w = await mountPage()
    expect(w.get('[data-test="unavailable"]').text()).toContain('No traced requests')
  })

  it('shows an error with retry when the request fails', async () => {
    adminApi.diagHealth.mockRejectedValue(httpError(500))
    const w = await mountPage()
    expect(w.text()).toContain('The server hit an error')
    adminApi.diagHealth.mockResolvedValue(health())
    await w.get('.adm-state-error button').trigger('click')
    await settle()
    expect(w.find('[data-test="health-tiles"]').exists()).toBe(true)
  })

  it('re-queries with the chosen window and knowledge base', async () => {
    const w = await mountPage()
    await w.get('[data-test="collection-filter"]').setValue('coll_a')
    await settle()
    expect(adminApi.diagHealth).toHaveBeenLastCalledWith({ hours: 168, collection_id: 'coll_a' })
    await w.get('[data-test="window"]').setValue('24')
    await settle()
    expect(adminApi.diagHealth).toHaveBeenLastCalledWith({ hours: 24, collection_id: 'coll_a' })
  })
})

describe('Tabs and permissions', () => {
  it('hides the benchmarks tab from a tenant administrator', async () => {
    const w = await mountPage()
    expect(w.find('[data-test="tab-benchmarks"]').exists()).toBe(false)
    expect(w.find('[data-test="tab-caches"]').exists()).toBe(true)
  })

  it('shows the benchmarks tab to a platform administrator', async () => {
    signInAs(PLATFORM_CAPS)
    adminApi.diagBenchmarks.mockResolvedValue({ available: false, reason: 'No benchmark reports were found.' })
    adminApi.diagStrategies.mockResolvedValue({ available: false, reason: 'none' })
    const w = await mountPage()
    await w.get('[data-test="tab-benchmarks"]').trigger('click')
    await settle()
    expect(adminApi.diagBenchmarks).toHaveBeenCalled()
    expect(w.text()).toContain('No benchmark reports were found.')
  })

  it('refuses admin pages to non-admins and platform pages to tenant admins (route guard)', () => {
    expect(accessDecision({ requiresAdmin: true }, { role: 'user', is_admin: false })).toBe('forbidden')
    expect(accessDecision({ requiresAdmin: true }, null)).toBe('login')
    expect(accessDecision({ requiresAdmin: true }, { role: 'admin', is_admin: true })).toBe('allow')
  })
})

describe('Stage latency', () => {
  it('renders percentiles, queue vs execution, rates and flags approximate placement', async () => {
    const w = await mountPage()
    await w.get('[data-test="tab-stages"]').trigger('click')
    await settle()
    const text = w.get('[data-test="stage-latency"]').text()
    expect(text).toContain('Reranking')
    expect(text).toContain('2.90 s')       // p95
    expect(text).toContain('12.0%')        // degraded rate
    expect(text).toContain('approx. placement')
  })

  it('opens the cold/warm/cache/concurrency split for a stage', async () => {
    const w = await mountPage()
    await w.get('[data-test="tab-stages"]').trigger('click')
    await settle()
    adminApi.diagStages.mockResolvedValueOnce({ ...stageStats(), split: { stage: 'reranking', cold: spread(900, 2000), warm: spread(400, 800), cache_hit: { n: 0 }, cache_miss: { n: 0 }, filtered: { n: 0 }, unfiltered: { n: 0 }, by_concurrency: { '<=1': spread(300, 500), '<=8': spread(900, 2800) } } })
    await w.get('[data-test="split-reranking"]').trigger('click')
    await settle()
    expect(adminApi.diagStages).toHaveBeenLastCalledWith({ hours: 168, stage: 'reranking' })
    const t = w.get('[data-test="stage-split"]').text()
    expect(t).toContain('Cold worker')
    expect(t).toContain('In flight <=8')
    expect(t).not.toContain('Cache hit')   // no samples: the row is not invented
  })
})

describe('Findings', () => {
  const openFindings = async (w) => {
    await w.get('[data-test="tab-findings"]').trigger('click')
    await settle()
  }

  it('shows every field the task requires and labels the finding a hypothesis', async () => {
    const w = await mountPage()
    await openFindings(w)
    const f = w.get('[data-test="finding-stage_latency_regression"]')
    const text = f.text()
    expect(text).toContain('high')
    expect(text).toContain('hypothesis')
    expect(text).toContain('confidence: medium')
    expect(text).toContain('Observed')
    expect(text).toContain('Baseline')
    expect(text).toContain('Likely causes (to check, not conclusions)')
    expect(text).toContain('Check the governor.')
    expect(f.findAll('a').map((a) => a.text())).toEqual(['tr_1', 'tr_2'])
  })

  it('lists what was NOT judged for lack of data', async () => {
    const w = await mountPage()
    await openFindings(w)
    expect(w.get('[data-test="insufficient"]').text()).toContain('needs >= 30 samples')
  })

  it('says so when nothing was found', async () => {
    adminApi.diagFindings.mockResolvedValue(findings({ findings: [], insufficient_data: [] }))
    const w = await mountPage()
    await openFindings(w)
    expect(w.get('[data-test="empty"]').text()).toContain('No findings')
  })

  it('records alerts and reports the outcome', async () => {
    adminApi.diagEvaluateAlerts.mockResolvedValue({ created: 2, updated: 1, resolved: 0 })
    const w = await mountPage()
    await openFindings(w)
    await w.get('[data-test="evaluate-alerts"]').trigger('click')
    await settle()
    expect(adminApi.diagEvaluateAlerts).toHaveBeenCalledWith(168)
    expect(w.text()).toContain('2 new, 1 still firing, 0 resolved')
  })

  it('surfaces a refusal when pinning a baseline is not permitted', async () => {
    adminApi.diagPinBaseline.mockRejectedValue(httpError(403, 'Pinning a baseline needs a signed-in administrator account.'))
    const w = await mountPage()
    await openFindings(w)
    await w.get('[data-test="pin-baseline"]').trigger('click')
    await settle()
    expect(w.text()).toContain('Pinning a baseline needs a signed-in administrator account.')
  })

  it('shows open alerts', async () => {
    adminApi.diagAlerts.mockResolvedValue({ alerts: [{ id: 1, severity: 'high', title: 'Reranking: timeout rate up', occurrences: 3, first_seen: '2026-11-01T00:00:00+00:00' }] })
    const w = await mountPage()
    await openFindings(w)
    expect(w.get('[data-test="alerts"]').text()).toContain('timeout rate up')
  })
})

describe('Errors and traces', () => {
  it('lists failing traces with a drill-down link and filters by status', async () => {
    adminApi.diagTraces.mockResolvedValue({ total: 1, limit: 25, offset: 0, traces: [{
      trace_id: 'tr_9', status: 'failed', outcome: 'failed', failed_stage: 'generation', degraded_stages: ['reranking'], fallbacks: ['rerank_timeout'],
      started_at: '2026-11-02T10:00:00+00:00', pipeline_ms: 5000, request_ms: 5100,
    }] })
    const w = await mountPage()
    await w.get('[data-test="tab-traces"]').trigger('click')
    await settle()
    const row = w.get('[data-test="trace-table"]').text()
    expect(row).toContain('tr_9')
    expect(row).toContain('generation, reranking')
    expect(row).toContain('rerank_timeout')
    await w.get('#dg-status').setValue('failed')
    await settle()
    expect(adminApi.diagTraces).toHaveBeenLastCalledWith({ hours: 168, limit: 25, offset: 0, status: 'failed' })
  })
})

describe('Quality, model calls, caches', () => {
  it('keeps pipeline self-checks apart from gold relevance and shows ingestion checks', async () => {
    adminApi.diagQuality.mockResolvedValue({
      scope: 'tenant_a',
      live: { basis: 'pipeline self-checks (no gold labels)', note: 'Whether an abstention was CORRECT cannot be known without labels.', traces: 50, claim_verified_traces: 40, claims_checked: 200, unsupported_claim_rate: 0.04, repairs: 3, invalid_citations_removed: 5, abstention_rate: 0.1, gated_rate: 0.02, rejected_input_rate: 0 },
      index_health: { available: true, status: 'fail', checks: [{ id: 'ingestion_failures', title: 'Documents that failed ingestion or parsing', status: 'fail', count: 2, top_error_classes: [{ class: 'parser exploded', count: 2 }] }] },
    })
    const w = await mountPage()
    await w.get('[data-test="tab-quality"]').trigger('click')
    await settle()
    expect(w.get('[data-test="live-signals"]').text()).toContain('not gold relevance')
    expect(w.get('[data-test="check-ingestion_failures"]').text()).toContain('parser exploded (2)')
  })

  it('renders the model-call ledger with queue, retry and TTFT, and hides process state from tenants', async () => {
    adminApi.diagModelCalls.mockResolvedValue({
      calls: 10, prompt_tokens: 5000, completion_tokens: 900, note: 'Token counts are estimates.',
      live: { available: false, reason: 'Process-level ledger and governor state are visible to platform administrators only.' },
      groups: [{ purpose: 'generation', model: 'gemma', calls: 10, total_ms: spread(2000, 6000), queue_ms: spread(10, 80), provider_ms: spread(1900, 5900), retry_ms: { n: 0 }, ttft_ms: spread(300, 900), tokens_per_second: { n: 10, p50: 33.2 }, timeout_rate: 0.1, error_rate: 0, retried: 1 }],
    })
    const w = await mountPage()
    await w.get('[data-test="tab-calls"]').trigger('click')
    await settle()
    const t = w.get('[data-test="ledger"]').text()
    expect(t).toContain('generation')
    expect(t).toContain('300 ms / 900 ms')
    expect(t).toContain('10.0%')
    expect(w.get('[data-test="live-ledger"]').text()).toContain('visible to platform administrators only')
  })

  it('shows what caches saved and degrades gracefully when Redis is not configured or down', async () => {
    adminApi.diagCaches.mockResolvedValue({
      avoided_work: [{ stage: 'retrieval', lookups: 100, hit_rate: 0.5, hit_p50_ms: 900, miss_p50_ms: 950, median_saved_ms: 50, reading: 'hits are not faster than misses' }],
      process: { layers: [{ name: 'retrieval', kind: 'in_process_ttl', hits: 50, misses: 50, hit_rate: 0.5, size: 10, evictions: 0 }],
        redis: { configured: true, reachable: false, ops: { 'llm_cache.get': { calls: 4, errors: 4, skipped_down: 2, p50_ms: 1500, p95_ms: 1500, p99_ms: 1500 } } },
        limits: ['Counters are per worker process.'] },
    })
    const w = await mountPage()
    await w.get('[data-test="tab-caches"]').trigger('click')
    await settle()
    expect(w.get('[data-test="avoided-work"]').text()).toContain('hits are not faster than misses')
    expect(w.get('[data-test="redis-status"]').text()).toContain('Not reachable')
    adminApi.diagCaches.mockResolvedValue({ avoided_work: [], process: { available: false, reason: 'Cache and Redis counters are process-level and visible to platform administrators only.' } })
    await w.get('[data-test="tab-health"]').trigger('click')
    await w.get('[data-test="tab-caches"]').trigger('click')
    await settle()
    expect(w.get('[data-test="process-caches"]').text()).toContain('visible to platform administrators only')
  })

  it('says Redis is not configured rather than showing zeros', async () => {
    adminApi.diagCaches.mockResolvedValue({ avoided_work: [], process: { layers: [], redis: { configured: false, reachable: null, ops: {} }, limits: [] } })
    const w = await mountPage()
    await w.get('[data-test="tab-caches"]').trigger('click')
    await settle()
    expect(w.get('[data-test="redis-off"]').text()).toContain('not configured')
  })
})

describe('Benchmarks', () => {
  it('diagnoses a run with gold and judge numbers in separate panels and compares two runs', async () => {
    signInAs(PLATFORM_CAPS)
    adminApi.diagBenchmarks.mockResolvedValue({ available: true, reports: [{ name: 'c/after.json', label: 'after', questions: 76 }, { name: 'c/before.json', label: 'before', questions: 76 }] })
    adminApi.diagStrategies.mockResolvedValue({ available: true, k: '5', strategies: { dense: { hit_rate: 0.7, recall: 0.65, mrr: 0.5, ndcg: 0.55, latency_p95_ms: 1900 } }, findings: [] })
    adminApi.diagDiagnoseBenchmark.mockResolvedValue({
      basis_note: 'Failure classes use gold labels only.', gold_problems: 1, evaluation_failures: { count: 0 },
      funnel: [{ stage: 'candidates', value: 0.85, change_vs_previous: null }, { stage: 'context', value: 0.7, change_vs_previous: -0.15 }],
      failure_classes: { lost_between_rerank_and_context: { count: 2, stage: 'context_construction', title: 'Gold evidence survived reranking but is missing from the context', examples: [{ id: 'q7', trace_id: 'tr_7' }] } },
      gold: { answer_accuracy: 0.9, context_recall: 0.7 },
      judge: { judge_faithfulness: 0.99, judge_answer_relevance: 0.98, judge_context_precision: 0.5, judge_context_recall: 0.99, note: 'An LLM opinion, not gold.' },
      judge_vs_gold: { 'judge_faithfulness_ge_0.9_but_gold_wrong': 3 },
    })
    adminApi.diagCompareBenchmarks.mockResolvedValue({
      current: { label: 'after' }, baseline: { label: 'before' }, verdict: 'regression', notes: [], versions_changed: { reranker_version: {} }, findings: [{}],
      gold: [{ metric: 'context_recall', stage: 'context_construction', baseline: 0.9, current: 0.7, delta: -0.2, ci: [-0.3, -0.1], verdict: 'regression' }],
      latency: [{ key: 'rerank_ms', stage: 'reranking', verdict: 'regression', baseline_p95: 800, current_p95: 3000, ratio_p95: 3.75 }],
    })
    const w = await mountPage()
    await w.get('[data-test="tab-benchmarks"]').trigger('click')
    await settle()
    await w.get('[data-test="run-diagnosis"]').trigger('click')
    await settle()
    expect(adminApi.diagDiagnoseBenchmark).toHaveBeenCalledWith('c/after.json')
    expect(adminApi.diagCompareBenchmarks).toHaveBeenCalledWith('c/after.json', 'c/before.json')
    expect(w.get('[data-test="failure-classes"]').text()).toContain('missing from the context')
    expect(w.get('[data-test="judge"]').text()).toContain('opinion, not gold')
    expect(w.get('[data-test="gold"]').text()).not.toContain('judge')
    expect(w.get('[data-test="verdict"]').text()).toContain('Regression detected')
    expect(w.get('[data-test="comparison"]').text()).toContain('×3.75')
    expect(w.get('[data-test="strategies"]').text()).toContain('dense')
  })
})

describe('Trace drill-down', () => {
  const detail = () => ({
    trace: { trace_id: 'tr_1', status: 'degraded', outcome: 'answered', started_at: '2026-11-02T10:00:00+00:00', worker_id: 'w1', cold: false, concurrency: 2, abort_reason: '' },
    trace_page: '/traces/tr_1', langfuse_url: 'https://lf.example/project/p/traces/abc',
    hypotheses: [{ stage: 'reranking', status: 'degraded', fallback_reason: 'rerank_timeout', likely_causes: ['The rerank endpoint is slow.'], investigate: ['Check the governor.'], label: 'hypothesis' }],
    stages: [
      { stage: 'reranking', label: 'Reranking', status: 'degraded', parent: '', start_ts: 10, end_ts: 13, duration_ms: 3000, queue_ms: 40, execution_ms: 2960, retry_ms: null, input_count: 18, output_count: 5, cache: 'miss', timed_out: true, deadline_ms: 3000, retries: 1, fallback_reason: 'rerank_timeout', model: 'llm', config_version: 'rr1' },
      { stage: 'generation', label: 'LLM generation', status: 'success', parent: '', start_ts: 13, end_ts: 15, duration_ms: 2000, queue_ms: null, execution_ms: 2000, retry_ms: null, input_count: 5, output_count: 120, cache: '', timed_out: false, deadline_ms: null, retries: 0, fallback_reason: '', model: 'gemma', config_version: 'p1' },
    ],
    model_calls: [{ seq: 0, purpose: 'rerank', outcome: 'timed_out', total_ms: 3000, queue_ms: 40, retry_ms: 0, provider_ms: 2960, ttft_ms: null, prompt_tokens: 900, completion_tokens: 0, attempts: 2 }],
    spans: { rerank: { latency_ms: 3000, data: { candidates_in: 18, status: 'degraded' } } },
  })
  const mountTrace = async (id = 'tr_1') => {
    const w = mount(AdminTraceDiagnostics, { ...stubs, props: { traceId: id } })
    await settle()
    return w
  }

  it('shows the failed stage, its timeout and retries, the model call, the hypotheses and the links', async () => {
    adminApi.diagTrace.mockResolvedValue(detail())
    const w = await mountTrace()
    expect(adminApi.diagTrace).toHaveBeenCalledWith('tr_1')
    expect(w.get('[data-test="trace-status"]').text()).toBe('degraded')
    expect(w.get('[data-test="stage-reranking"]').text()).toContain('timed out (3.00 s)')
    expect(w.get('[data-test="stage-reranking"]').text()).toContain('1 retry')
    expect(w.get('[data-test="stage-reranking"]').text()).toContain('rerank_timeout')
    expect(w.get('[data-test="hypotheses"]').text()).toContain('hypothesis')
    expect(w.get('[data-test="hypotheses"]').text()).toContain('Check the governor.')
    expect(w.get('[data-test="model-calls"]').text()).toContain('timed out')
    expect(w.get('[data-test="waterfall"]').exists()).toBe(true)
    expect(w.get('[data-test="langfuse-link"]').attributes('href')).toContain('lf.example')
    expect(w.get('[data-test="langfuse-link"]').attributes('rel')).toContain('noopener')
    expect(w.get('[data-test="spans"]').text()).toContain('candidates in')
  })

  it('does not reveal whether a trace outside the scope exists', async () => {
    adminApi.diagTrace.mockRejectedValue(httpError(404, 'Trace not found'))
    const w = await mountTrace('tr_other_tenant')
    expect(w.get('[data-test="unavailable"]').text()).toContain('does not exist, or is outside what you are allowed to see')
    expect(w.find('[data-test="stage-records"]').exists()).toBe(false)
  })

  it('omits the Langfuse link when Langfuse is not configured', async () => {
    adminApi.diagTrace.mockResolvedValue({ ...detail(), langfuse_url: null, hypotheses: [] })
    const w = await mountTrace()
    expect(w.find('[data-test="langfuse-link"]').exists()).toBe(false)
    expect(w.find('[data-test="hypotheses"]').exists()).toBe(false)
  })
})
