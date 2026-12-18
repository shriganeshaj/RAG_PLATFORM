<template>
  <section class="tb" :class="{ 'is-slim': !traceOpen }" aria-label="Latest trace" data-test="trace-bar">
    <div class="tb-main">
      <header class="tb-head">
        <h2 class="tb-title">Latest trace</h2>
        <template v-if="message">
          <span class="tb-id mono" data-test="trace-id">{{ traceLabel || '…' }}</span>
          <span class="tb-status" :class="`is-${status.tone}`" data-test="trace-status">
            <Icon v-if="status.tone === 'allow'" name="checkCircle" :size="14" :stroke-width="2" />
            <Icon v-else-if="status.tone === 'block'" name="ban" :size="14" :stroke-width="2" />
            <span v-else-if="status.tone === 'info'" class="tb-spin" aria-hidden="true"></span>
            {{ status.label }}
          </span>
          <span v-if="when" class="tb-when">{{ when }}</span>
          <span v-if="total > 0" class="tb-total mono" data-test="trace-total"><Icon name="clock" :size="14" /> {{ formatDuration(total) }}</span>
        </template>
        <RouterLink v-if="message && message.traceId" :to="`/traces/${message.traceId}`" class="tb-link" data-test="trace-link">
          View trace <Icon name="arrowRight" :size="14" />
        </RouterLink>
        <button
          type="button" class="tb-toggle" :class="{ 'no-link': !(message && message.traceId) }" :aria-expanded="traceOpen"
          :aria-label="traceOpen ? 'Show a slimmer trace bar' : 'Show the full trace bar'" :title="traceOpen ? 'Slim down' : 'Show the pipeline stages'"
          data-test="trace-toggle" @click="toggleTrace"
        ><Icon :name="traceOpen ? 'chevronDown' : 'chevronUp'" :size="16" /></button>
      </header>

      <p v-if="backgroundNote" class="tb-note" data-test="background-note">{{ backgroundNote }}</p>

      <ol v-if="traceOpen" class="tb-steps" :class="{ 'is-idle': !message }">
        <template v-for="(st, i) in display" :key="st.key">
          <li v-if="i > 0" class="tb-arrow" aria-hidden="true"><Icon name="arrowRight" :size="16" /></li>
          <li class="tb-step" :class="`is-${st.state}`" :data-test="`step-${st.key}`">
            <span class="tb-step-name">{{ st.label }}</span>
            <span class="tb-step-detail">{{ st.detail }}</span>
            <span class="tb-step-state">
              <Icon v-if="st.state === 'done'" name="checkCircle" :size="15" :stroke-width="2" />
              <Icon v-else-if="st.state === 'error'" name="ban" :size="15" :stroke-width="2" />
              <span v-else-if="st.state === 'running'" class="tb-spin" aria-hidden="true"></span>
              <span v-else class="tb-pending" aria-hidden="true"></span>
              <span v-if="st.ms != null" class="mono">{{ formatDuration(st.ms) }}</span>
            </span>
          </li>
        </template>
      </ol>
    </div>

    <dl class="tb-metrics" aria-label="Evaluation scores">
      <div v-for="m in metrics" :key="m.key" class="tb-metric" :data-test="`metric-${m.key}`">
        <dt>{{ m.label }}</dt>
        <dd class="mono" :class="`is-${scoreTone(m.value)}`">{{ scoreLabel(m.value) }}</dd>
      </div>
    </dl>
  </section>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import Icon from '@/components/Icon.vue'
import { formatDuration, scoreLabel, scoreTone } from '@/features/chat/metrics'
import { formatWhen } from '@/features/chat/traceView'
import { useWorkspacePanels } from '@/features/chat/composables/useWorkspacePanels'
import { usePipelineStore } from '@/stores/pipeline'

// The strip under the workspace: how the newest answer was produced (live while it runs,
// with real timings once its trace is saved) and how it scored.
const props = defineProps({
  message: { type: Object, default: null },
  trace: { type: Object, default: null },
  stages: { type: Array, default: () => [] },   // finished stages with timings (buildStages)
  total: { type: Number, default: 0 },
  status: { type: Object, default: () => ({ label: '', tone: 'none' }) },
  traceLabel: { type: String, default: '' },
  metrics: { type: Array, default: () => [] },
})

const pipeline = usePipelineStore()
const { traceOpen, toggleTrace } = useWorkspacePanels()

