import { describe, expect, it } from 'vitest'
import {
  describeError, fmtMs, fmtNumber, fmtPct, fmtScore, roleLabel, statusTone, truncate,
} from '@/utils/adminFormat'

describe('formatters never turn "not measured" into a number', () => {
  it.each([null, undefined, NaN])('renders %s as a dash', (v) => {
    expect(fmtNumber(v)).toBe('—')
    expect(fmtMs(v)).toBe('—')
    expect(fmtPct(v)).toBe('—')
    expect(fmtScore(v)).toBe('—')
  })

  it('keeps a real zero as a zero', () => {
    expect(fmtNumber(0)).toBe('0')
    expect(fmtPct(0)).toBe('0.0%')
    expect(fmtMs(0)).toBe('0 ms')
  })

  it('formats latency in ms below a second and seconds above', () => {
    expect(fmtMs(412.4)).toBe('412 ms')
    expect(fmtMs(1500)).toBe('1.50 s')
    expect(fmtMs(12500)).toBe('12.5 s')
  })

  it('formats ratios as percentages and scores to three places', () => {
    expect(fmtPct(0.8734)).toBe('87.3%')
    expect(fmtScore(0.93333)).toBe('0.933')
  })
})

describe('describeError', () => {
  const http = (status, data) => ({ response: { status, data } })

  it('prefers the server-written detail', () => {
    expect(describeError(http(403, { detail: 'Your role may not change this account.' }))).toBe(
      'Your role may not change this account.',
    )
  })

  it('flattens validation errors', () => {
    const err = http(422, { detail: [{ msg: 'Input should be <= 1' }, { msg: 'Field required' }] })
    expect(describeError(err)).toBe('Input should be <= 1; Field required')
  })

  it.each([
    [401, /session has expired/i], [403, /permission/i], [404, /no longer exists/i],
    [429, /too many/i], [500, /server hit an error/i],
  ])('falls back to a sentence for status %s', (status, pattern) => {
    expect(describeError(http(status, {}))).toMatch(pattern)
  })

  it('explains a network failure', () => {
    expect(describeError({ code: 'ERR_NETWORK', message: 'Network Error' })).toMatch(/cannot reach the server/i)
  })

  it('never leaks a raw exception message', () => {
    expect(describeError(new Error('connect ECONNREFUSED 10.0.0.5:8010'))).not.toMatch(/10\.0\.0\.5/)
  })
})

describe('small helpers', () => {
  it('labels roles for people', () => {
    expect(roleLabel('super_admin')).toBe('Platform admin')
    expect(roleLabel('admin')).toBe('Tenant admin')
  })
  it('truncates with an ellipsis', () => {
    expect(truncate('abcdef', 4)).toBe('abc…')
    expect(truncate('abc', 4)).toBe('abc')
  })
  it('maps document status to a tone', () => {
    expect(statusTone('failed')).toBe('bad')
    expect(statusTone('ready')).toBe('good')
    expect(statusTone('mystery')).toBe('neutral')
  })
})
