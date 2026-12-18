<template>
  <div ref="root" class="kb">
    <div class="kb-top">
      <span id="kb-label" class="kb-label">Knowledge base</span>
      <RouterLink to="/collections" class="kb-manage" title="Create or manage knowledge bases">Manage</RouterLink>
    </div>

    <button
      ref="trigger" type="button" class="kb-trigger" :class="{ 'is-open': open }" aria-haspopup="listbox" :aria-expanded="open"
      aria-labelledby="kb-label" data-test="collection-select" @click="toggle" @keydown="onTriggerKey"
    >
      <span class="kb-icon" aria-hidden="true"><Icon name="layers" :size="18" :stroke-width="1.6" /></span>
      <span class="kb-text">
        <span class="kb-name" data-test="kb-current">{{ current ? current.name : 'Choose a knowledge base' }}</span>
        <span v-if="current" class="kb-meta">{{ meta(current) }}</span>
      </span>
      <Icon name="chevronDown" :size="16" class="kb-chev" :class="{ 'is-open': open }" />
    </button>

    <div v-if="open" class="kb-pop" :class="{ 'is-up': flipUp }" role="presentation" data-test="collection-menu">
      <label v-if="collections.length > SEARCH_FROM" class="kb-search">
        <Icon name="search" :size="14" class="kb-search-icon" />
        <input ref="searchEl" v-model="q" type="search" placeholder="Search knowledge bases" aria-label="Search knowledge bases" data-test="kb-search" @keydown="onListKey" />
      </label>

      <ul class="kb-list" role="listbox" aria-labelledby="kb-label" tabindex="-1" @keydown="onListKey">
        <li
          v-for="(c, i) in shown" :key="c.id" role="option" class="kb-option" :class="{ 'is-selected': c.id === store.selectedCollectionId, 'is-hot': i === hot }"
          :aria-selected="c.id === store.selectedCollectionId" :title="c.description || c.name" data-test="kb-option" @click="choose(c)" @mousemove="hot = i"
        >
          <span class="kb-opt-icon" aria-hidden="true"><Icon name="layers" :size="16" :stroke-width="1.6" /></span>
          <span class="kb-opt-text">
            <span class="kb-opt-name">{{ c.name }}</span>
            <span class="kb-opt-meta">{{ meta(c) }}</span>
          </span>
          <Icon v-if="c.id === store.selectedCollectionId" name="check" :size="16" :stroke-width="2.2" class="kb-check" />
        </li>
      </ul>

      <p v-if="!collections.length" class="kb-empty" data-test="kb-empty">
        No knowledge bases yet. <RouterLink to="/collections" @click="open = false">Create one</RouterLink> and upload documents to ask questions.
      </p>
      <p v-else-if="!shown.length" class="kb-empty" data-test="kb-none">No knowledge base matches “{{ q }}”.</p>
    </div>
  </div>
</template>

<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import Icon from '@/components/Icon.vue'
import { useDismiss } from '@/composables/useDismiss'
import { useChatStore } from '@/stores/chat'

// The knowledge base (collection) every question is asked against. A real listbox rather than a native
// <select>, so each entry can say what is in it (document count, who can see it); the choice lives in the
// chat store, and switching clears a document selection that belongs to the old one (see
// useCollectionSources).
const props = defineProps({
  collections: { type: Array, default: () => [] },
})
const store = useChatStore()

const SEARCH_FROM = 6
const open = ref(false)
const q = ref('')
const hot = ref(0)
const flipUp = ref(false)
const root = ref(null)
const trigger = ref(null)
const searchEl = ref(null)
useDismiss(root, open, () => { open.value = false })

const current = computed(() => props.collections.find((c) => c.id === store.selectedCollectionId) || null)
const shown = computed(() => {
  const needle = q.value.trim().toLowerCase()
  return needle ? props.collections.filter((c) => c.name.toLowerCase().includes(needle)) : props.collections
})

const VISIBILITY = { tenant: 'Shared with your organisation', private: 'Private', restricted: 'Restricted access' }
function meta(c) {
  const n = Number(c.document_count) || 0
  const docs = `${n} document${n === 1 ? '' : 's'}`
  return VISIBILITY[c.visibility] ? `${docs} · ${VISIBILITY[c.visibility]}` : docs
}

async function toggle() {
  if (open.value) {
    open.value = false
    return
  }
  q.value = ''
  hot.value = Math.max(0, shown.value.findIndex((c) => c.id === store.selectedCollectionId))
  // Open upwards when there is not room below (a short window, or the picker low in the column).
  const rect = trigger.value?.getBoundingClientRect?.()
  flipUp.value = Boolean(rect) && rect.bottom + 300 > window.innerHeight && rect.top > 300
  open.value = true
  await nextTick()
  searchEl.value?.focus()
}

