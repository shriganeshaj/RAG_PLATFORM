import { describe, expect, it } from 'vitest'
import { docFamily, docIconName, docSizeLabel, docSubtitle, docTypeLabel } from '@/features/chat/documentInfo'
import { formatDuration, latencyDelta, scoreLabel, scoreTone } from '@/features/chat/metrics'
import { initialsOf, tenantLabel } from '@/utils/tenant'
import { spanMs } from '@/utils/trace'

describe('documentInfo', () => {
  it('groups files into families by extension', () => {
    expect(docFamily('Report.PDF')).toBe('pdf')
    expect(docFamily('notes.docx')).toBe('word')
    expect(docFamily('data.xlsx')).toBe('sheet')
    expect(docFamily('scan.JPG')).toBe('image')
    expect(docFamily('README')).toBe('other')
  })

  it('labels the type and the size', () => {
    expect(docTypeLabel('a.docx')).toBe('DOCX')
    expect(docTypeLabel('noext')).toBe('FILE')
    expect(docSizeLabel({ filename: 'a.pdf', page_count: 18 })).toBe('18 pages')
    expect(docSizeLabel({ filename: 'a.pdf', page_count: 1 })).toBe('1 page')
    expect(docSizeLabel({ filename: 'a.xlsx', page_count: 3 })).toBe('3 sheets')
    expect(docSizeLabel({ filename: 'a.pdf' })).toBe('')
  })

  it('builds the one-line subtitle and picks an icon', () => {
    expect(docSubtitle({ filename: 'a.pdf', page_count: 18 })).toBe('PDF · 18 pages')
    expect(docSubtitle({ filename: 'a.txt' })).toBe('TXT')
    expect([docIconName('a.pdf'), docIconName('a.docx'), docIconName('a.txt')]).toEqual(['pdf', 'word', 'file'])
  })
})

describe('latency and score formatting', () => {
  it('formats durations', () => {
    expect(formatDuration(1820)).toBe('1.82s')
    expect(formatDuration(480)).toBe('480ms')
    expect(formatDuration(null)).toBe('—')
  })

  it('treats a drop in latency as better, and has no delta without a comparison', () => {
    expect(latencyDelta(1820, 2068)).toEqual({ pct: 12, down: true, better: true })
    expect(latencyDelta(2500, 2000)).toEqual({ pct: 25, down: false, better: false })
    expect(latencyDelta(1000, null)).toBeNull()
    expect(latencyDelta(1000, 0)).toBeNull()
  })

  it('shows scores to two places and bands them', () => {
    expect(scoreLabel(0.9234)).toBe('0.92')
    expect(scoreLabel(null)).toBe('—')
    expect([scoreTone(0.9), scoreTone(0.5), scoreTone(0.1), scoreTone(null)]).toEqual(['high', 'mid', 'low', 'none'])
  })
})

describe('tenant and trace utilities', () => {
  it('turns a tenant id into a readable label', () => {
    expect(tenantLabel('acme_corporation')).toBe('Acme Corporation')
    expect(tenantLabel('tenant-b')).toBe('Tenant B')
    expect(tenantLabel('default')).toBe('Default workspace')
    expect(tenantLabel('')).toBe('Default workspace')
  })

  it('takes initials from a name or an email', () => {
    expect(initialsOf('Ganesha Jibhakate')).toBe('GJ')
    expect(initialsOf('ganesha.jibhakate@mkcl.org')).toBe('GJ')
    expect(initialsOf('admin')).toBe('AD')
    expect(initialsOf('')).toBe('?')
  })

  it('computes span time from timestamps, since the API sends no latency_ms', () => {
    expect(spanMs({ start_ts: 10, end_ts: 11.2 })).toBe(1200)
    expect(spanMs({ start_ts: 10, end_ts: null })).toBeNull()
    expect(spanMs(undefined)).toBeNull()
  })
})