// The five stages the bar always shows, and which live pipeline events feed each.
const LAYOUT = [
  { key: 'query', label: 'Query', idle: 'Understand', live: ['spellcheck', 'rewrite'] },
  { key: 'retrieval', label: 'Retrieval', idle: 'Hybrid retrieval', live: ['retrieval'] },
  { key: 'rerank', label: 'Rerank', idle: 'Rerank', live: ['rerank'] },
  { key: 'generation', label: 'Generation', idle: 'Answer', live: ['generation'] },
  { key: 'evaluation', label: 'Evaluation', idle: 'Judge + gate', live: ['evaluation', 'mcp_gate'] },
]

function liveState(def) {
  const mine = pipeline.stages.filter((s) => def.live.includes(s.key))
  if (!mine.length) return null
  if (mine.some((s) => s.status === 'error')) return 'error'
  if (mine.some((s) => s.status === 'running')) return 'running'
  if (mine.every((s) => s.status === 'done')) return 'done'
  return 'pending'
}

const display = computed(() => LAYOUT.map((def) => {
  const finished = props.stages.find((s) => s.key === def.key)
  // The saved trace is authoritative; before it exists the live pipeline shows progress.
  if (finished) return { key: def.key, label: def.label, detail: finished.detail, ms: finished.ms, state: 'done' }
  const live = props.message && pipeline.active ? liveState(def) : null
  if (live) return { key: def.key, label: def.label, detail: def.idle, ms: null, state: live }
  // A message with no spans for this stage (a stored summary never retrieves) is simply skipped.
  return { key: def.key, label: def.label, detail: def.idle, ms: null, state: props.message && props.stages.length ? 'skipped' : 'pending' }
}))

const when = computed(() => formatWhen(props.trace?.created_at))

// Evaluation and the gate finish in the background after the answer has streamed; say so,
// with a clock, so waiting for them does not look like the chat being stuck.
const BACKGROUND = ['evaluation', 'mcp_gate']
const now = ref(Date.now())
let timer = null
const waiting = computed(() => pipeline.stages.some(
  (s) => BACKGROUND.includes(s.key) && !['done', 'error', 'stopped'].includes(s.status)))
const answerReady = computed(() => pipeline.stages.some((s) => s.key === 'generation' && s.status === 'done'))
const backgroundNote = computed(() => {
  if (!pipeline.active || !waiting.value || !answerReady.value) return ''
  const secs = pipeline.answerReadyAt ? Math.max(0, Math.round((now.value - pipeline.answerReadyAt) / 1000)) : 0
  return `Answer is ready. Quality check and gate finish in the background (${secs}s) — you can keep chatting.`
})
watch(backgroundNote, (text) => {
  clearInterval(timer)
  timer = text ? setInterval(() => { now.value = Date.now() }, 1000) : null
}, { immediate: true })
onBeforeUnmount(() => clearInterval(timer))
</script>

<style scoped>
.tb { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: var(--space-4); padding: var(--space-3) var(--space-4); border-top: 1px solid var(--color-border); background: var(--color-bg); }
.tb-main, .tb-metrics { background: var(--color-surface); border: 1px solid var(--color-border); border-radius: var(--radius-lg); }
.tb-main { min-width: 0; padding: 12px 16px 14px; }

.tb-head { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 12px; margin-bottom: 10px; }
.tb-title { margin: 0; font-size: 14.5px; font-weight: 700; }
.tb-id { font-size: 13px; color: var(--color-text-muted); }
.tb-status { display: inline-flex; align-items: center; gap: 6px; padding: 3px 10px; border-radius: var(--radius-full); font-size: 12.5px; font-weight: 600; background: var(--color-surface-sunken); color: var(--color-text-muted); }
.tb-status.is-allow { background: var(--color-allow-dim); color: var(--color-allow); }
.tb-status.is-block { background: var(--color-block-dim); color: var(--color-block); }
.tb-status.is-warn { background: var(--color-warn-dim); color: var(--color-warn); }
.tb-status.is-info { background: var(--color-accent-weak); color: var(--color-accent); }
.tb-when { font-size: 13px; color: var(--color-text-muted); }
.tb-total { display: inline-flex; align-items: center; gap: 5px; font-size: 13px; color: var(--color-text-muted); }
.tb-toggle {
  display: grid; place-items: center; width: 28px; height: 28px; border: 1px solid var(--color-border); border-radius: var(--radius-sm);
  background: var(--color-surface); color: var(--color-text-muted); cursor: pointer;
}
.tb-toggle:hover { color: var(--color-text); border-color: var(--color-border-strong); }
.tb-toggle.no-link { margin-left: auto; }
.tb-link { margin-left: auto; display: inline-flex; align-items: center; gap: 6px; font-size: 13.5px; font-weight: 600; color: var(--color-accent); text-decoration: none; }
.tb-link:hover { text-decoration: underline; }
.tb-note { margin: -4px 0 12px; font-size: 12.5px; color: var(--color-text-muted); }

