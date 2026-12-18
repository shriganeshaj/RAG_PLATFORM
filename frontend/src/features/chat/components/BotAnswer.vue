<template>
  <div class="bot-body" :class="{ 'no-side': msg.isSummary }">

    <!-- ── Left: answer + sources + latency ─────────────────── -->
    <div class="bot-left">
      <MessageBadges :msg="msg" />

      <!-- Re-answer at a different length. The question is kept on the
           message, so this needs no retyping. -->
      <RestyleRow
        v-if="msg.query && !msg.isSummary"
        :active-style="msg.style || 'auto'"
        :loading="loading"
        @choose="emit('choose-style', $event)"
      />

      <!-- Answer (rendered Markdown). When claim verification ran,
           [E1]-style citation markers become clickable buttons —
           see onCitationClick / the evidence panel below. -->
      <MarkdownHtml
        class="bot-answer"
        :class="{ 'has-citations': msg.grounding?.evidence?.length || msg.sources?.length }"
        :html="renderAnswerHtml(msg)"
        @click="emit('citation-click', $event)"
      />
      <span v-if="msg.streaming" class="stream-cursor" aria-hidden="true"></span>

      <!-- What a reader needs to know about HOW MUCH to trust this text: draft, cut off, trimmed, partial. -->
      <p
        v-for="note in notices" :key="note.key" class="answer-notice" :class="'notice-' + note.tone"
        :data-test="'notice-' + note.key" role="note"
      >{{ note.text }}</p>

      <EvidencePanel v-if="evidence" :evidence="evidence" @close="emit('close-evidence')" />

      <!-- The Evidence panel lists the NEWEST answer's sources; this keeps every earlier
           answer's passages one click away, folded so a long thread stays readable. -->
      <details v-if="msg.sources?.length" class="bot-sources">
        <summary>Sources ({{ msg.sources.length }})</summary>
        <SourceList :sources="msg.sources" @open="emit('open-source', $event)" />
      </details>

      <FollowupList
        v-if="msg.followups?.length && !msg.streaming"
        :followups="msg.followups"
        :loading="loading"
        @pick="emit('pick-followup', $event)"
      />

      <!-- Latency -->
      <div v-if="msg.latency && Object.keys(msg.latency).length" class="latency-row">
        <span v-for="(v, k) in msg.latency" :key="k" class="latency-chip">
          {{ latencyLabel(k) }} <strong>{{ v }}ms</strong>
        </span>
      </div>
    </div>

    <!-- ── Right: evaluation metrics panel ──────────────────── -->
    <!-- No metrics yet. Two distinct waits: still typing out the answer,
         vs. answer finished and evaluation now running in the background
         (async mode, and every streamed answer). Summaries skip both. -->
    <MetricsPanel :msg="msg" />

  </div>
</template>

<script setup>
import { computed } from 'vue'
import { renderAnswerHtml } from '@/features/chat/markdown'
import { answerNotices } from '@/features/chat/verification'
import { latencyLabel } from '@/features/chat/metrics'
import EvidencePanel from './EvidencePanel.vue'
import FollowupList from './FollowupList.vue'
import MarkdownHtml from './MarkdownHtml.vue'
import MessageBadges from './MessageBadges.vue'
import MetricsPanel from './MetricsPanel.vue'
import RestyleRow from './RestyleRow.vue'
import SourceList from './SourceList.vue'

// A resolved answer: badges, text, citations, sources, follow-ups on the left,
// evaluation metrics on the right. `evidence` is the open citation panel for
// THIS message (null when none).
const props = defineProps({
  msg: { type: Object, required: true },
  evidence: { type: Object, default: null },
  loading: { type: Boolean, default: false },
})
const notices = computed(() => answerNotices(props.msg))
const emit = defineEmits(['choose-style', 'citation-click', 'close-evidence', 'open-source', 'pick-followup'])
</script>

<style scoped>
.answer-notice { margin: var(--space-2) 0 0; font-size: 12px; line-height: 1.45; padding: 6px 10px; border-radius: 6px; border-left: 3px solid var(--color-border); color: var(--color-text-muted); background: color-mix(in srgb, var(--color-border) 12%, transparent); }
.answer-notice.notice-warn { border-left-color: var(--color-warn); }
/* ── Bot body — SIDE BY SIDE ──────────────────────────────────────────────── */
.bot-body {
  display: flex;
  flex-direction: column;
  gap: var(--space-4);
}

/* ── Left: answer ─────────────────────────────────────────────────────────── */
.bot-left { min-width: 0; }

.stream-cursor {
  display: inline-block;
  width: 2px;
  height: 15px;
  margin-left: 2px;
  vertical-align: text-bottom;
  background: var(--color-accent);
  animation: cursor-blink 0.9s step-end infinite;
}
@keyframes cursor-blink { 0%, 50% { opacity: 1; } 50.01%, 100% { opacity: 0; } }

.bot-answer {
  font-size: 14.5px;
  line-height: 1.72;
  margin: 0 0 var(--space-4);
  color: var(--color-text);
}

/* Citation markers — [E1] rendered inline by the answer's own markdown,
   turned into a button when it matches a real evidence_id (see
   renderAnswerHtml). Styled to read as part of the sentence, not as a
   separate UI chrome element, until hovered/focused. */
.bot-answer.has-citations :deep(.citation-ref) {
  all: unset;
  cursor: pointer;
  color: var(--color-accent);
  font-family: var(--font-mono);
  font-size: 0.85em;
  font-weight: 700;
  padding: 0 1px;
  border-radius: var(--radius-sm);
}
.bot-answer.has-citations :deep(.citation-ref:hover),
.bot-answer.has-citations :deep(.citation-ref:focus-visible) {
  background: var(--color-accent-weak);
  outline: 1px solid var(--color-accent);
}

/* Latency — a telemetry strip under the answer. */
.latency-row { display: flex; flex-wrap: wrap; gap: var(--space-4); margin-top: var(--space-3); border-top: 1px solid var(--color-border-subtle); padding-top: var(--space-3); }
.latency-chip { font-size: 9.5px; font-weight: 600; letter-spacing: 0.08em; text-transform: uppercase; color: var(--color-text-faint); }
.latency-chip strong { font-family: var(--font-mono); font-size: 12px; color: var(--color-data); font-weight: 700; margin-left: 5px; letter-spacing: 0; font-feature-settings: 'tnum' 1; }

.bot-sources { margin: 0 0 var(--space-4); }
.bot-sources > summary { cursor: pointer; font-size: 12.5px; font-weight: 600; color: var(--color-text-muted); list-style-position: inside; padding: 4px 0; }
.bot-sources > summary:hover { color: var(--color-accent); }
</style>
