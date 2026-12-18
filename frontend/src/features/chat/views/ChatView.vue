<template>
  <div class="chat-page" :class="{ 'no-evidence': !evidenceOpen }">
    <!-- ── Chats, collection and documents (left) ─────────────────────────── -->
    <ChatSidebar :collections="collections" :documents="documents" @switched="onChatSwitched" />

    <!-- ── Conversation (centre) ─────────────────────────────────────────── -->
    <section class="chat-main">
      <ChatHeader :collection-name="activeCollectionName" :evidence-count="run.sources.value.length" @summarize="summarizeDocument" @clear="clearChat" />

      <!-- ── Empty / no collection ──────────────────────────────────────────── -->
      <div v-if="!store.selectedCollectionId" class="empty-state">
        <div class="empty-icon"><Icon name="inbox" :size="30" :stroke-width="1.5" /></div>
        <p class="empty-title">No collection selected</p>
        <p class="empty-sub">Pick a collection on the left, or <RouterLink to="/collections">upload documents</RouterLink> first.</p>
      </div>

      <template v-else>
        <ChatThread
          ref="threadRef"
          v-model:remember-style="rememberStyle"
          :active-evidence="activeEvidence"
          :last-used-style="lastUsedStyle"
          :collection-name="activeCollectionName"
          :stop-notice="stopNotice"
          :error="error"
          @choose-style="answerWithStyle"
          @citation-click="onCitationClick"
          @close-evidence="closeEvidencePanel"
          @open-source="activeSource = $event"
          @pick-followup="askFollowup"
        >
          <template #intro>
            <ChatIntro :title="scopeTitle" :subtitle="scopeSubtitle" :metrics-summary="metricsSummary" />
          </template>
        </ChatThread>
        <AnswerLengthBar />
        <ChatComposer ref="composerRef" v-model="query" :documents="documents" @submit="submitQuery" @stop="stopGeneration" />
      </template>
    </section>

    <!-- ── Evidence (right) ───────────────────────────────────────────────── -->
    <EvidenceSidebar
      v-if="evidenceOpen"
      :sources="run.sources.value"
      :message="run.message.value"
      :trace="run.trace.value"
      :stages="run.stages.value"
      :metrics="run.metrics.value"
      :documents="documents"
      :loading="Boolean(run.message.value?.loading || run.message.value?.streaming)"
      @open-source="activeSource = $event"
      @close="setEvidenceOpen(false)"
    />

    <!-- ── Latest trace (bottom, across all three) ────────────────────────── -->
    <TraceBar
      class="chat-trace"
      :message="run.message.value"
      :trace="run.trace.value"
      :stages="run.stages.value"
      :total="run.total.value"
      :status="run.status.value"
      :trace-label="run.traceLabel.value"
      :metrics="run.metrics.value"
    />

    <SourceDrawer :source="activeSource" :documents="documents" @close="activeSource = null" />
  </div>
</template>

<script setup>
import { nextTick, onMounted, ref } from 'vue'
import Icon from '@/components/Icon.vue'
import AnswerLengthBar from '@/features/chat/components/AnswerLengthBar.vue'
import ChatComposer from '@/features/chat/components/ChatComposer.vue'
import ChatHeader from '@/features/chat/components/ChatHeader.vue'
import ChatIntro from '@/features/chat/components/ChatIntro.vue'
import ChatSidebar from '@/features/chat/components/ChatSidebar.vue'
import ChatThread from '@/features/chat/components/ChatThread.vue'
import EvidenceSidebar from '@/features/chat/components/EvidenceSidebar.vue'
import SourceDrawer from '@/features/chat/components/SourceDrawer.vue'
import TraceBar from '@/features/chat/components/TraceBar.vue'
import { useAnswerStyle } from '@/features/chat/composables/useAnswerStyle'
import { useChatSend } from '@/features/chat/composables/useChatSend'
import { useChatStream } from '@/features/chat/composables/useChatStream'
import { useCollectionSources } from '@/features/chat/composables/useCollectionSources'
import { useEvidencePanel } from '@/features/chat/composables/useEvidencePanel'
import { useLatestRun } from '@/features/chat/composables/useLatestRun'
import { useMetricsSummary } from '@/features/chat/composables/useMetricsSummary'
import { useThreadScroll } from '@/features/chat/composables/useThreadScroll'
import { useWorkspacePanels } from '@/features/chat/composables/useWorkspacePanels'
import { useChatStore } from '@/stores/chat'
import { useChatSessionStore } from '@/stores/chatSession'

