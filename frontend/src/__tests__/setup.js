import { config } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach } from 'vitest'

// A fresh Pinia per test: stores never leak state between tests, and every mounted
// component (plus the router guard, which reaches stores outside components) sees it.
beforeEach(() => {
  const pinia = createPinia()
  setActivePinia(pinia)
  config.global.plugins = [pinia]
})
