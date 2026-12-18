import { describe, expect, it } from 'vitest'
import {
  fmtRate, fmtRatio, fmtSpread, severityTone, sortFindings, stageLabel, statusTone, uncoveredStages, waterfall,
} from '@/utils/diagFormat'

describe('statusTone', () => {
  it('never paints a degraded or cancelled stage as a success', () => {
    expect(statusTone('success')).toBe('good')
    expect(statusTone('degraded')).toBe('warn')
    expect(statusTone('cancelled')).toBe('warn')
    expect(statusTone('failed')).toBe('bad')
    expect(statusTone('skipped')).toBe('neutral')
    expect(statusTone('???')).toBe('neutral')
  })
})

describe('findings', () => {
  it('orders by severity, most severe first', () => {
    const sorted = sortFindings([{ severity: 'low' }, { severity: 'critical' }, { severity: 'info' }, { severity: 'high' }, { severity: 'medium' }])
    expect(sorted.map((f) => f.severity)).toEqual(['critical', 'high', 'medium', 'low', 'info'])
    expect(sortFindings(undefined)).toEqual([])
  })
  it('maps severities to tones', () => {
    expect(severityTone('critical')).toBe('bad')
    expect(severityTone('medium')).toBe('warn')
    expect(severityTone('info')).toBe('neutral')
  })
})

describe('numbers', () => {
  it('shows not-measured as a dash, never as 0%', () => {
    expect(fmtRate(null)).toBe('—')
    expect(fmtRate(undefined)).toBe('—')
    expect(fmtRate(0)).toBe('0.0%')
    expect(fmtRate(0.0312)).toBe('3.1%')
    expect(fmtRatio(null)).toBe('—')
    expect(fmtRatio(1.8)).toBe('×1.80')
    expect(fmtSpread({ n: 0 })).toBe('—')
    expect(fmtSpread({ n: 3, p50: 120, p95: 1500 })).toBe('120 ms / 1.50 s')
    expect(stageLabel('dense_retrieval')).toBe('dense retrieval')
  })
})

describe('waterfall', () => {
  const stage = (name, start, end, extra = {}) => ({ stage: name, label: name, status: 'success', start_ts: start, end_ts: end, duration_ms: (end - start) * 1000, parent: '', ...extra })
  it('places top-level stages as percentages of the measured span', () => {
    const bars = waterfall([stage('a', 100, 101), stage('b', 101, 104)])
    expect(bars).toHaveLength(2)
    expect(bars[0].left).toBe(0)
    expect(bars[0].width).toBeCloseTo(25)
    expect(bars[1].left).toBeCloseTo(25)
    expect(bars[1].width).toBeCloseTo(75)
  })
  it('leaves out sub-stages (approximate placement) and stages without times', () => {
    const bars = waterfall([stage('a', 0, 1), stage('sub', 0, 0.5, { parent: 'a' }), { stage: 'x', label: 'x', start_ts: null, end_ts: null, parent: '' }, stage('open', 1, null)])
    expect(bars.map((b) => b.stage)).toEqual(['a'])
  })
  it('keeps a near-instant stage visible and handles an empty list', () => {
    expect(waterfall([stage('a', 0, 10), stage('tiny', 5, 5.0001)])[1].width).toBeGreaterThanOrEqual(0.6)
    expect(waterfall([])).toEqual([])
    expect(waterfall(undefined)).toEqual([])
  })
})

describe('coverage', () => {
  it('lists required stages that were never observed', () => {
    const cov = { stages: [
      { stage: 'embedding', label: 'Embedding', required: true, observed_traces: 4 },
      { stage: 'exact_retrieval', label: 'Exact', required: true, observed_traces: 0 },
      { stage: 'evaluation', label: 'Eval', required: false, observed_traces: 0 },
    ] }
    expect(uncoveredStages(cov)).toEqual(['Exact'])
    expect(uncoveredStages(undefined)).toEqual([])
  })
})
