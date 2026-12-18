<template>
  <section ref="histRoot" class="hist" aria-label="Chat history">
    <div class="hist-head">
      <h2 class="hist-title">Chats</h2>
      <button
        type="button" class="hist-new" :disabled="busy || (!chatSession.currentId && !hasMessages)" data-test="new-chat"
        :title="busy ? 'Wait for the answer to finish, or stop it' : 'Start a new chat'" @click="newChat"
      ><Icon name="plus" :size="15" :stroke-width="2" /> New chat</button>
    </div>

    <div class="hist-tabs" role="tablist" aria-label="Chat filter">
      <button
        v-for="t in TABS" :key="t.key" type="button" role="tab" class="hist-tab" :class="{ 'is-active': tab === t.key }"
        :aria-selected="tab === t.key" :data-test="`tab-${t.key}`" @click="tab = t.key"
      >{{ t.label }}</button>
    </div>

    <p v-if="chatSession.saveError" class="hist-warn" role="alert" data-test="save-error">{{ chatSession.saveError }}</p>

    <div v-if="chatSession.loadingList && !chatSession.conversations.length" class="hist-state" role="status">
      <span class="hist-spinner" aria-hidden="true"></span> Loading chats…
    </div>
    <div v-else-if="chatSession.listError && !chatSession.conversations.length" class="hist-state hist-error" role="alert">
      <span>{{ chatSession.listError }}</span>
      <button type="button" class="hist-link" data-test="retry" @click="loadConversations">Retry</button>
    </div>
    <p v-else-if="tab === 'shared'" class="hist-state" data-test="empty-shared">
      Nothing has been shared with you. Sharing chats isn't available in this version.
    </p>
    <p v-else-if="tab === 'pinned' && !visible.length" class="hist-state" data-test="empty-pinned">
      Pin a chat from its ⋮ menu to keep it here.
    </p>
    <p v-else-if="!chatSession.conversations.length" class="hist-state" data-test="empty">
      Your chats are saved here as you go.
    </p>

    <ul v-else class="hist-list">
      <li v-for="c in visible" :key="c.id" class="hist-item" :class="{ 'is-active': c.id === chatSession.currentId }">
        <template v-if="renamingId === c.id">
          <input
            ref="renameInput" v-model="renameValue" class="hist-rename" maxlength="200" aria-label="Chat title"
            data-test="rename-input" @keydown.enter.prevent="commitRename(c)" @keydown.esc.prevent="renamingId = ''"
            @blur="commitRename(c)"
          />
        </template>
        <template v-else-if="confirmId === c.id">
          <span class="hist-confirm" role="alert">Delete this chat?</span>
          <button type="button" class="hist-link hist-danger" data-test="confirm-delete" @click="remove(c)">Delete</button>
          <button type="button" class="hist-link" data-test="cancel-delete" @click="confirmId = ''">Cancel</button>
        </template>
        <template v-else>
          <button
            type="button" class="hist-open" :disabled="chatSession.opening || (busy && c.id !== chatSession.currentId)"
            :aria-current="c.id === chatSession.currentId ? 'true' : undefined" :title="c.title" data-test="open"
            @click="open(c)"
          >
            <span class="hist-name">
              <Icon v-if="isPinned(c.id)" name="pin" :size="11" class="hist-pin" />{{ c.title }}
            </span>
            <span class="hist-when">{{ ago(c.updated_at) }}</span>
          </button>
          <span class="hist-time" v-if="c.id === chatSession.currentId && menuId !== c.id">{{ clock(c.updated_at) }}</span>
          <span class="hist-more-wrap">
            <button
              type="button" class="hist-more" :aria-label="`Options for ${c.title}`" aria-haspopup="true"
              :aria-expanded="menuId === c.id" data-test="more" @click.stop="menuId = menuId === c.id ? '' : c.id"
            ><Icon name="moreVertical" :size="15" /></button>
            <div v-if="menuId === c.id" ref="menuEl" class="hist-menu" role="menu" data-test="menu">
              <button type="button" role="menuitem" class="hist-menu-item" data-test="pin" @click="pin(c)">
                <Icon name="pin" :size="14" /> {{ isPinned(c.id) ? 'Unpin' : 'Pin' }}
              </button>
              <button type="button" role="menuitem" class="hist-menu-item" :aria-label="`Rename ${c.title}`" data-test="rename" @click="beginRename(c)">
                <Icon name="pen" :size="14" /> Rename
              </button>
              <button type="button" role="menuitem" class="hist-menu-item hist-menu-danger" :aria-label="`Delete ${c.title}`" data-test="delete" @click="beginDelete(c)">
                <Icon name="trash" :size="14" /> Delete
              </button>
            </div>
          </span>
        </template>
      </li>
    </ul>

    <button
      v-if="canExpand" type="button" class="hist-all" data-test="view-all" @click="expanded = !expanded"
    >{{ expanded ? 'Show fewer' : 'View all chats' }} <Icon :name="expanded ? 'chevronUp' : 'arrowRight'" :size="14" /></button>
  </section>
