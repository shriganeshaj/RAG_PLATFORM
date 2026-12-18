<template>
  <header class="ch">
    <div class="ch-bar">
      <nav class="ch-crumbs" aria-label="Breadcrumb">
        <Icon name="user" :size="15" class="ch-crumb-icon" />
        <span class="ch-crumb" :title="collectionName">{{ collectionName || 'Workspace' }}</span>
        <Icon name="chevronRight" :size="14" class="ch-crumb-sep" />
        <span class="ch-crumb ch-crumb-current" aria-current="page">Query</span>
      </nav>

      <div ref="menuRoot" class="ch-actions">
        <button
          type="button" class="ch-evidence" :class="{ 'is-on': evidenceOpen }" :aria-pressed="evidenceOpen" data-test="evidence-toggle"
          :title="evidenceOpen ? 'Hide the evidence panel' : 'Show the evidence panel'" @click="toggleEvidence"
        >
          <Icon name="panelRight" :size="16" /> Evidence
          <span v-if="evidenceCount" class="ch-evidence-count" data-test="evidence-toggle-count">{{ evidenceCount }}</span>
        </button>

        <button
          type="button" class="ch-summarize" :disabled="!store.selectedDocumentId || loading" id="summarize-btn" data-test="summarize"
          :title="store.selectedDocumentId ? 'Summarize the selected document' : 'Select a document to summarize it'"
          @click="emit('summarize')"
        ><Icon name="file" :size="15" /> Summarize</button>

        <button
          type="button" class="ch-more" aria-haspopup="true" :aria-expanded="menuOpen" aria-label="More actions" data-test="header-more"
          @click="menuOpen = !menuOpen"
        ><Icon name="more" :size="18" /></button>
        <div v-if="menuOpen" class="ch-menu" role="menu" data-test="header-menu">
          <button type="button" role="menuitem" class="ch-menu-item" :disabled="!store.messages.length" id="clear-chat-btn" data-test="new-chat-menu" @click="run('clear')">
            <Icon name="plus" :size="15" /> New chat
          </button>
          <RouterLink to="/traces" role="menuitem" class="ch-menu-item" @click="menuOpen = false"><Icon name="activity" :size="15" /> Open traces</RouterLink>
        </div>
      </div>
    </div>

  </header>
</template>

<script setup>
import { computed, ref } from 'vue'
import Icon from '@/components/Icon.vue'
import { useDismiss } from '@/composables/useDismiss'
import { useWorkspacePanels } from '@/features/chat/composables/useWorkspacePanels'
import { useChatStore } from '@/stores/chat'
import { useChatSessionStore } from '@/stores/chatSession'

defineProps({
  collectionName: { type: String, default: '' },
  evidenceCount: { type: Number, default: 0 },
})
const emit = defineEmits(['summarize', 'clear'])

const store = useChatStore()
const chatSession = useChatSessionStore()
const loading = computed(() => chatSession.liveRun.loading)
const { evidenceOpen, toggleEvidence } = useWorkspacePanels()

const menuOpen = ref(false)
const menuRoot = ref(null)
useDismiss(menuRoot, menuOpen, () => { menuOpen.value = false })

function run(event) {
  menuOpen.value = false
  emit(event)
}
</script>

<style scoped>
.ch { flex-shrink: 0; padding: var(--space-4) 0 var(--space-3); }
.ch-bar { display: flex; align-items: center; justify-content: space-between; gap: var(--space-3); }
.ch-crumbs { display: flex; align-items: center; gap: 8px; min-width: 0; font-size: 13.5px; color: var(--color-text-muted); }
.ch-crumb-icon { color: var(--color-text-faint); flex-shrink: 0; }
.ch-crumb { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 260px; }
.ch-crumb-sep { color: var(--color-text-faint); flex-shrink: 0; }
.ch-crumb-current { color: var(--color-text); font-weight: 600; }

.ch-actions { position: relative; display: flex; align-items: center; gap: var(--space-2); }
.ch-evidence {
  display: inline-flex; align-items: center; gap: 8px; height: 40px; padding: 0 14px; border-radius: var(--radius-md); cursor: pointer;
  border: 1px solid var(--color-border); background: var(--color-surface); color: var(--color-text-muted); font: inherit; font-size: 13.5px; font-weight: 600;
}
.ch-evidence:hover { color: var(--color-text); border-color: var(--color-border-strong); }
.ch-evidence.is-on { color: var(--color-accent); border-color: var(--color-accent-border); background: var(--color-accent-weak); }
.ch-evidence-count {
  display: inline-grid; place-items: center; min-width: 20px; height: 20px; padding: 0 6px; border-radius: var(--radius-full);
  background: var(--color-accent); color: var(--color-accent-contrast); font-size: 11.5px; font-weight: 700;
}
.ch-summarize {
  display: inline-flex; align-items: center; gap: 8px; height: 40px; padding: 0 16px; border-radius: var(--radius-md);
  border: 1px solid var(--color-accent-border); background: var(--color-surface); color: var(--color-accent);
  font-size: 13.5px; font-weight: 600; cursor: pointer;
}
.ch-summarize:hover:not(:disabled) { background: var(--color-accent-weak); }
.ch-summarize:disabled { opacity: 0.5; cursor: not-allowed; }
.ch-more {
  display: grid; place-items: center; width: 40px; height: 40px; border-radius: var(--radius-md); cursor: pointer;
  border: 1px solid var(--color-border); background: var(--color-surface); color: var(--color-text-muted);
}
.ch-more:hover { color: var(--color-text); border-color: var(--color-border-strong); }
.ch-menu {
  position: absolute; z-index: 30; right: 0; top: calc(100% + 6px); min-width: 210px; padding: 5px;
  background: var(--color-surface); border: 1px solid var(--color-border); border-radius: var(--radius-md); box-shadow: var(--shadow-lg);
}
.ch-menu-item {
  display: flex; align-items: center; gap: 10px; width: 100%; padding: 9px 10px; border: 0; background: none; border-radius: var(--radius-sm);
  cursor: pointer; font: inherit; font-size: 13.5px; color: var(--color-text); text-decoration: none; text-align: left;
}
.ch-menu-item:hover:not(:disabled) { background: var(--color-surface-sunken); }
.ch-menu-item:disabled { opacity: 0.45; cursor: default; }

</style>
