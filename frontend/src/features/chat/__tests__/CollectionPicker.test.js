import { beforeEach, describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { createRouter, createMemoryHistory } from 'vue-router'
import CollectionPicker from '@/features/chat/components/CollectionPicker.vue'
import { useChatStore } from '@/stores/chat'
import { settle } from '@/__tests__/helpers'

const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/', component: { template: '<div/>' } }, { path: '/collections', component: { template: '<div/>' } }] })
const kb = (id, name, over = {}) => ({ id, name, description: '', document_count: 3, visibility: 'tenant', ...over })
const LIST = [kb('c1', 'MKCL Knowledge Base', { document_count: 5 }), kb('c2', 'HR Policies', { visibility: 'private', document_count: 1 }), kb('c3', 'Finance')]

let chat
beforeEach(() => {
  chat = useChatStore()
  chat.selectedCollectionId = 'c1'
})

const mountPicker = (collections = LIST) => mount(CollectionPicker, { props: { collections }, global: { plugins: [router] }, attachTo: document.body })

describe('CollectionPicker', () => {
  it('says which knowledge base is active and what is in it', () => {
    const w = mountPicker()
    expect(w.get('[data-test=kb-current]').text()).toBe('MKCL Knowledge Base')
    expect(w.text()).toContain('5 documents')
  })

  it('invites a choice when none is selected', () => {
    chat.selectedCollectionId = ''
    expect(mountPicker().get('[data-test=kb-current]').text()).toBe('Choose a knowledge base')
  })

  it('lists every knowledge base with its size and who can see it, marking the current one', async () => {
    const w = mountPicker()
    await w.get('[data-test=collection-select]').trigger('click')
    const options = w.findAll('[data-test=kb-option]')
    expect(options).toHaveLength(3)
    expect(options[0].attributes('aria-selected')).toBe('true')
    expect(options[1].text()).toContain('1 document')
    expect(options[1].text()).toContain('Private')
    expect(options[0].text()).toContain('Shared with your organisation')
  })

  it('switches knowledge base on click and closes', async () => {
    const w = mountPicker()
    await w.get('[data-test=collection-select]').trigger('click')
    await w.findAll('[data-test=kb-option]')[1].trigger('click')
    expect(chat.selectedCollectionId).toBe('c2')
    expect(w.find('[data-test=collection-menu]').exists()).toBe(false)
    expect(w.get('[data-test=kb-current]').text()).toBe('HR Policies')
  })

  it('works from the keyboard: arrow opens, arrows move, Enter chooses', async () => {
    const w = mountPicker()
    await w.get('[data-test=collection-select]').trigger('keydown', { key: 'ArrowDown' })
    expect(w.find('[data-test=collection-menu]').exists()).toBe(true)
    const list = w.get('[role=listbox]')
    await list.trigger('keydown', { key: 'ArrowDown' })
    await list.trigger('keydown', { key: 'Enter' })
    expect(chat.selectedCollectionId).toBe('c2')
  })

  it('closes on Escape and on a click outside', async () => {
    const w = mountPicker()
    await w.get('[data-test=collection-select]').trigger('click')
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await settle()
    expect(w.find('[data-test=collection-menu]').exists()).toBe(false)
    await w.get('[data-test=collection-select]').trigger('click')
    document.body.dispatchEvent(new Event('pointerdown', { bubbles: true }))
    await settle()
    expect(w.find('[data-test=collection-menu]').exists()).toBe(false)
  })

  it('offers search only when there are many, and filters by name', async () => {
    const few = mountPicker()
    await few.get('[data-test=collection-select]').trigger('click')
    expect(few.find('[data-test=kb-search]').exists()).toBe(false)

    const many = mountPicker(Array.from({ length: 8 }, (_, i) => kb(`k${i}`, i === 5 ? 'Legal archive' : `Base ${i}`)))
    await many.get('[data-test=collection-select]').trigger('click')
    await many.get('[data-test=kb-search]').setValue('legal')
    expect(many.findAll('[data-test=kb-option]')).toHaveLength(1)
    await many.get('[data-test=kb-search]').setValue('zzz')
    expect(many.get('[data-test=kb-none]').text()).toContain('zzz')
  })

  it('points to creating one when there are none', async () => {
    chat.selectedCollectionId = ''
    const w = mountPicker([])
    await w.get('[data-test=collection-select]').trigger('click')
    expect(w.get('[data-test=kb-empty]').text()).toContain('No knowledge bases yet')
  })
})
