<template>
  <section class="dp" aria-label="Documents">
    <div class="dp-head">
      <h3 class="dp-title">Documents <span class="dp-count mono" data-test="doc-count">{{ documents.length }}</span></h3>
      <RouterLink to="/collections" class="dp-add" title="Add documents to a collection"><Icon name="plus" :size="14" :stroke-width="2" /> Add</RouterLink>
    </div>

    <div class="dp-tools">
      <label class="dp-search">
        <Icon name="search" :size="15" class="dp-search-icon" />
        <input v-model="search" type="search" class="dp-search-input" placeholder="Search documents..." aria-label="Search documents" data-test="doc-search" />
      </label>
      <div ref="filterRoot" class="dp-filter-wrap">
        <button
          type="button" class="dp-filter" :class="{ 'is-on': family !== 'all' }" aria-haspopup="true" :aria-expanded="filterOpen"
          aria-label="Filter by type" title="Filter by type" data-test="doc-filter" @click="filterOpen = !filterOpen"
        ><Icon name="filter" :size="15" /></button>
        <div v-if="filterOpen" class="dp-filter-menu" role="menu">
          <button
            v-for="f in DOC_FAMILIES" :key="f.key" type="button" role="menuitemradio" class="dp-filter-item"
            :class="{ 'is-active': family === f.key }" :aria-checked="family === f.key" @click="setFamily(f.key)"
          >{{ f.label }} <Icon v-if="family === f.key" name="check" :size="13" :stroke-width="2.2" /></button>
        </div>
      </div>
    </div>

    <!-- The default scope, as a real choice: with it selected the whole knowledge base is searched. -->
    <button
      v-if="documents.length" type="button" class="dp-all" :class="{ 'is-active': !store.selectedDocumentId }"
      :aria-pressed="!store.selectedDocumentId" data-test="doc-all" @click="store.selectedDocumentId = ''"
    >
      <span class="dp-all-icon" aria-hidden="true"><Icon name="layers" :size="16" :stroke-width="1.6" /></span>
      <span class="dp-text">
        <span class="dp-name">All documents</span>
        <span class="dp-sub">Search the whole knowledge base</span>
      </span>
      <span class="dp-radio" :class="{ 'is-on': !store.selectedDocumentId }" aria-hidden="true">
        <Icon v-if="!store.selectedDocumentId" name="check" :size="12" :stroke-width="3" />
      </span>
    </button>

    <div class="dp-list" role="listbox" aria-label="Documents in this collection">
      <button
        v-for="(d, i) in shown" :key="d.id" type="button" role="option" class="dp-item"
        :class="{ 'is-active': store.selectedDocumentId === d.id }" :aria-selected="store.selectedDocumentId === d.id"
        :title="d.filename" data-test="doc-item" @click="toggle(d)"
      >
        <span class="dp-file" :class="`is-${docFamily(d.filename)}`"><Icon :name="docIconName(d.filename)" :size="22" :stroke-width="1.5" /></span>
        <span class="dp-text">
          <span class="dp-name">{{ d.index }}. {{ d.filename }}</span>
          <span class="dp-sub">{{ docSubtitle(d) }}</span>
        </span>
        <span class="dp-radio" :class="{ 'is-on': store.selectedDocumentId === d.id }" aria-hidden="true">
          <Icon v-if="store.selectedDocumentId === d.id" name="check" :size="12" :stroke-width="3" />
        </span>
      </button>
      <p v-if="store.selectedCollectionId && !documents.length" class="dp-empty">
        No documents yet. <RouterLink to="/collections">Upload some</RouterLink>.
      </p>
      <p v-else-if="documents.length && !shown.length" class="dp-empty" data-test="doc-none">No documents match.</p>
    </div>

    <p v-if="documents.length" class="dp-foot" data-test="doc-selected">{{ footer }}</p>
  </section>
</template>

<script setup>
import { computed, ref } from 'vue'
import Icon from '@/components/Icon.vue'
import { useDismiss } from '@/composables/useDismiss'
import { DOC_FAMILIES, docFamily, docIconName, docSubtitle } from '@/features/chat/documentInfo'
import { useChatStore } from '@/stores/chat'

// The documents a question can be pinned to. With none selected the whole collection is
// searched; selecting one restricts the answer to that document (the server enforces it).
const props = defineProps({
  documents: { type: Array, default: () => [] },
})
const store = useChatStore()

const search = ref('')
const family = ref('all')
const filterOpen = ref(false)
const filterRoot = ref(null)
useDismiss(filterRoot, filterOpen, () => { filterOpen.value = false })

// Numbered by position in the whole collection, so a number stays put while searching.
const numbered = computed(() => props.documents.map((d, i) => ({ ...d, index: i + 1 })))
const shown = computed(() => {
  const q = search.value.trim().toLowerCase()
  return numbered.value.filter((d) => (
    (family.value === 'all' || docFamily(d.filename) === family.value)
    && (!q || d.filename.toLowerCase().includes(q))
  ))
})

const footer = computed(() => (
  store.selectedDocumentId
    ? `Asking only in 1 of ${props.documents.length} document${props.documents.length === 1 ? '' : 's'}`
    : `Asking across all ${props.documents.length} document${props.documents.length === 1 ? '' : 's'}`
))

function toggle(d) {
  store.selectedDocumentId = store.selectedDocumentId === d.id ? '' : d.id
}
function setFamily(key) {
  family.value = key
  filterOpen.value = false
}
</script>