</template>

<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import Icon from '@/components/Icon.vue'
import { useDismiss } from '@/composables/useDismiss'
import { usePinnedChats } from '@/features/chat/composables/usePinnedChats'
import { useChatStore } from '@/stores/chat'
import { useChatSessionStore } from '@/stores/chatSession'

const TABS = [
  { key: 'recent', label: 'Recent' },
  { key: 'pinned', label: 'Pinned' },
  { key: 'shared', label: 'Shared' },
]
const COLLAPSED_COUNT = 5

const chat = useChatStore()
const chatSession = useChatSessionStore()
const {
  deleteConversation, isBusy, loadConversations, openConversation, renameConversation, startNewChat,
} = chatSession
const { isPinned, togglePin, prune } = usePinnedChats()

// Switching away from a chat that is still answering would cut the answer off, so
// those controls wait until it finishes (or the user stops it).
const busy = computed(() => chatSession.liveRun.loading || !chat.isSettled)
const hasMessages = computed(() => chat.messages.length > 0)

const tab = ref('recent')
const expanded = ref(false)

const filtered = computed(() => {
  if (tab.value === 'shared') return []
  if (tab.value === 'pinned') return chatSession.conversations.filter((c) => isPinned(c.id))
  return chatSession.conversations
})
const visible = computed(() => (expanded.value ? filtered.value : filtered.value.slice(0, COLLAPSED_COUNT)))
const canExpand = computed(() => filtered.value.length > COLLAPSED_COUNT)

// Forget pins for chats that were deleted (but only once the list has really loaded).
watch(() => chatSession.conversations.map((c) => c.id), (ids) => { if (ids.length) prune(ids) })

const renamingId = ref('')
const renameValue = ref('')
const renameInput = ref(null)
const confirmId = ref('')
const menuId = ref('')
const emit = defineEmits(['switched'])

// The ⋮ menu closes on an outside click or Escape.
const histRoot = ref(null)
useDismiss(histRoot, computed(() => Boolean(menuId.value)), () => { menuId.value = '' })

async function newChat() {
  if (await startNewChat()) emit('switched')
}
async function open(c) {
  if (isBusy() && c.id !== chatSession.currentId) return
  if (await openConversation(c.id)) emit('switched')
}

function pin(c) {
  menuId.value = ''
  togglePin(c.id)
}
async function beginRename(c) {
  menuId.value = ''
  renamingId.value = c.id
  renameValue.value = c.title
  await nextTick()
  const el = Array.isArray(renameInput.value) ? renameInput.value[0] : renameInput.value
  el?.focus()
  el?.select()
}
function beginDelete(c) {
  menuId.value = ''
  confirmId.value = c.id
}
async function commitRename(c) {
  if (renamingId.value !== c.id) return // already committed or cancelled
  const title = renameValue.value.trim()
  renamingId.value = ''
  if (!title || title === c.title) return
  try {
    await renameConversation(c.id, title)
  } catch {
    chatSession.saveError = 'Could not rename that chat.'
  }
}
async function remove(c) {
  confirmId.value = ''
  try {
    await deleteConversation(c.id)
    emit('switched')
  } catch {
    chatSession.saveError = 'Could not delete that chat.'
  }
}

