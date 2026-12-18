import { describe, it, expect, beforeEach } from 'vitest'
import { ACCENTS, applyAccent, useAccent } from '../useAccent'
import { withSetup } from './withSetup'

const style = () => document.documentElement.style

beforeEach(() => {
  localStorage.clear()
  style().cssText = ''
})

describe('applyAccent', () => {
  it('sets the custom properties for a non-default accent', () => {
    expect(applyAccent('blue')).toBe('blue')
    expect(style().getPropertyValue('--color-accent')).toBe('#1f6fd6')
    expect(style().getPropertyValue('--color-accent-2')).toBe('#1556ad')
    expect(style().getPropertyValue('--color-accent-weak')).toBe('rgba(31, 111, 214, 0.08)')
    expect(style().getPropertyValue('--shadow-accent')).toBe('0 4px 16px rgba(31, 111, 214, 0.28)')
  })

  it('indigo (the default) removes every inline custom property', () => {
    applyAccent('rose')
    expect(style().getPropertyValue('--gradient-accent')).not.toBe('')
    expect(applyAccent('indigo')).toBe('indigo')
    expect(style().length).toBe(0)
  })

  it('treats an unknown key as the default (indigo)', () => {
    applyAccent('rose')
    expect(applyAccent('nope')).toBe('indigo')
    expect(style().length).toBe(0)
  })

  it('offers indigo first, as the stylesheet default', () => {
    expect(ACCENTS[0].key).toBe('indigo')
  })
})

describe('useAccent', () => {
  it('restores the saved accent on mount', () => {
    localStorage.setItem('rag_accent', 'amber')
    const { result, wrapper } = withSetup(useAccent)
    expect(result.accent.value).toBe('amber')
    expect(style().getPropertyValue('--color-accent')).toBe('#c2410c')
    wrapper.unmount()
  })

  it('defaults to indigo with nothing applied or stored', () => {
    const { result, wrapper } = withSetup(useAccent)
    expect(result.accent.value).toBe('indigo')
    expect(style().length).toBe(0)
    expect(localStorage.getItem('rag_accent')).toBeNull()
    wrapper.unmount()
  })

  it('setAccent applies and persists; switching back to indigo clears the properties', () => {
    const { result, wrapper } = withSetup(useAccent)
    result.setAccent('emerald')
    expect(result.accent.value).toBe('emerald')
    expect(style().getPropertyValue('--color-accent')).toBe('#0f8a6a')
    expect(localStorage.getItem('rag_accent')).toBe('emerald')

    result.setAccent('indigo')
    expect(result.accent.value).toBe('indigo')
    expect(style().length).toBe(0)
    expect(localStorage.getItem('rag_accent')).toBe('indigo')
    wrapper.unmount()
  })
})
