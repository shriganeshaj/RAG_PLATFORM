<template>
  <aside class="ev" aria-label="Evidence" data-test="evidence-panel">
    <header class="ev-head">
      <h2 class="ev-title">Evidence <span class="ev-count" data-test="evidence-count">{{ sources.length }}</span></h2>
      <div class="ev-head-actions">
        <button type="button" class="ev-icon" aria-label="Close evidence panel" title="Close" data-test="ev-close" @click="emit('close')">
          <Icon name="close" :size="17" />
        </button>
      </div>
    </header>

      <div class="ev-tabs" role="tablist" aria-label="Evidence views">
        <button
          v-for="t in TABS" :key="t.key" type="button" role="tab" class="ev-tab" :class="{ 'is-active': tab === t.key }"
          :aria-selected="tab === t.key" :data-test="`ev-tab-${t.key}`" @click="tab = t.key"
        >{{ t.label }}</button>
      </div>

      <div class="ev-body">
        <!-- Answer: the latest answer, how well it is grounded, and what it covers. -->
        <section v-if="tab === 'answer'" role="tabpanel">
          <AnswerPanel :message="message" :metrics="metrics" />
        </section>

        <!-- Citations: the passages the latest answer was built from, best first. -->
        <section v-else-if="tab === 'citations'" role="tabpanel">
          <h3 class="ev-sub">Top relevant sources
            <span class="ev-info" tabindex="0" role="img" aria-label="Relevance is the reranker's 0 to 1 score for each passage; it is shown only when the reranker ran.">
              <Icon name="info" :size="14" />
            </span>
          </h3>

          <p v-if="!sources.length" class="ev-empty" data-test="ev-empty">
            {{ loading ? 'Finding sources…' : 'Ask a question and the passages its answer is built from appear here.' }}
          </p>

          <ol v-else class="ev-list">
            <li v-for="(s, i) in visibleSources" :key="s.chunk_id">
              <button type="button" class="ev-card" :data-test="`ev-source-${i + 1}`" @click="emit('open-source', s)">
                <span class="ev-badge" :class="`is-${scoreTone(s.relevance)}`">{{ i + 1 }}</span>
                <span class="ev-main">
                  <span class="ev-line">
                    <span class="ev-name">{{ docName(s) }}</span>
                    <span v-if="s.relevance != null" class="ev-score" :class="`is-${scoreTone(s.relevance)}`">{{ scoreLabel(s.relevance) }}</span>
                  </span>
                  <span class="ev-where">{{ where(s) }}</span>
                  <span class="ev-snippet">… {{ clip(s) }}…</span>
                </span>
              </button>
            </li>
          </ol>

          <button v-if="canExpand" type="button" class="ev-all" data-test="ev-all" @click="showAll = !showAll">
            {{ showAll ? 'Show fewer' : `View all evidence (${sources.length})` }} <Icon :name="showAll ? 'chevronUp' : 'arrowRight'" :size="14" />
          </button>
          <RouterLink v-else-if="sources.length && traceId" :to="`/traces/${traceId}`" class="ev-all" data-test="ev-trace-link">
            View all evidence <Icon name="arrowRight" :size="14" />
          </RouterLink>
        </section>

        <!-- Trace: what ran, how long each step took, and the quality scores. -->
        <section v-else-if="tab === 'trace'" role="tabpanel">
          <p v-if="!stages.length" class="ev-empty" data-test="ev-trace-empty">
            {{ message ? 'The trace is saved once the answer has been evaluated.' : 'No answer yet.' }}
          </p>
          <ol v-else class="ev-steps">
            <li v-for="st in stages" :key="st.key" class="ev-step">
              <span class="ev-step-dot"><Icon name="check" :size="11" :stroke-width="3" /></span>
              <span class="ev-step-text"><span class="ev-step-name">{{ st.label }}</span><span class="ev-step-detail">{{ st.detail }}</span></span>
              <span class="ev-step-ms mono">{{ formatDuration(st.ms) }}</span>
            </li>
          </ol>
          <dl v-if="metrics.some((m) => m.value != null)" class="ev-metrics">
            <div v-for="m in metrics" :key="m.key" class="ev-metric">
              <dt>{{ m.label }}</dt><dd class="mono" :class="`is-${scoreTone(m.value)}`">{{ scoreLabel(m.value) }}</dd>
            </div>
          </dl>
        </section>

        <!-- Details: the facts needed to reproduce or explain the answer. -->
        <section v-else role="tabpanel">
          <p v-if="!message" class="ev-empty" data-test="ev-details-empty">No answer yet.</p>
          <dl v-else class="ev-facts">
            <div v-for="f in facts" :key="f.label" class="ev-fact"><dt>{{ f.label }}</dt><dd :class="f.tone && `is-${f.tone}`">{{ f.value }}</dd></div>
          </dl>
        </section>
      </div>
  </aside>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import Icon from '@/components/Icon.vue'
