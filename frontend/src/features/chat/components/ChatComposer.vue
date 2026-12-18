<template>
  <div ref="root" class="cc">
    <div class="cc-box" :class="{ 'is-focus': focused }">
      <!-- A question pinned to one document: shown so the scope is never a surprise. -->
      <div v-if="scopedDoc" class="cc-scope" data-test="scope-chip">
        <Icon name="atSign" :size="13" /> Only in <strong>{{ scopedDoc.filename }}</strong>
        <button type="button" class="cc-scope-x" aria-label="Search all documents" data-test="scope-clear" @click="store.selectedDocumentId = ''">
          <Icon name="close" :size="12" :stroke-width="2.2" />
        </button>
      </div>

      <textarea
        id="chat-input" ref="inputRef" v-model="query" class="cc-input" rows="1" :disabled="loading" data-test="composer"
        :placeholder="loading ? 'Waiting for response…' : 'Type your question...  (Enter to send)'"
        @keydown="onKeydown" @input="onInput" @focus="focused = true" @blur="focused = false"
      ></textarea>

      <div class="cc-row">
        <div class="cc-tools">
          <RouterLink to="/collections" class="cc-tool" title="Add documents to a collection" aria-label="Add documents" data-test="tool-attach">
            <Icon name="paperclip" :size="19" :stroke-width="1.6" />
          </RouterLink>
          <button type="button" class="cc-tool" :class="{ 'is-on': pop === 'source' }" title="Search only one source (@)" aria-label="Choose a source"
                  aria-haspopup="true" :aria-expanded="pop === 'source'" :disabled="loading || !documents.length" data-test="tool-source" @click="toggle('source')">
            <Icon name="atSign" :size="19" :stroke-width="1.6" />
          </button>
          <button type="button" class="cc-tool" title="Insert a code block" aria-label="Insert a code block" :disabled="loading" data-test="tool-code" @click="insertCode">
            <Icon name="code" :size="19" :stroke-width="1.6" />
          </button>
          <RouterLink to="/mcp" class="cc-tool" title="Guardrails: how every answer is gated" aria-label="Guardrails" data-test="tool-guardrails">
            <Icon name="shield" :size="19" :stroke-width="1.6" />
          </RouterLink>
        </div>

        <div class="cc-send">
          <button
            v-if="loading" type="button" class="cc-stop" id="stop-btn" :disabled="!activeStream || activeStream.stopping"
            :title="activeStream?.stopping ? 'Stopping…' : 'Stop generating'" aria-label="Stop generating" @click="emit('stop')"
          >
            <span class="cc-stop-square" aria-hidden="true"></span>{{ activeStream?.stopping ? 'Stopping…' : 'Stop' }}
          </button>
          <div v-else class="cc-split">
            <button type="button" class="cc-go" :disabled="!canSubmit" id="send-btn" aria-label="Send" data-test="send" @click="emit('submit')">
              <Icon name="send" :size="19" :stroke-width="2" />
            </button>
            <button type="button" class="cc-go-more" :disabled="!canSubmit" aria-haspopup="true" :aria-expanded="pop === 'length'"
                    aria-label="Send at a chosen length" data-test="send-more" @click="toggle('length')">
              <Icon name="chevronDown" :size="16" :stroke-width="2" />
            </button>
          </div>
        </div>
      </div>

      <!-- One-shot length for THIS message, without touching the saved default. -->
      <div v-if="pop === 'length'" class="cc-pop cc-pop-right" role="menu" data-test="length-menu">
        <div class="cc-pop-title">Send this question as</div>
        <button v-for="opt in ANSWER_STYLES" :key="opt.key" type="button" role="menuitem" class="cc-pop-item" @click="sendAs(opt.key)">
          <span class="cc-pop-name">{{ opt.label }}</span><span class="cc-pop-hint">{{ opt.hint }}</span>
        </button>
      </div>

      <div v-if="pop === 'source'" class="cc-pop" role="listbox" aria-label="Documents" data-test="source-menu">
        <div class="cc-pop-title">Ask only in…</div>
        <button type="button" role="option" class="cc-pop-item" :class="{ 'is-active': !store.selectedDocumentId }" @click="pickSource('')">
          <span class="cc-pop-name">All documents</span>
        </button>
        <button v-for="d in documents" :key="d.id" type="button" role="option" class="cc-pop-item" :class="{ 'is-active': store.selectedDocumentId === d.id }" data-test="source-option" @click="pickSource(d.id)">
          <span class="cc-pop-name">{{ d.filename }}</span>
        </button>
      </div>

      <div v-if="pop === 'prompts'" class="cc-pop" role="listbox" aria-label="Prompts" data-test="prompt-menu">
        <div class="cc-pop-title">Prompts</div>
        <button
          v-for="(p, i) in promptMatches" :key="p.label" type="button" role="option" class="cc-pop-item"
          :class="{ 'is-active': i === promptIndex }" :aria-selected="i === promptIndex" data-test="prompt-option" @mousedown.prevent="usePrompt(p)"
        >
          <span class="cc-pop-name">{{ p.label }}</span><span class="cc-pop-hint">{{ p.text }}</span>
        </button>
        <p v-if="!promptMatches.length" class="cc-pop-empty">No matching prompt.</p>
      </div>
    </div>

    <p class="cc-hints">
      <span><kbd>Shift</kbd> + <kbd>Enter</kbd> for new line</span>
      <span class="cc-dot">•</span>
      <span><kbd>/</kbd> to select prompts</span>
      <span class="cc-dot">•</span>
      <span><kbd>@</kbd> to cite a source</span>
    </p>
  </div>