.tb-steps { list-style: none; margin: 0; padding: 0; display: flex; align-items: flex-start; gap: 4px; overflow-x: auto; }
.tb-step { display: flex; flex-direction: column; gap: 2px; min-width: 84px; flex: 1; }
.tb-arrow { display: grid; place-items: center; height: 36px; color: var(--color-text-faint); flex-shrink: 0; }
.tb-step-name { font-size: 13.5px; font-weight: 700; }
.tb-step-detail { font-size: 12.5px; color: var(--color-text-muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tb-step-state { display: inline-flex; align-items: center; gap: 6px; margin-top: 4px; font-size: 13px; font-weight: 600; color: var(--color-text-faint); min-height: 18px; }
.tb-step.is-done .tb-step-state { color: var(--color-allow); }
.tb-step.is-error .tb-step-state { color: var(--color-block); }
.tb-step.is-running .tb-step-state { color: var(--color-accent); }
.tb-step.is-skipped { opacity: 0.45; }
.tb-steps.is-idle .tb-step-name, .tb-steps.is-idle .tb-step-detail { color: var(--color-text-faint); }
.tb-pending { width: 12px; height: 12px; border-radius: 50%; border: 2px solid var(--color-border-strong); }
.tb-spin { width: 13px; height: 13px; border-radius: 50%; border: 2px solid var(--color-accent-soft); border-top-color: var(--color-accent); animation: tb-spin 0.7s linear infinite; }
@keyframes tb-spin { to { transform: rotate(360deg); } }

.tb-metrics { margin: 0; display: grid; grid-template-columns: repeat(5, auto); align-items: center; gap: 0; padding: 12px 4px; }
.tb-metric { padding: 0 14px; border-left: 1px solid var(--color-border-subtle); }
.tb-metric:first-child { border-left: 0; }
.tb-metric dt { font-size: 12px; color: var(--color-text-muted); white-space: nowrap; }
.tb-metric dd { margin: 4px 0 0; font-size: 22px; font-weight: 700; letter-spacing: -0.02em; color: var(--color-text); }
.tb-metric dd.is-none { color: var(--color-text-faint); }

/* ── Slim: one row, no stage detail. The reader chose it, or the window is short. ───────────────── */
.tb.is-slim .tb-main { padding: 8px 14px; }
.tb.is-slim .tb-head { margin-bottom: 0; }
.tb.is-slim .tb-note { margin: 6px 0 0; }
.tb.is-slim .tb-metrics { padding: 8px 2px; }
.tb.is-slim .tb-metric { padding: 0 12px; }
.tb.is-slim .tb-metric dt { font-size: 11.5px; }
.tb.is-slim .tb-metric dd { margin-top: 1px; font-size: 16px; }

/* A short window: keep every stage visible but trim the detail line and the padding. */
@media (max-height: 840px) {
  .tb { padding-top: var(--space-2); padding-bottom: var(--space-2); }
  .tb:not(.is-slim) .tb-main { padding: 10px 14px 10px; }
  .tb:not(.is-slim) .tb-head { margin-bottom: 6px; }
  .tb-step-detail { display: none; }
  .tb-arrow { height: 22px; }
  .tb-step-state { margin-top: 2px; }
  .tb:not(.is-slim) .tb-metrics { padding: 8px 2px; }
  .tb:not(.is-slim) .tb-metric dd { font-size: 19px; margin-top: 2px; }
}

@media (max-width: 1280px) { .tb { grid-template-columns: 1fr; } .tb-metrics { grid-template-columns: repeat(5, minmax(0, 1fr)); } .tb-metric { padding: 0 12px; } }
@media (prefers-reduced-motion: reduce) { .tb-spin { animation-duration: 2s; } }
</style>
