import { beforeEach, describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { createRouter, createMemoryHistory } from 'vue-router'
import ChatHeader from '@/features/chat/components/ChatHeader.vue'
import { useWorkspacePanels, WIDE_WINDOW } from '@/features/chat/composables/useWorkspacePanels'

const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: { template: '<div/>' } }, { path: '/traces', component: { template: '<div/>' } }] })
const mountHeader = (props = {}) => mount(ChatHeader, { props: { collectionName: 'KB', ...props }, global: { plugins: [router] } })

let panels
beforeEach(() => {
  localStorage.clear()
  panels = useWorkspacePanels()
  panels.setEvidenceOpen(true)
})

describe('Evidence panel as a sidebar you open and close', () => {
  it('has a header button that shows whether the panel is open', async () => {
    const w = mountHeader()
    const btn = w.get('[data-test=evidence-toggle]')
    expect(btn.attributes('aria-pressed')).toBe('true')
    await btn.trigger('click')
    expect(panels.evidenceOpen.value).toBe(false)
    expect(btn.attributes('aria-pressed')).toBe('false')
    await btn.trigger('click')
    expect(panels.evidenceOpen.value).toBe(true)
  })

  it('shows how much evidence the latest answer has, so a closed panel is not a mystery', () => {
    expect(mountHeader({ evidenceCount: 5 }).get('[data-test=evidence-toggle-count]').text()).toBe('5')
    expect(mountHeader({ evidenceCount: 0 }).find('[data-test=evidence-toggle-count]').exists()).toBe(false)
  })

  it('remembers the choice in this browser', async () => {
    const w = mountHeader()
    await w.get('[data-test=evidence-toggle]').trigger('click')
    expect(localStorage.getItem('rag_evidence_open')).toBe('0')
  })

  it('no longer hides the toggle in the overflow menu', async () => {
    const w = mountHeader()
    await w.get('[data-test=header-more]').trigger('click')
    expect(w.find('[data-test=toggle-evidence]').exists()).toBe(false)
  })

  it('opens by default only where there is room beside the conversation', () => {
    expect(WIDE_WINDOW).toBeGreaterThanOrEqual(1400)
  })
})