const store = useChatStore()
const chatSession = useChatSessionStore()

const { collections, documents, scopeTitle, scopeSubtitle, activeCollectionName, loadCollections, loadDocuments } =
  useCollectionSources()
const { metricsSummary, loadMetricsSummary } = useMetricsSummary()
const { threadRef, scrollBottom } = useThreadScroll()
const { activeEvidence, onCitationClick, closeEvidencePanel } = useEvidencePanel()
const { lastUsedStyle, rememberStyle, rememberChoice } = useAnswerStyle()
const { evidenceOpen, setEvidenceOpen } = useWorkspacePanels()
const run = useLatestRun()

const stream = useChatStream({ scrollBottom })
const { stopNotice, error, stopGeneration } = stream

const composerRef = ref(null)
const { query, submitQuery, askFollowup, answerWithStyle, summarizeDocument } = useChatSend({
  stream, scrollBottom, documents, activeEvidence, rememberChoice,
  resetInput: () => composerRef.value?.resetHeight(),
})

// Source viewer drawer: full snippet + provenance for one source card.
const activeSource = ref(null)

function onChatSwitched() {
  nextTick(() => { scrollBottom(); loadDocuments() })
}

function clearChat() {
  chatSession.startNewChat()
  error.value = ''
  closeEvidencePanel()
}

onMounted(() => {
  loadCollections()
  loadDocuments()
  loadMetricsSummary()
  chatSession.loadConversations()
  chatSession.ensureMetricsPoller() // one shared poller for every answer's evaluation + gate verdict
  scrollBottom() // coming back mid-answer: show where it has got to
})
</script>

<style scoped>
/* ── Workspace layout ────────────────────────────────────────────────────────
   Chats and sources on the left, the conversation in the middle, evidence on the
   right, and the latest trace across the bottom of all three. Each pane scrolls on
   its own; the page itself never scrolls. */
.chat-page {
  display: grid;
  grid-template-columns: clamp(276px, 20vw, 328px) minmax(0, 1fr) clamp(288px, 22vw, 360px);
  grid-template-rows: minmax(0, 1fr) auto;
  height: 100vh;
  overflow: hidden;
}
.chat-page.no-evidence { grid-template-columns: clamp(276px, 20vw, 328px) minmax(0, 1fr); }
.chat-trace { grid-column: 1 / -1; }

/* ── Conversation column ──────────────────────────────────────────────────── */
.chat-main {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  padding: 0 clamp(16px, 2vw, 28px);
  background: var(--color-bg);
}

/* ── Empty state ──────────────────────────────────────────────────────────── */
.empty-state { flex: 1; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: var(--space-2); color: var(--color-text-muted); }
.empty-icon  { display: grid; place-items: center; width: 56px; height: 56px; border-radius: var(--radius-md); border: 1px solid var(--color-border); background: var(--color-surface); color: var(--color-text-faint); margin-bottom: var(--space-2); }
.empty-title { font-size: 15px; font-weight: 600; margin: 0; color: var(--color-text); }
.empty-sub   { font-size: 13px; margin: 0; }
.empty-sub a { color: var(--color-accent); font-weight: 500; text-decoration: none; }

/* ── Narrower screens ─────────────────────────────────────────────────────── */
@media (max-width: 1280px) {
  .chat-page, .chat-page.no-evidence { grid-template-columns: clamp(260px, 26vw, 300px) minmax(0, 1fr); }
  /* Not a column any more: a drawer over the page, opened and closed with the header button. */
  .chat-page :deep(.ev) {
    position: fixed; top: 0; right: 0; bottom: 0; z-index: 60; width: min(380px, 92vw);
    box-shadow: var(--shadow-lg); animation: ev-in 0.18s var(--ease-out, ease-out) both;
  }
}
@keyframes ev-in { from { transform: translateX(24px); opacity: 0; } to { transform: none; opacity: 1; } }
@media (prefers-reduced-motion: reduce) { .chat-page :deep(.ev) { animation: none; } }
@media (max-width: 900px) {
  .chat-page { grid-template-columns: 1fr; grid-template-rows: auto auto auto; height: auto; min-height: 100vh; overflow: visible; }
  .chat-main { padding: 0 var(--space-4); height: calc(100vh - 120px); min-height: 480px; }
}
</style>