import AnswerPanel from '@/features/chat/components/AnswerPanel.vue'
import { formatDuration, scoreLabel, scoreTone } from '@/features/chat/metrics'
import { rerankStatus } from '@/features/chat/verification'
import { pageLabel, sourceDocName } from '@/features/chat/sources'
import { shortModel } from '@/features/chat/traceView'

// The right-hand column. `sources`, `message`, `stages` and `metrics` come from useLatestRun;
// the panel itself only decides how to lay them out.
const props = defineProps({
  sources: { type: Array, default: () => [] },
  message: { type: Object, default: null },
  trace: { type: Object, default: null },
  stages: { type: Array, default: () => [] },
  metrics: { type: Array, default: () => [] },
  documents: { type: Array, default: () => [] },
  loading: { type: Boolean, default: false },
})
const emit = defineEmits(['open-source', 'close'])

const TABS = [
  { key: 'answer', label: 'Answer' },
  { key: 'citations', label: 'Citations' },
  { key: 'trace', label: 'Trace' },
  { key: 'details', label: 'Details' },
]
const LIMIT = 5

const tab = ref('answer')
const showAll = ref(false)
const traceId = computed(() => props.message?.traceId || '')

// Best first. Passages the reranker did not score keep the order retrieval gave them.
const ranked = computed(() => [...props.sources].sort((a, b) => (b.relevance ?? -1) - (a.relevance ?? -1)))
const visibleSources = computed(() => (showAll.value ? ranked.value : ranked.value.slice(0, LIMIT)))
const canExpand = computed(() => ranked.value.length > LIMIT)

// A new answer starts from the short list again.
watch(traceId, () => { showAll.value = false })

const docName = (s) => s.document_name || sourceDocName(s, props.documents)

function where(s) {
  const page = pageLabel(s).replace(/^pp?/, (m) => (m === 'pp' ? 'Pages ' : 'Page '))
  const section = s.section_no ? `Section ${s.section_no}` : (s.section_path ? s.section_path.split('›').pop().split('>').pop().trim() : '')
  return section ? `${page} · ${section}` : page
}
function clip(s) {
  const text = String(s.caption || s.snippet || '').replace(/\s+/g, ' ').trim()
  return text.length > 150 ? text.slice(0, 150).trimEnd() : text
}

const facts = computed(() => {
  const m = props.message
  if (!m) return []
  const v = props.trace?.versions || {}
  const decision = props.trace?.mcp_decision
  const rows = [
    { label: 'Status', value: props.trace?.blocked || m.blocked ? 'Blocked by the quality gate' : (m.metrics ? 'Allowed' : 'Pending evaluation'), tone: props.trace?.blocked || m.blocked ? 'block' : (m.metrics ? 'allow' : '') },
    { label: 'Answer length', value: m.style && m.style !== 'ask' ? m.style.replace('_', ' ') : 'auto' },
    { label: 'Sources used', value: String(props.sources.length) },
  ]
  if (m.topRelevance != null && m.topRelevance <= 1) rows.push({ label: 'Top relevance', value: scoreLabel(m.topRelevance) })
  const ranking = rerankStatus(m)
  if (ranking) rows.push({ label: 'Passage ranking', value: ranking.label, tone: ranking.fallback ? 'block' : '' })
  if (m.grounding) rows.push({ label: 'Grounding', value: m.grounding.verified ? 'Verified' : 'Partially verified' })
  if (decision) rows.push({ label: 'Gate decision', value: decision.allow ? 'Allowed' : `Blocked (${String(decision.reason || '').replace(/_/g, ' ')})` })
  if (v.generator_model) rows.push({ label: 'Model', value: shortModel(v.generator_model) })
  if (v.embedding_model) rows.push({ label: 'Embeddings', value: shortModel(v.embedding_model) })
  if (traceId.value) rows.push({ label: 'Trace', value: traceId.value })
  return rows
})
</script>

<style scoped>
.ev {
  display: flex; flex-direction: column; min-height: 0; min-width: 0; overflow: hidden; background: var(--color-surface);
  border-left: 1px solid var(--color-border); padding: var(--space-5) var(--space-4) 0;
}
.ev-head, .ev-tabs { flex-shrink: 0; }
.ev-body { flex: 1 1 auto; min-height: 0; overflow-y: auto; overflow-x: hidden; padding: 0 4px var(--space-5) 0; margin-right: -4px; }
.ev-head { display: flex; align-items: center; justify-content: space-between; margin-bottom: var(--space-4); }
.ev-title { margin: 0; display: flex; align-items: center; gap: 8px; font-size: 18px; font-weight: 700; letter-spacing: -0.01em; }
.ev-count { display: inline-grid; place-items: center; min-width: 24px; height: 22px; padding: 0 7px; border-radius: var(--radius-full); background: var(--color-accent-soft); color: var(--color-accent); font-size: 12.5px; font-weight: 700; }
.ev-head-actions { display: flex; gap: 2px; }
.ev-icon { display: grid; place-items: center; width: 30px; height: 30px; border: 0; border-radius: var(--radius-sm); background: none; color: var(--color-text-muted); cursor: pointer; }
.ev-icon:hover { background: var(--color-surface-sunken); color: var(--color-text); }

