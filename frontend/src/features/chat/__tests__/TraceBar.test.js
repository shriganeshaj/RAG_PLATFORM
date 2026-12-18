import { beforeEach, describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { createRouter, createMemoryHistory } from 'vue-router'
import TraceBar from '@/features/chat/components/TraceBar.vue'
import { barMetrics, buildStages, runStatus, shortTraceId } from '@/features/chat/traceView'
import { useWorkspacePanels } from '@/features/chat/composables/useWorkspacePanels'
import { usePipelineStore } from '@/stores/pipeline'
import { settle } from '@/__tests__/helpers'

const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: { template: '<div/>' } }, { path: '/traces/:id', component: { template: '<div/>' } }] })

const span = (ms, data = {}) => ({ start_ts: 100, end_ts: 100 + ms / 1000, data })
const trace = {
  trace_id: 'trace_ab12cd348f3a1c7e', created_at: 1_700_000_000, blocked: false,
  versions: { generator_model: 'google/gemma-4-E4B-it' },
  spans: {
    query_classification: span(30, { query_class: 'comparison' }),
    spellcheck: span(40),
    retrieval: span(480, { strategy: 'hybrid_rrf' }),
    rerank: span(560, { final_count: 3, candidates_in: 15 }),
    generation: span(1120),
    evaluation: span(610),
  },
}
const message = { id: 1, role: 'bot', traceId: 'trace_ab12cd348f3a1c7e', metrics: { faithfulness: 0.94, context_precision: 0.89, context_recall: 0.87, answer_relevance: 0.91 }, citationCheck: { markers: 4, removed: 0 } }


let pipeline
beforeEach(() => {
  pipeline = usePipelineStore()
  // jsdom's window is 768px tall, which defaults the bar to its slim form; these tests are about the full one.
  useWorkspacePanels().traceOpen.value = true
})

function mountBar(props = {}) {
  const stages = props.stages ?? buildStages(trace)
  return mount(TraceBar, {
    props: {
      message, trace, stages, total: stages.reduce((s, x) => s + x.ms, 0), status: runStatus(message, trace),
      traceLabel: shortTraceId(message.traceId), metrics: barMetrics(message, trace), ...props,
    },
    global: { plugins: [router] },
  })
}

describe('trace helpers', () => {
  it('builds the five stages with timings and descriptors from the spans', () => {
    const stages = buildStages(trace)
    expect(stages.map((s) => s.key)).toEqual(['query', 'retrieval', 'rerank', 'generation', 'evaluation'])
    expect(stages[0]).toMatchObject({ detail: 'Comparison' })
    expect(stages[0].ms).toBeCloseTo(70, 0)            // classification + spell-check
    expect(stages[1]).toMatchObject({ detail: 'Hybrid retrieval' })
    expect(stages[2].detail).toBe('3 of 15 kept')
    expect(stages[3].detail).toBe('gemma-4-E4B-it')
  })

  it('leaves out stages a trace has no span for', () => {
    expect(buildStages({ spans: { generation: span(900) } }).map((s) => s.key)).toEqual(['generation'])
    expect(buildStages(null)).toEqual([])
  })

  it('derives a status word', () => {
    expect(runStatus(message, trace)).toEqual({ label: 'Success', tone: 'allow' })
    expect(runStatus({ ...message, metrics: null }, { ...trace, blocked: true, metrics: null }).label).toBe('Blocked')
    expect(runStatus({ id: 2, streaming: true }, null).label).toBe('Generating')
    expect(runStatus({ id: 3, traceId: 't' }, null).label).toBe('Evaluating')
    expect(runStatus({ id: 4, noAnswer: true }, null).label).toBe('No answer')
  })

  it('shortens a trace id', () => {
    expect(shortTraceId('trace_ab12cd348f3a1c7e')).toBe('#8f3a1c7e')
    expect(shortTraceId('')).toBe('')
  })

  it('reads citation alignment from the stream report, or from claim verification when it ran', () => {
    expect(barMetrics({ citationCheck: { markers: 4, removed: 1 } }, null).find((m) => m.key === 'citation_alignment').value).toBeCloseTo(0.75)
    expect(barMetrics({ grounding: { citation_checks: [{ action: 'kept' }, { action: 'removed_unsupported' }] } }, null).find((m) => m.key === 'citation_alignment').value).toBe(0.5)
    expect(barMetrics({ citationCheck: { markers: 0, removed: 0 } }, null).find((m) => m.key === 'citation_alignment').value).toBeNull()
  })
})