function choose(c) {
  store.selectedCollectionId = c.id
  open.value = false
  trigger.value?.focus()
}

function onTriggerKey(e) {
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    e.preventDefault()
    if (!open.value) toggle()
  }
}
function onListKey(e) {
  if (!shown.value.length) return
  if (e.key === 'ArrowDown') { e.preventDefault(); hot.value = (hot.value + 1) % shown.value.length }
  else if (e.key === 'ArrowUp') { e.preventDefault(); hot.value = (hot.value - 1 + shown.value.length) % shown.value.length }
  else if (e.key === 'Enter') { e.preventDefault(); choose(shown.value[Math.min(hot.value, shown.value.length - 1)]) }
}
watch(q, () => { hot.value = 0 })
</script>

<style scoped>
.kb { position: relative; flex-shrink: 0; }
.kb-top { display: flex; align-items: baseline; justify-content: space-between; margin-bottom: 6px; }
.kb-label { font-size: 13px; font-weight: 700; color: var(--color-text); }
.kb-manage { font-size: 12px; font-weight: 600; color: var(--color-accent); text-decoration: none; }
.kb-manage:hover { text-decoration: underline; }

.kb-trigger {
  display: flex; align-items: center; gap: 10px; width: 100%; min-height: 48px; padding: 6px 12px; text-align: left; cursor: pointer;
  border: 1px solid var(--color-border); border-radius: var(--radius-md); background: var(--color-surface); color: var(--color-text); font: inherit;
  transition: border-color var(--transition-fast), box-shadow var(--transition-fast);
}
.kb-trigger:hover { border-color: var(--color-border-strong); }
.kb-trigger:focus-visible, .kb-trigger.is-open { outline: none; border-color: var(--color-accent); box-shadow: 0 0 0 3px var(--color-accent-weak); }
.kb-icon { display: grid; place-items: center; width: 32px; height: 32px; flex-shrink: 0; border-radius: 9px; background: var(--color-accent-soft); color: var(--color-accent); }
.kb-text { display: flex; flex-direction: column; min-width: 0; flex: 1; line-height: 1.3; }
.kb-name { font-size: 14px; font-weight: 700; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.kb-meta { font-size: 12px; color: var(--color-text-faint); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.kb-chev { flex-shrink: 0; color: var(--color-text-muted); transition: transform var(--transition-fast); }
.kb-chev.is-open { transform: rotate(180deg); }

.kb-pop {
  position: absolute; z-index: 40; left: 0; right: 0; top: calc(100% + 6px); display: flex; flex-direction: column; max-height: min(320px, 60vh);
  padding: 6px; background: var(--color-surface); border: 1px solid var(--color-border); border-radius: var(--radius-md); box-shadow: var(--shadow-lg);
}
.kb-pop.is-up { top: auto; bottom: calc(100% + 6px); }
.kb-search { position: relative; display: block; margin: 2px 2px 6px; flex-shrink: 0; }
.kb-search-icon { position: absolute; left: 10px; top: 50%; transform: translateY(-50%); color: var(--color-text-faint); pointer-events: none; }
.kb-search input {
  width: 100%; height: 36px; padding: 0 10px 0 30px; border: 1px solid var(--color-border); border-radius: var(--radius-sm);
  background: var(--color-surface); color: var(--color-text); font: inherit; font-size: 13px;
}
.kb-search input:focus { outline: none; border-color: var(--color-accent); box-shadow: 0 0 0 3px var(--color-accent-weak); }
.kb-list { list-style: none; margin: 0; padding: 0; overflow-y: auto; min-height: 0; display: flex; flex-direction: column; gap: 2px; }
.kb-option { display: flex; align-items: center; gap: 10px; padding: 8px 10px; border-radius: var(--radius-sm); cursor: pointer; }
.kb-option.is-hot { background: var(--color-surface-sunken); }
.kb-option.is-selected { background: var(--color-accent-weak); }
.kb-opt-icon { display: grid; place-items: center; width: 28px; height: 28px; flex-shrink: 0; border-radius: 8px; background: var(--color-surface-sunken); color: var(--color-text-muted); }
.kb-option.is-selected .kb-opt-icon { background: var(--color-accent-soft); color: var(--color-accent); }
.kb-opt-text { display: flex; flex-direction: column; min-width: 0; flex: 1; line-height: 1.3; }
.kb-opt-name { font-size: 13.5px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.kb-option.is-selected .kb-opt-name { color: var(--color-accent); }
.kb-opt-meta { font-size: 11.5px; color: var(--color-text-faint); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.kb-check { color: var(--color-accent); flex-shrink: 0; }
.kb-empty { margin: 0; padding: 10px; font-size: 13px; line-height: 1.5; color: var(--color-text-muted); }
.kb-empty a { color: var(--color-accent); font-weight: 600; }
</style>