</template>

<script setup>
import { computed, nextTick, ref } from 'vue'
import Icon from '@/components/Icon.vue'
import { useDismiss } from '@/composables/useDismiss'
import { ANSWER_STYLES } from '@/features/chat/answerStyles'
import { useChatStore } from '@/stores/chat'
import { useChatSessionStore } from '@/stores/chatSession'

// The composer: question box, tools, and Send (which becomes Stop while an answer is
// being produced). The run state lives in the session store.
const query = defineModel({ type: String, default: '' })
const props = defineProps({
  documents: { type: Array, default: () => [] },
})
const emit = defineEmits(['submit', 'stop'])

const store = useChatStore()
const chatSession = useChatSessionStore()
const loading = computed(() => chatSession.liveRun.loading)
const activeStream = computed(() => chatSession.liveRun.stream)
const canSubmit = computed(() => query.value.trim().length > 0 && Boolean(store.selectedCollectionId) && !loading.value)
const scopedDoc = computed(() => props.documents.find((d) => d.id === store.selectedDocumentId) || null)

const root = ref(null)
const inputRef = ref(null)
const focused = ref(false)
const pop = ref('') // '' | 'source' | 'length' | 'prompts'
useDismiss(root, computed(() => Boolean(pop.value)), () => { pop.value = '' })

function toggle(which) {
  pop.value = pop.value === which ? '' : which
}

// ── Prompts: typing "/" at the start of the box offers ready-made questions ──
const PROMPTS = [
  { label: 'Summarize the key points', text: 'Summarize the key points of the selected sources.' },
  { label: 'Compare two documents', text: 'Compare the documents in this collection: what do they agree and disagree on?' },
  { label: 'List dates and deadlines', text: 'List every date and deadline mentioned, with what each refers to.' },
  { label: 'Extract the figures', text: 'Extract the key figures and numbers, as a table.' },
  { label: 'Explain simply', text: 'Explain the main idea in plain language for someone new to the topic.' },
]
const promptIndex = ref(0)
const promptFilter = computed(() => (query.value.startsWith('/') ? query.value.slice(1).trim().toLowerCase() : ''))
const promptMatches = computed(() => PROMPTS.filter((p) => !promptFilter.value || p.label.toLowerCase().includes(promptFilter.value)))

