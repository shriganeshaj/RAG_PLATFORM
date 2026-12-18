import { describe, it, expect, beforeEach } from 'vitest'
import { useTheme } from '../useTheme'
import { withSetup } from './withSetup'

const html = () => document.documentElement

beforeEach(() => {
  localStorage.clear()
  html().removeAttribute('data-theme')
})

describe('useTheme', () => {
  it('defaults to light without writing a stored choice', () => {
    const { result, wrapper } = withSetup(useTheme)
    expect(result.theme.value).toBe('light')
    expect(html().getAttribute('data-theme')).toBe('light')
    expect(localStorage.getItem('rag_theme')).toBeNull()
    wrapper.unmount()
  })

  it('ignores the OS colour scheme: the interface is designed light-first', () => {
    window.matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} })
    const { result, wrapper } = withSetup(useTheme)
    expect(result.theme.value).toBe('light')
    wrapper.unmount()
  })

  it('restores a saved choice', () => {
    localStorage.setItem('rag_theme', 'dark')
    const { result, wrapper } = withSetup(useTheme)
    expect(result.theme.value).toBe('dark')
    expect(html().getAttribute('data-theme')).toBe('dark')
    wrapper.unmount()
  })

  it('ignores a corrupt stored value', () => {
    localStorage.setItem('rag_theme', 'sepia')
    const { result, wrapper } = withSetup(useTheme)
    expect(result.theme.value).toBe('light')
    wrapper.unmount()
  })

  it('toggling sets data-theme on <html> and persists the choice', () => {
    const { result, wrapper } = withSetup(useTheme)
    result.toggleTheme()
    expect(result.theme.value).toBe('dark')
    expect(html().getAttribute('data-theme')).toBe('dark')
    expect(localStorage.getItem('rag_theme')).toBe('dark')
    result.toggleTheme()
    expect(html().getAttribute('data-theme')).toBe('light')
    expect(localStorage.getItem('rag_theme')).toBe('light')
    wrapper.unmount()
  })
})