describe('TraceBar', () => {
  it('shows the id, status, total time, every stage with its timing, and the scores', async () => {
    const w = mountBar()
    await settle()
    expect(w.get('[data-test=trace-id]').text()).toBe('#8f3a1c7e')
    expect(w.get('[data-test=trace-status]').text()).toContain('Success')
    expect(w.get('[data-test=trace-total]').text()).toBe('2.84s')
    expect(w.get('[data-test=step-retrieval]').text()).toContain('480ms')
    expect(w.get('[data-test=step-generation]').text()).toContain('1.12s')
    expect(w.get('[data-test=metric-faithfulness]').text()).toContain('0.94')
    expect(w.get('[data-test=metric-citation_alignment]').text()).toContain('1.00')
    expect(w.get('[data-test=trace-link]').attributes('href')).toBe('/traces/trace_ab12cd348f3a1c7e')
  })

  it('is an honest empty strip before any question: no id, no numbers, no link', async () => {
    const w = mountBar({ message: null, trace: null, stages: [], total: 0, status: { label: '', tone: 'none' }, traceLabel: '', metrics: barMetrics(null, null) })
    await settle()
    expect(w.find('[data-test=trace-id]').exists()).toBe(false)
    expect(w.find('[data-test=trace-link]').exists()).toBe(false)
    expect(w.get('[data-test=metric-faithfulness]').text()).toContain('—')
  })

  it('shows live progress from the pipeline until the trace is saved', async () => {
    pipeline.reset()
    pipeline.setPlan(['retrieval', 'rerank', 'generation', 'evaluation', 'mcp_gate'])
    pipeline.setStageStatus('retrieval', 'done')
    pipeline.setStageStatus('rerank', 'running')
    const live = { ...message, metrics: null }
    const w = mountBar({ message: live, trace: null, stages: [], total: 0, status: runStatus(live, null), metrics: barMetrics(live, null) })
    await settle()
    expect(w.get('[data-test=step-retrieval]').classes()).toContain('is-done')
    expect(w.get('[data-test=step-rerank]').classes()).toContain('is-running')
    expect(w.get('[data-test=step-generation]').classes()).toContain('is-pending')
  })

  it('says the answer is ready while evaluation and the gate finish in the background', async () => {
    pipeline.reset()
    pipeline.setPlan(['retrieval', 'generation', 'evaluation', 'mcp_gate'])
    pipeline.setStageStatus('retrieval', 'done')
    pipeline.setStageStatus('generation', 'done')
    pipeline.setStageStatus('evaluation', 'running')
    const w = mountBar({ stages: [], total: 0 })
    await settle()
    expect(w.get('[data-test=background-note]').text()).toMatch(/answer is ready/i)
    expect(w.get('[data-test=background-note]').text()).toMatch(/keep chatting/i)
  })

  it('says nothing while the answer itself is still being generated', async () => {
    pipeline.reset()
    pipeline.setPlan(['retrieval', 'generation', 'evaluation', 'mcp_gate'])
    pipeline.setStageStatus('retrieval', 'done')
    pipeline.setStageStatus('generation', 'running')
    const w = mountBar({ stages: [], total: 0 })
    await settle()
    expect(w.find('[data-test=background-note]').exists()).toBe(false)
  })

  it('drops the note once evaluation and the gate are done', async () => {
    pipeline.reset()
    pipeline.setPlan(['retrieval', 'generation', 'evaluation', 'mcp_gate'])
    pipeline.setStageStatus('generation', 'done')
    pipeline.setStageStatus('evaluation', 'running')
    const w = mountBar({ stages: [], total: 0 })
    await settle()
    pipeline.setStageStatus('evaluation', 'done')
    pipeline.setStageStatus('mcp_gate', 'done')
    pipeline.active = false
    await settle()
    expect(w.find('[data-test=background-note]').exists()).toBe(false)
  })
})

describe('TraceBar: slim and full', () => {
  it('can be slimmed to one row (no stages) and opened again', async () => {
    const w = mountBar()
    expect(w.find('[data-test=step-retrieval]').exists()).toBe(true)
    await w.get('[data-test=trace-toggle]').trigger('click')
    expect(w.find('[data-test=step-retrieval]').exists()).toBe(false)
    expect(w.classes()).toContain('is-slim')
    // the verdict stays visible: id, status and the five scores
    expect(w.get('[data-test=trace-status]').text()).toBe('Success')
    expect(w.findAll('[data-test^=metric-]')).toHaveLength(5)
    await w.get('[data-test=trace-toggle]').trigger('click')
    expect(w.find('[data-test=step-retrieval]').exists()).toBe(true)
  })

  it('remembers the choice in this browser', async () => {
    const w = mountBar()
    await w.get('[data-test=trace-toggle]').trigger('click')
    expect(localStorage.getItem('rag_trace_open')).toBe('0')
  })
})