function onInput(e) {
  const el = e.target
  el.style.height = 'auto'
  el.style.height = Math.min(el.scrollHeight, 180) + 'px'
  if (query.value.startsWith('/') && !query.value.includes('\n')) {
    pop.value = 'prompts'
    promptIndex.value = 0
  } else if (pop.value === 'prompts') {
    pop.value = ''
  }
  // "@" typed last opens the source list, and is removed once a source is chosen.
  if (query.value.endsWith('@') && props.documents.length) pop.value = 'source'
}

function onKeydown(e) {
  if (pop.value === 'prompts' && promptMatches.value.length) {
    if (e.key === 'ArrowDown') { e.preventDefault(); promptIndex.value = (promptIndex.value + 1) % promptMatches.value.length; return }
    if (e.key === 'ArrowUp') { e.preventDefault(); promptIndex.value = (promptIndex.value - 1 + promptMatches.value.length) % promptMatches.value.length; return }
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); usePrompt(promptMatches.value[promptIndex.value]); return }
  }
  if (e.key === 'Escape' && pop.value) { pop.value = ''; return }
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault()
    emit('submit')
  }
}

function usePrompt(p) {
  query.value = p.text
  pop.value = ''
  nextTick(() => { inputRef.value?.focus(); resize() })
}

function pickSource(id) {
  store.selectedDocumentId = id
  if (query.value.endsWith('@')) query.value = query.value.slice(0, -1)
  pop.value = ''
  nextTick(() => inputRef.value?.focus())
}

function sendAs(style) {
  pop.value = ''
  emit('submit', style)
}

function insertCode() {
  const el = inputRef.value
  const start = el ? el.selectionStart : query.value.length
  const end = el ? el.selectionEnd : query.value.length
  const block = '```\n\n```'
  query.value = query.value.slice(0, start) + block + query.value.slice(end)
  nextTick(() => {
    if (!el) return
    el.focus()
    const caret = start + 4
    el.setSelectionRange(caret, caret)
    resize()
  })
}

function resize() {
  const el = inputRef.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = Math.min(el.scrollHeight, 180) + 'px'
}

function resetHeight() {
  if (inputRef.value) inputRef.value.style.height = 'auto'
}

defineExpose({ resetHeight })
</script>

<style scoped>
.cc { flex-shrink: 0; margin-bottom: var(--space-4); }
.cc-box {
  position: relative; padding: 14px 16px 12px; background: var(--color-surface); border: 1px solid var(--color-border);
  border-radius: var(--radius-lg); box-shadow: var(--shadow-sm); transition: border-color var(--transition-base), box-shadow var(--transition-base);
}
.cc-box.is-focus { border-color: var(--color-accent-border); box-shadow: 0 0 0 4px var(--color-accent-weak), var(--shadow-sm); }