<style scoped>
.dp { display: flex; flex-direction: column; min-height: 0; flex: 1 1 auto; }
.dp-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: var(--space-2); flex-shrink: 0; }
.dp-title { margin: 0; display: flex; align-items: center; gap: 8px; font-size: 15px; font-weight: 700; }
.dp-count { font-size: 12px; font-weight: 600; padding: 1px 9px; border-radius: var(--radius-full); background: var(--color-surface-sunken); color: var(--color-text-muted); }
.dp-add {
  display: inline-flex; align-items: center; gap: 6px; padding: 5px 12px; border-radius: var(--radius-md); text-decoration: none;
  font-size: 13px; font-weight: 600; color: var(--color-accent); border: 1px solid var(--color-accent-border); background: var(--color-surface);
}
.dp-add:hover { background: var(--color-accent-weak); }

.dp-tools { display: flex; gap: var(--space-2); margin-bottom: var(--space-2); flex-shrink: 0; }
.dp-search { position: relative; flex: 1; min-width: 0; }
.dp-search-icon { position: absolute; left: 12px; top: 50%; transform: translateY(-50%); color: var(--color-text-faint); pointer-events: none; }
.dp-search-input {
  width: 100%; height: 36px; padding: 0 12px 0 34px; border: 1px solid var(--color-border); border-radius: var(--radius-md);
  background: var(--color-surface); color: var(--color-text); font: inherit; font-size: 13.5px;
}
.dp-search-input::placeholder { color: var(--color-text-faint); }
.dp-search-input:focus { outline: none; border-color: var(--color-accent); box-shadow: 0 0 0 3px var(--color-accent-weak); }
.dp-filter-wrap { position: relative; }
.dp-filter {
  display: grid; place-items: center; width: 36px; height: 36px; border: 1px solid var(--color-border); border-radius: var(--radius-md);
  background: var(--color-surface); color: var(--color-text-muted); cursor: pointer;
}
.dp-filter:hover { border-color: var(--color-border-strong); color: var(--color-text); }
.dp-filter.is-on { color: var(--color-accent); border-color: var(--color-accent-border); background: var(--color-accent-weak); }
.dp-filter-menu {
  position: absolute; z-index: 30; right: 0; top: calc(100% + 6px); min-width: 160px; padding: 5px;
  background: var(--color-surface); border: 1px solid var(--color-border); border-radius: var(--radius-md); box-shadow: var(--shadow-lg);
}
.dp-filter-item { display: flex; align-items: center; justify-content: space-between; width: 100%; padding: 8px 10px; border: 0; background: none; border-radius: var(--radius-sm); cursor: pointer; font: inherit; font-size: 13px; color: var(--color-text); }
.dp-filter-item:hover { background: var(--color-surface-sunken); }
.dp-filter-item.is-active { color: var(--color-accent); font-weight: 600; }

.dp-list { flex: 1; min-height: 96px; overflow-y: auto; overflow-x: hidden; display: flex; flex-direction: column; gap: 1px; margin: 0 -4px; padding: 0 4px; }
.dp-item {
  display: flex; align-items: center; gap: 10px; width: 100%; min-width: 0; padding: 6px 10px; text-align: left;
  border: 1px solid transparent; border-radius: var(--radius-md); background: transparent; color: var(--color-text); cursor: pointer; font: inherit;
}
.dp-item:hover { background: var(--color-surface-sunken); }
.dp-item.is-active { background: var(--color-accent-soft); border-color: transparent; }
.dp-file { display: grid; place-items: center; width: 24px; flex-shrink: 0; color: var(--color-text-muted); }
.dp-file.is-pdf { color: #e0443e; }
.dp-file.is-word { color: #2f6fdf; }
.dp-file.is-sheet { color: #17a35a; }
.dp-text { display: flex; flex-direction: column; min-width: 0; flex: 1; line-height: 1.3; }
.dp-name { font-size: 12.5px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.dp-item.is-active .dp-name { color: var(--color-accent); }
.dp-sub { font-size: 11.5px; color: var(--color-text-faint); }
.dp-radio {
  display: grid; place-items: center; width: 18px; height: 18px; flex-shrink: 0; border-radius: 50%;
  border: 1.5px solid var(--color-border-strong); background: var(--color-surface); color: var(--color-accent-contrast);
}
.dp-radio.is-on { border-color: var(--color-accent); background: var(--color-accent); }
.dp-all {
  display: flex; align-items: center; gap: 10px; width: 100%; min-width: 0; margin-bottom: var(--space-2); padding: 7px 10px; flex-shrink: 0;
  text-align: left; cursor: pointer; font: inherit; color: var(--color-text);
  border: 1px dashed var(--color-border-strong); border-radius: var(--radius-md); background: transparent;
}
.dp-all:hover { background: var(--color-surface-sunken); }
.dp-all.is-active { border-style: solid; border-color: var(--color-accent-border); background: var(--color-accent-weak); }
.dp-all.is-active .dp-name { color: var(--color-accent); }
.dp-all-icon { display: grid; place-items: center; width: 24px; flex-shrink: 0; color: var(--color-accent); }
.dp-empty { font-size: 13px; color: var(--color-text-faint); padding: var(--space-3) var(--space-1); margin: 0; }
.dp-empty a { color: var(--color-accent); font-weight: 600; text-decoration: none; }
.dp-foot { flex-shrink: 0; margin: var(--space-2) 0 0; padding-top: var(--space-2); border-top: 1px solid var(--color-border-subtle); font-size: 12.5px; color: var(--color-text-muted); }
</style>
