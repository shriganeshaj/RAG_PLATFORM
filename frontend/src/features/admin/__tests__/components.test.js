import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import ConfirmDialog from '@/features/admin/components/ConfirmDialog.vue'
import PaginationBar from '@/features/admin/components/PaginationBar.vue'
import StatCard from '@/features/admin/components/StatCard.vue'
import StateBlock from '@/features/admin/components/StateBlock.vue'

const withTeleportStub = { global: { stubs: { teleport: true } } }

describe('StateBlock', () => {
  it('shows loading only while there is no data yet', () => {
    const w = mount(StateBlock, { props: { loading: true }, slots: { default: '<p id="content">data</p>' } })
    expect(w.text()).toContain('Loading')
    expect(w.find('#content').exists()).toBe(false)
  })

  it('keeps showing data while a refresh is in flight', () => {
    const w = mount(StateBlock, { props: { loading: true, hasData: true }, slots: { default: '<p id="content">data</p>' } })
    expect(w.find('#content').exists()).toBe(true)
  })

  it('shows the error with a retry that emits', async () => {
    const w = mount(StateBlock, { props: { error: 'Boom' } })
    expect(w.get('[role=alert]').text()).toContain('Boom')
    await w.get('button').trigger('click')
    expect(w.emitted('retry')).toHaveLength(1)
  })

  it('shows an unavailable reason without a retry button', () => {
    const w = mount(StateBlock, { props: { unavailable: 'Telemetry is platform-wide.' } })
    expect(w.get('[data-test=unavailable]').text()).toContain('platform-wide')
    expect(w.find('button').exists()).toBe(false)
  })

  it('shows the empty message', () => {
    const w = mount(StateBlock, { props: { empty: true, emptyText: 'No documents.' } })
    expect(w.get('[data-test=empty]').text()).toBe('No documents.')
  })

  it('an error outranks stale data', () => {
    const w = mount(StateBlock, { props: { error: 'x', hasData: true }, slots: { default: '<p id="content"/>' } })
    expect(w.find('#content').exists()).toBe(false)
  })
})

describe('StatCard', () => {
  it('renders a dash, never a zero, when the value is missing', () => {
    expect(mount(StatCard, { props: { label: 'P95', value: null } }).text()).toContain('—')
    expect(mount(StatCard, { props: { label: 'P95', value: '—' } }).text()).not.toContain('0')
  })
  it('renders a real value with its unit', () => {
    const w = mount(StatCard, { props: { label: 'Users', value: '12', unit: 'ms' } })
    expect(w.text()).toContain('12')
    expect(w.text()).toContain('ms')
  })
})

describe('PaginationBar', () => {
  it('reports the visible range and disables Previous on the first page', () => {
    const w = mount(PaginationBar, { props: { total: 60, limit: 25, offset: 0 } })
    expect(w.text()).toContain('1–25 of 60')
    const [prev, next] = w.findAll('button')
    expect(prev.attributes('disabled')).toBeDefined()
    expect(next.attributes('disabled')).toBeUndefined()
  })

  it('emits the next offset and stops at the last page', async () => {
    const w = mount(PaginationBar, { props: { total: 60, limit: 25, offset: 25 } })
    await w.findAll('button')[1].trigger('click')
    expect(w.emitted('update:offset')[0]).toEqual([50])
    await w.setProps({ offset: 50 })
    expect(w.findAll('button')[1].attributes('disabled')).toBeDefined()
  })

  it('renders nothing for an empty result', () => {
    expect(mount(PaginationBar, { props: { total: 0, limit: 25 } }).find('nav').exists()).toBe(false)
  })
})

describe('ConfirmDialog', () => {
  const props = { open: true, title: 'Delete document', message: 'This cannot be undone.', confirmLabel: 'Delete' }

  it('is an accessible modal dialog', () => {
    const w = mount(ConfirmDialog, { props, ...withTeleportStub })
    const dialog = w.get('[role=dialog]')
    expect(dialog.attributes('aria-modal')).toBe('true')
    expect(dialog.attributes('aria-labelledby')).toBeTruthy()
    expect(w.text()).toContain('This cannot be undone.')
  })

  it('renders nothing while closed', () => {
    expect(mount(ConfirmDialog, { props: { ...props, open: false }, ...withTeleportStub }).find('[role=dialog]').exists()).toBe(false)
  })

  it('emits confirm and cancel from their buttons', async () => {
    const w = mount(ConfirmDialog, { props, ...withTeleportStub })
    await w.get('[data-test=confirm]').trigger('click')
    await w.get('[data-test=cancel]').trigger('click')
    expect(w.emitted('confirm')).toHaveLength(1)
    expect(w.emitted('cancel')).toHaveLength(1)
  })

  it('cancels on Escape', async () => {
    const w = mount(ConfirmDialog, { props, ...withTeleportStub })
    await w.get('[role=dialog]').trigger('keydown', { key: 'Escape' })
    expect(w.emitted('cancel')).toHaveLength(1)
  })

  it('cannot be cancelled or re-confirmed while the action is running', async () => {
    const w = mount(ConfirmDialog, { props: { ...props, busy: true }, ...withTeleportStub })
    expect(w.get('[data-test=confirm]').attributes('disabled')).toBeDefined()
    expect(w.get('[data-test=cancel]').attributes('disabled')).toBeDefined()
    await w.get('[role=dialog]').trigger('keydown', { key: 'Escape' })
    expect(w.emitted('cancel')).toBeUndefined()
  })

  it('shows a failure inside the dialog and stays open', () => {
    const w = mount(ConfirmDialog, { props: { ...props, error: 'Your role may not change this account.' }, ...withTeleportStub })
    expect(w.get('[role=alert]').text()).toContain('may not change')
    expect(w.find('[role=dialog]').exists()).toBe(true)
  })

  it('uses the danger style for destructive actions', () => {
    const w = mount(ConfirmDialog, { props: { ...props, danger: true }, ...withTeleportStub })
    expect(w.get('[data-test=confirm]').classes()).toContain('adm-btn-danger')
  })
})