// "just now", "5 min ago", "3 h ago", "Yesterday", "2 days ago", then a date.
function ago(iso) {
  const t = new Date(iso).getTime()
  if (Number.isNaN(t)) return ''
  const s = Math.max(0, (Date.now() - t) / 1000)
  if (s < 60) return 'Just now'
  if (s < 3600) return `${Math.floor(s / 60)} min ago`
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`
  if (s < 172800) return 'Yesterday'
  if (s < 7 * 86400) return `${Math.floor(s / 86400)} days ago`
  return new Date(t).toLocaleDateString(undefined, { day: 'numeric', month: 'short' })
}
function clock(iso) {
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })
}

</script>

<style scoped>
.hist { display: flex; flex-direction: column; min-height: 0; min-width: 0; }
.hist-head, .hist-tabs, .hist-all { flex-shrink: 0; }
.hist-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: var(--space-3); }
.hist-title { margin: 0; font-size: 16px; font-weight: 700; letter-spacing: -0.01em; }
.hist-new {
  display: inline-flex; align-items: center; gap: 6px; font: inherit; font-size: 13px; font-weight: 600; cursor: pointer;
  padding: 8px 14px; border-radius: var(--radius-md); color: var(--color-accent); background: var(--color-surface);
  border: 1px solid var(--color-accent-border);
}
.hist-new:hover:not(:disabled) { background: var(--color-accent-weak); }
.hist-new:disabled { opacity: 0.45; cursor: default; }

.hist-tabs { display: flex; gap: var(--space-5); border-bottom: 1px solid var(--color-border); margin-bottom: var(--space-3); }
.hist-tab {
  position: relative; padding: 8px 2px 10px; border: 0; background: none; cursor: pointer; font: inherit; font-size: 13.5px;
  font-weight: 600; color: var(--color-text-muted);
}
.hist-tab:hover { color: var(--color-text); }
.hist-tab.is-active { color: var(--color-accent); }
.hist-tab.is-active::after { content: ''; position: absolute; left: 0; right: 0; bottom: -1px; height: 2px; background: var(--color-accent); border-radius: 2px; }

.hist-warn { margin: 0 0 var(--space-2); font-size: 12px; color: var(--color-block); }
.hist-state { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin: 0; font-size: 12.5px; color: var(--color-text-muted); padding: var(--space-3) 0; line-height: 1.5; }
.hist-error { color: var(--color-block); }
.hist-spinner { width: 12px; height: 12px; border: 2px solid var(--color-border); border-top-color: var(--color-accent); border-radius: 50%; animation: hist-spin 0.7s linear infinite; }
@keyframes hist-spin { to { transform: rotate(360deg); } }

.hist-list { list-style: none; margin: 0; padding: 0 2px 0 0; display: flex; flex-direction: column; gap: 2px; flex: 1 1 auto; min-height: 0; overflow-y: auto; overflow-x: hidden; }
.hist-item { position: relative; display: flex; align-items: center; gap: 4px; border-radius: var(--radius-md); padding-right: 4px; }
.hist-item:hover, .hist-item:focus-within { background: var(--color-surface-sunken); }
.hist-item.is-active { background: var(--color-accent-soft); }
.hist-open {
  flex: 1; min-width: 0; display: flex; flex-direction: column; align-items: flex-start; gap: 1px; text-align: left;
  font: inherit; padding: 7px 12px; background: none; border: none; color: var(--color-text); cursor: pointer;
}
.hist-open:disabled { cursor: default; opacity: 0.55; }
.hist-name { display: inline-flex; align-items: center; gap: 5px; width: 100%; font-size: 13.5px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.hist-item.is-active .hist-name { color: var(--color-accent); }
.hist-pin { color: var(--color-accent); flex-shrink: 0; }
.hist-when { font-size: 12px; color: var(--color-text-faint); }
.hist-time { font-size: 12px; color: var(--color-text-muted); white-space: nowrap; }
.hist-item.is-active .hist-when { display: none; }

.hist-more-wrap { position: relative; }
.hist-more { display: grid; place-items: center; width: 26px; height: 26px; border: 0; border-radius: 6px; background: none; cursor: pointer; color: var(--color-text-muted); opacity: 0; }
.hist-item:hover .hist-more, .hist-item:focus-within .hist-more, .hist-item.is-active .hist-more, .hist-more[aria-expanded='true'] { opacity: 1; }
.hist-more:hover { background: var(--color-surface); color: var(--color-text); }
.hist-menu {
  position: absolute; z-index: 30; right: 0; top: calc(100% + 4px); min-width: 150px; padding: 5px;
  background: var(--color-surface); border: 1px solid var(--color-border); border-radius: var(--radius-md); box-shadow: var(--shadow-lg);
}
.hist-menu-item { display: flex; align-items: center; gap: 9px; width: 100%; padding: 8px 10px; border: 0; background: none; border-radius: var(--radius-sm); cursor: pointer; font: inherit; font-size: 13px; color: var(--color-text); text-align: left; }
.hist-menu-item:hover { background: var(--color-surface-sunken); }
.hist-menu-danger { color: var(--color-block); }

.hist-rename {
  flex: 1; min-width: 0; font: inherit; font-size: 13.5px; margin: 4px 6px; padding: 7px 10px; color: var(--color-text);
  background: var(--color-surface); border: 1px solid var(--color-accent); border-radius: var(--radius-sm); outline: none;
}
.hist-confirm { flex: 1; font-size: 13px; padding: 10px 12px; color: var(--color-text); }
.hist-link { font: inherit; font-size: 12.5px; font-weight: 600; background: none; border: none; cursor: pointer; padding: 4px 6px; color: var(--color-accent); }
.hist-link:hover { text-decoration: underline; }
.hist-danger { color: var(--color-block); }

.hist-all {
  display: inline-flex; align-items: center; gap: 6px; align-self: flex-start; margin-top: var(--space-3); padding: 6px 4px;
  border: 0; background: none; cursor: pointer; font: inherit; font-size: 13.5px; font-weight: 600; color: var(--color-accent);
}
.hist-all:hover { text-decoration: underline; }
@media (hover: none) { .hist-more { opacity: 1; } }
@media (prefers-reduced-motion: reduce) { .hist-spinner { animation-duration: 2s; } }
</style>