.cc-scope {
  display: inline-flex; align-items: center; gap: 7px; margin-bottom: 8px; padding: 4px 6px 4px 10px; font-size: 12.5px;
  border-radius: var(--radius-full); background: var(--color-accent-weak); border: 1px solid var(--color-accent-border); color: var(--color-accent);
}
.cc-scope strong { font-weight: 600; max-width: 280px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.cc-scope-x { display: grid; place-items: center; width: 18px; height: 18px; border: 0; border-radius: 50%; background: var(--color-accent-soft); color: var(--color-accent); cursor: pointer; }

.cc-input {
  display: block; width: 100%; min-height: 50px; max-height: 180px; resize: none; border: 0; outline: none; background: transparent;
  color: var(--color-text); font-family: var(--font-body); font-size: 15px; line-height: 1.55; padding: 2px 0;
}
.cc-input::placeholder { color: var(--color-text-faint); }
.cc-input:disabled { opacity: 0.55; }

.cc-row { display: flex; align-items: center; justify-content: space-between; margin-top: 10px; }
.cc-tools { display: flex; align-items: center; gap: 6px; }
.cc-tool {
  display: grid; place-items: center; width: 36px; height: 36px; border: 0; border-radius: var(--radius-sm); background: none;
  color: var(--color-text-muted); cursor: pointer; text-decoration: none;
}
.cc-tool:hover:not(:disabled), .cc-tool.is-on { background: var(--color-surface-sunken); color: var(--color-accent); }
.cc-tool:disabled { opacity: 0.4; cursor: default; }

.cc-split { display: flex; align-items: stretch; }
.cc-go {
  display: grid; place-items: center; width: 46px; height: 44px; border: 0; cursor: pointer; color: var(--color-accent-contrast);
  background: var(--color-accent); border-radius: var(--radius-md) 0 0 var(--radius-md); box-shadow: var(--shadow-accent);
}
.cc-go-more {
  display: grid; place-items: center; width: 34px; height: 44px; border: 0; border-left: 1px solid rgba(255, 255, 255, 0.28); cursor: pointer;
  color: var(--color-accent-contrast); background: var(--color-accent); border-radius: 0 var(--radius-md) var(--radius-md) 0; box-shadow: var(--shadow-accent);
}
.cc-go:hover:not(:disabled), .cc-go-more:hover:not(:disabled) { filter: brightness(1.08); }
.cc-go:disabled, .cc-go-more:disabled { opacity: 0.38; cursor: not-allowed; box-shadow: none; }

.cc-stop {
  display: inline-flex; align-items: center; gap: 8px; height: 44px; padding: 0 18px; border-radius: var(--radius-md);
  border: 1px solid var(--color-block-line); background: var(--color-block-dim); color: var(--color-block); font: inherit; font-size: 13.5px; font-weight: 600; cursor: pointer;
}
.cc-stop:hover:not(:disabled) { background: var(--color-block); color: #fff; }
.cc-stop:disabled { opacity: 0.6; cursor: wait; }
.cc-stop-square { width: 10px; height: 10px; border-radius: 2px; background: currentColor; animation: cc-pulse 1.6s ease-in-out infinite; }
@keyframes cc-pulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.45; } }

.cc-pop {
  position: absolute; z-index: 30; left: 12px; bottom: calc(100% + 8px); width: min(360px, calc(100% - 24px)); max-height: 280px; overflow-y: auto;
  padding: 6px; background: var(--color-surface); border: 1px solid var(--color-border); border-radius: var(--radius-md); box-shadow: var(--shadow-lg);
}
.cc-pop-right { left: auto; right: 12px; width: 280px; }
.cc-pop-title { padding: 6px 10px 4px; font-size: 11px; font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase; color: var(--color-text-faint); }
.cc-pop-item { display: flex; flex-direction: column; gap: 1px; width: 100%; padding: 8px 10px; border: 0; background: none; border-radius: var(--radius-sm); cursor: pointer; text-align: left; font: inherit; color: var(--color-text); }
.cc-pop-item:hover, .cc-pop-item.is-active { background: var(--color-accent-weak); }
.cc-pop-name { font-size: 13.5px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.cc-pop-hint { font-size: 12px; color: var(--color-text-faint); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.cc-pop-empty { margin: 0; padding: 8px 10px; font-size: 13px; color: var(--color-text-faint); }

.cc-hints { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 10px; margin: 10px 4px 0; font-size: 12.5px; color: var(--color-text-faint); }
.cc-hints kbd { font-family: var(--font-body); font-size: 12px; font-weight: 600; color: var(--color-text-muted); }
.cc-dot { color: var(--color-border-strong); }
@media (max-height: 840px) {
  .cc { margin-bottom: var(--space-3); }
  .cc-box { padding: 10px 14px 8px; }
  .cc-input { min-height: 30px; font-size: 14.5px; }
  .cc-row { margin-top: 6px; }
  .cc-tool { width: 32px; height: 32px; }
  .cc-go, .cc-go-more, .cc-stop { height: 38px; }
  .cc-hints { display: none; }
}
</style>