.ev-tabs { display: flex; justify-content: space-between; gap: var(--space-2); border-bottom: 1px solid var(--color-border); margin-bottom: var(--space-4); }
.ev-tab { position: relative; padding: 8px 2px 10px; border: 0; background: none; cursor: pointer; font: inherit; font-size: 13.5px; font-weight: 600; color: var(--color-text-muted); white-space: nowrap; }
.ev-tab:hover { color: var(--color-text); }
.ev-tab.is-active { color: var(--color-accent); }
.ev-tab.is-active::after { content: ''; position: absolute; left: 0; right: 0; bottom: -1px; height: 2px; background: var(--color-accent); border-radius: 2px; }

.ev-sub { display: flex; align-items: center; gap: 6px; margin: 0 0 var(--space-3); font-size: 13.5px; font-weight: 600; color: var(--color-text); }
.ev-info { display: inline-grid; color: var(--color-text-faint); cursor: help; }
.ev-empty { margin: var(--space-3) 0; font-size: 13.5px; line-height: 1.55; color: var(--color-text-muted); }

.ev-list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 4px; }
.ev-card { display: flex; gap: 12px; width: 100%; padding: 10px 8px; border: 0; background: none; border-radius: var(--radius-md); cursor: pointer; text-align: left; font: inherit; color: var(--color-text); }
.ev-card:hover { background: var(--color-surface-sunken); }
.ev-badge { display: grid; place-items: center; flex-shrink: 0; width: 28px; height: 28px; border-radius: 8px; font-size: 13px; font-weight: 700; background: var(--color-accent-soft); color: var(--color-accent); }
.ev-badge.is-mid { background: var(--color-warn-dim); color: var(--color-warn); }
.ev-badge.is-low { background: var(--color-block-dim); color: var(--color-block); }
.ev-main { display: flex; flex-direction: column; gap: 3px; min-width: 0; flex: 1; }
.ev-line { display: flex; align-items: flex-start; justify-content: space-between; gap: 8px; }
.ev-name { font-size: 13.5px; font-weight: 600; line-height: 1.35; overflow-wrap: anywhere; }
.ev-score { flex-shrink: 0; padding: 1px 8px; border-radius: var(--radius-sm); font-size: 12px; font-weight: 700; font-feature-settings: 'tnum' 1; background: var(--color-allow-dim); color: var(--color-allow); }
.ev-score.is-mid { background: var(--color-warn-dim); color: var(--color-warn); }
.ev-score.is-low { background: var(--color-block-dim); color: var(--color-block); }
.ev-where { font-size: 12px; color: var(--color-text-faint); }
.ev-snippet { font-size: 12.5px; line-height: 1.5; color: var(--color-text-muted); display: -webkit-box; -webkit-line-clamp: 3; -webkit-box-orient: vertical; overflow: hidden; }

.ev-all {
  display: flex; align-items: center; justify-content: center; gap: 8px; width: 100%; margin-top: var(--space-4); padding: 11px 12px; border: 0;
  border-radius: var(--radius-md); background: var(--color-accent-weak); color: var(--color-accent); font: inherit; font-size: 13.5px; font-weight: 600; cursor: pointer; text-decoration: none;
}
.ev-all:hover { background: var(--color-accent-soft); }

.ev-steps { list-style: none; margin: 0 0 var(--space-4); padding: 0; display: flex; flex-direction: column; gap: 2px; }
.ev-step { display: flex; align-items: center; gap: 10px; padding: 8px 4px; }
.ev-step-dot { display: grid; place-items: center; width: 20px; height: 20px; border-radius: 50%; background: var(--color-allow-dim); color: var(--color-allow); flex-shrink: 0; }
.ev-step-text { display: flex; flex-direction: column; flex: 1; min-width: 0; line-height: 1.3; }
.ev-step-name { font-size: 13.5px; font-weight: 600; }
.ev-step-detail { font-size: 12px; color: var(--color-text-faint); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ev-step-ms { font-size: 12.5px; color: var(--color-text-muted); }

.ev-metrics, .ev-facts { margin: 0; display: flex; flex-direction: column; border-top: 1px solid var(--color-border-subtle); }
.ev-metric, .ev-fact { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; padding: 9px 2px; border-bottom: 1px solid var(--color-border-subtle); }
.ev-metric dt, .ev-fact dt { font-size: 13px; color: var(--color-text-muted); flex-shrink: 0; }
.ev-metric dd, .ev-fact dd { margin: 0; min-width: 0; font-size: 13.5px; font-weight: 600; text-align: right; overflow-wrap: anywhere; word-break: break-word; }
.ev-metric dd.is-high { color: var(--color-allow); }
.ev-metric dd.is-mid { color: var(--color-warn); }
.ev-metric dd.is-low { color: var(--color-block); }
.ev-fact dd.is-allow { color: var(--color-allow); }
.ev-fact dd.is-block { color: var(--color-block); }
</style>
