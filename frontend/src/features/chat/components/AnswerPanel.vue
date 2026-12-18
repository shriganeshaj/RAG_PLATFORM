<template>
  <div class="ap" data-test="answer-panel">
    <p v-if="!message" class="ap-empty" data-test="ap-empty">No answer yet. Ask a question and the answer, with how well it is backed by the sources, appears here.</p>

    <div v-else-if="message.loading || (message.streaming && !message.text)" class="ap-empty" data-test="ap-pending">
      <span class="ap-spin" aria-hidden="true" /> Writing the answer…
    </div>

    <template v-else>
      <!-- 1. The answer itself -->
      <section class="ap-sec" aria-label="Answer">
        <h3 class="ap-h">Answer <span v-if="message.streaming" class="ap-live">writing…</span></h3>
        <MarkdownHtml v-if="message.text" class="ap-answer" :html="html" data-test="ap-answer" />
        <p v-else class="ap-muted" data-test="ap-no-text">The answer text is empty.</p>
      </section>

      <!-- 2. Verdict: how well it is grounded -->
      <section class="ap-sec" aria-label="Grounding">
        <h3 class="ap-h">Grounding</h3>
        <div v-if="status" class="ap-status" :class="`is-${status.tone}`" data-test="ap-status">
          <strong>{{ status.label }}</strong>
          <span>{{ status.blurb }}</span>
          <span v-if="status.reason" class="ap-reason">{{ status.reason }}</span>
        </div>
        <p v-else class="ap-muted" data-test="ap-unchecked">
          Grounding was not checked for this answer. Turn on claim verification to get a verdict.
        </p>
      </section>

      <!-- 3. What the question needed, and whether the evidence covers it -->
      <section v-if="coverage.length" class="ap-sec" aria-label="Question coverage">
        <h3 class="ap-h">What the question needed</h3>
        <ul class="ap-facts">
          <li v-for="f in coverage" :key="f.id" class="ap-fact" data-test="ap-fact">
            <div class="ap-fact-top">
              <span class="ap-fact-text">{{ f.text }}</span>
              <span class="ap-chip" :class="`is-${f.tone}`">{{ f.label }}</span>
            </div>
            <div v-if="f.cites.length || f.unaddressed" class="ap-fact-meta">
              <span v-for="c in f.cites" :key="c" class="ap-cite">{{ c }}</span>
              <span v-if="f.unaddressed" class="ap-warn">not addressed in the answer</span>
            </div>
            <ul v-if="f.versions.length" class="ap-versions">
              <li v-for="v in f.versions" :key="v.doc"><strong>{{ v.doc }}</strong>: {{ v.values.join(', ') }}</li>
            </ul>
            <p v-if="f.reason && f.status !== 'supported'" class="ap-reason">{{ f.reason }}</p>
          </li>
        </ul>
      </section>

      <!-- 4. Claim and citation checks -->
      <section v-if="claims || citations" class="ap-sec" aria-label="Checks">
        <h3 class="ap-h">Checks</h3>
        <dl class="ap-kv">
          <template v-if="claims">
            <div><dt>Claims supported</dt><dd data-test="ap-claims">{{ claims.supported }} of {{ claims.total }}<span v-if="claims.rate != null"> · {{ claims.rate }}%</span></dd></div>
            <div v-if="claims.contradicted"><dt>Contradicted</dt><dd class="is-bad">{{ claims.contradicted }}</dd></div>
            <div v-if="claims.repairs"><dt>Repaired</dt><dd>{{ claims.repairs }} time{{ claims.repairs === 1 ? '' : 's' }}</dd></div>
          </template>
          <template v-if="citations">
            <div v-if="citations.markers != null"><dt>Citation markers</dt><dd>{{ citations.markers }}</dd></div>
            <div v-if="citations.removed"><dt>Removed (no such source)</dt><dd class="is-warn">{{ citations.removed }}</dd></div>
            <div v-if="citations.reassigned"><dt>Re-pointed to the right source</dt><dd>{{ citations.reassigned }}</dd></div>
          </template>
        </dl>
        <div v-if="claims && claims.removed.length" class="ap-removed" data-test="ap-removed">
          <p class="ap-muted">Left out because they could not be verified:</p>
          <ul><li v-for="(s, i) in claims.removed" :key="i">{{ s }}</li></ul>
        </div>
      </section>

      <!-- 5. Where it cites -->
      <section v-if="cited.length" class="ap-sec" aria-label="Sources cited">
        <h3 class="ap-h">Sources cited</h3>
        <ul class="ap-cited">
          <li v-for="c in cited" :key="c.id" data-test="ap-cited"><span class="ap-cite">{{ c.id }}</span> {{ c.name }} <span class="ap-muted">· {{ c.where }}</span></li>
        </ul>
      </section>

      <!-- 6. Scores and timing -->
      <section v-if="scored.length || timings.length" class="ap-sec" aria-label="Scores and timing">
        <h3 class="ap-h">Scores &amp; timing</h3>
        <dl v-if="scored.length" class="ap-kv">
          <div v-for="m in scored" :key="m.key"><dt>{{ m.label }}</dt><dd :class="`is-${scoreTone(m.value)}`">{{ scoreLabel(m.value) }}</dd></div>
        </dl>
        <p v-else class="ap-muted">Quality scores arrive once the background evaluation finishes.</p>
        <div v-if="timings.length" class="ap-times">
          <span v-for="t in timings" :key="t.key" class="ap-time">{{ t.label }} <strong>{{ formatDuration(t.ms) }}</strong></span>
        </div>
      </section>
    </template>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import {
  answerStatus, citationSummary, citedEvidence, claimSummary, coverageRows, latencyChips,
} from '@/features/chat/answerStructure'
import { renderMarkdown } from '@/features/chat/markdown'
import { formatDuration, scoreLabel, scoreTone } from '@/features/chat/metrics'
import MarkdownHtml from './MarkdownHtml.vue'

// The newest answer laid out as a structure: the text, a grounding verdict, which parts
// of the question were covered, the claim/citation checks, the sources it cites and its
// scores. Everything comes from `message` (and the scores `metrics` already derived by
// useLatestRun); a section the server sent no data for is left out, never faked.
const props = defineProps({
  message: { type: Object, default: null },
  metrics: { type: Array, default: () => [] },
})

const html = computed(() => renderMarkdown(props.message?.text || ''))
const status = computed(() => answerStatus(props.message))
const coverage = computed(() => coverageRows(props.message))
const claims = computed(() => claimSummary(props.message))
const citations = computed(() => citationSummary(props.message))
const cited = computed(() => citedEvidence(props.message))
const scored = computed(() => props.metrics.filter((m) => m.value != null))
const timings = computed(() => latencyChips(props.message?.latency))
</script>

<style scoped>
.ap { display: flex; flex-direction: column; gap: var(--space-5); min-width: 0; }
.ap-empty { display: flex; align-items: center; gap: 8px; margin: var(--space-3) 0; font-size: 13.5px; line-height: 1.55; color: var(--color-text-muted); }
.ap-spin { width: 12px; height: 12px; border: 2px solid var(--color-border); border-top-color: var(--color-accent); border-radius: 50%; animation: ap-spin 0.7s linear infinite; }
@keyframes ap-spin { to { transform: rotate(360deg); } }
.ap-sec { min-width: 0; }
.ap-h { display: flex; align-items: baseline; gap: 8px; margin: 0 0 var(--space-2); font-size: 11px; font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase; color: var(--color-text-faint); }
.ap-live { font-size: 10.5px; font-weight: 600; letter-spacing: 0; text-transform: none; color: var(--color-accent); }
.ap-answer { font-size: 14px; line-height: 1.65; color: var(--color-text); overflow-wrap: anywhere; }
.ap-muted { margin: 0; font-size: 12.5px; line-height: 1.5; color: var(--color-text-muted); }

.ap-status { display: flex; flex-direction: column; gap: 3px; padding: 10px 12px; border-radius: var(--radius-md); border: 1px solid var(--color-border); font-size: 12.5px; line-height: 1.45; color: var(--color-text-muted); }
.ap-status strong { font-size: 14px; color: var(--color-text); }
.ap-status.is-good { background: var(--color-allow-dim); border-color: var(--color-allow-line); }
.ap-status.is-good strong { color: var(--color-allow); }
.ap-status.is-warn { background: var(--color-warn-dim); border-color: var(--color-warn-line); }
.ap-status.is-warn strong { color: var(--color-warn); }
.ap-status.is-bad { background: var(--color-block-dim); border-color: var(--color-block-line); }
.ap-status.is-bad strong { color: var(--color-block); }
.ap-reason { margin: 4px 0 0; font-size: 12px; color: var(--color-text-faint); }

.ap-facts { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 6px; }
.ap-fact { padding: 8px 10px; border: 1px solid var(--color-border-subtle); border-radius: var(--radius-md); background: var(--color-surface-sunken); }
.ap-fact-top { display: flex; align-items: flex-start; justify-content: space-between; gap: 8px; }
.ap-fact-text { font-size: 13px; font-weight: 600; line-height: 1.4; overflow-wrap: anywhere; color: var(--color-text); }
.ap-chip { flex: none; padding: 1px 8px; border-radius: var(--radius-sm); font-size: 11px; font-weight: 700; background: var(--color-border); color: var(--color-text-muted); white-space: nowrap; }
.ap-chip.is-good { background: var(--color-allow-dim); color: var(--color-allow); }
.ap-chip.is-warn { background: var(--color-warn-dim); color: var(--color-warn); }
.ap-chip.is-bad { background: var(--color-block-dim); color: var(--color-block); }
.ap-fact-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin-top: 5px; }
.ap-cite { display: inline-block; padding: 0 6px; border-radius: var(--radius-sm); background: var(--color-accent-soft); color: var(--color-accent); font-family: var(--font-mono); font-size: 11px; font-weight: 700; }
.ap-warn { font-size: 11.5px; color: var(--color-warn); }
.ap-versions { margin: 6px 0 0; padding-left: 16px; font-size: 12px; color: var(--color-text-muted); }

.ap-kv { display: grid; grid-template-columns: 1fr; gap: 4px; margin: 0; }
.ap-kv > div { display: flex; justify-content: space-between; gap: 12px; font-size: 12.5px; }
.ap-kv dt { color: var(--color-text-muted); }
.ap-kv dd { margin: 0; font-family: var(--font-mono); font-feature-settings: 'tnum' 1; color: var(--color-text); }
.ap-kv .is-bad, .ap-kv .is-low { color: var(--color-block); }
.ap-kv .is-warn, .ap-kv .is-mid { color: var(--color-warn); }
.ap-kv .is-high { color: var(--color-allow); }
.ap-removed { margin-top: var(--space-2); font-size: 12px; color: var(--color-text-muted); }
.ap-removed ul { margin: 4px 0 0; padding-left: 16px; }
.ap-cited { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 5px; font-size: 12.5px; color: var(--color-text); }
.ap-times { display: flex; flex-wrap: wrap; gap: 6px 14px; margin-top: var(--space-2); }
.ap-time { font-size: 10px; font-weight: 600; letter-spacing: 0.06em; text-transform: uppercase; color: var(--color-text-faint); }
.ap-time strong { margin-left: 4px; font-family: var(--font-mono); font-size: 11.5px; letter-spacing: 0; text-transform: none; color: var(--color-text); }
</style>
