<template>
  <div class="evidence-panel">
    <!-- Evidence provenance panel — opened by clicking a citation in the answer.
         Shows the raw evidence a claim cites and, for a claim the deterministic
         calculation engine actually computed (not just LLM-asserted), the
         operation/operands/result it ran — per-claim traceability from a
         specific sentence back to a specific number, not just a summary
         "Grounded" badge. -->
    <div class="evidence-panel-head">
      <span class="evidence-panel-title mono">EVIDENCE · {{ evidence.evidenceId }}</span>
      <button class="evidence-panel-close" @click="emit('close')" aria-label="Close evidence panel">
        <Icon name="close" :size="13" />
      </button>
    </div>

    <div class="evidence-panel-body">
      <MarkdownHtml
        v-if="evidence.source?.node_type === 'table' && evidence.source?.table_markdown"
        class="evidence-panel-table"
        :html="renderMarkdown(evidence.source.table_markdown)"
      />
      <img
        v-else-if="evidence.source?.node_type === 'image' && evidence.source?.asset_url"
        :src="evidence.source.asset_url"
        :alt="evidence.source?.caption || 'Evidence figure'"
        class="evidence-panel-image"
        loading="lazy"
      />
      <p v-else class="evidence-panel-text">{{ evidence.text }}</p>
      <div class="evidence-panel-meta mono">
        {{ evidence.documentName || `doc·${evidence.documentId?.slice(-6)}` }} · {{ evidence.pageLabel || `p${evidence.pageNumber}` }}
      </div>
    </div>

    <div v-if="!evidence.claims.length" class="evidence-panel-empty">
      No claim in this answer cites {{ evidence.evidenceId }} directly — it was retrieved as supporting context.
    </div>
    <div v-for="c in evidence.claims" :key="c.claim_id" class="evidence-claim">
      <div class="evidence-claim-head">
        <span class="chip-support badge-base" :class="supportBadgeClass(c.support_type)">{{ c.support_type }}</span>
        <span class="evidence-claim-text">{{ c.claim_text }}</span>
      </div>
      <p v-if="c.note" class="evidence-claim-note">{{ c.note }}</p>

      <!-- Only present when the deterministic engine, not the LLM, computed
           this claim's number — see calc_utils.compute_from_evidence. -->
      <div v-if="c.calculation" class="calc-breakdown">
        <div class="calc-row">
          <span class="calc-label">Operation</span>
          <span class="mono">{{ c.calculation.operation }}</span>
        </div>
        <div class="calc-row">
          <span class="calc-label">Operands</span>
          <span class="mono">{{ formatOperands(c.calculation.operands) }}</span>
        </div>
        <div class="calc-row">
          <span class="calc-label">Result</span>
          <span class="mono calc-result">
            {{ c.calculation.result }}{{ c.calculation.unit ? ' ' + c.calculation.unit : '' }}
          </span>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import Icon from '@/components/Icon.vue'
import { formatOperands, supportBadgeClass } from '@/features/chat/grounding'
import { renderMarkdown } from '@/features/chat/markdown'
import MarkdownHtml from './MarkdownHtml.vue'

// evidence: { msgId, evidenceId, text, documentId, pageNumber, source, claims }
defineProps({
  evidence: { type: Object, required: true },
})
const emit = defineEmits(['close'])
</script>

<style scoped>
.evidence-panel {
  margin: 0 0 var(--space-4);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background: var(--color-surface-sunken);
  overflow: hidden;
}
.evidence-panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: var(--space-2) var(--space-3);
  border-bottom: 1px solid var(--color-border-subtle);
}
.evidence-panel-title { font-size: 10px; font-weight: 700; letter-spacing: 0.08em; color: var(--color-accent); }
.evidence-panel-close {
  display: grid; place-items: center;
  background: none; border: none; cursor: pointer;
  color: var(--color-text-faint); padding: 2px; border-radius: var(--radius-sm);
}
.evidence-panel-close:hover { color: var(--color-text); background: var(--color-accent-weak); }
.evidence-panel-body { padding: var(--space-3); }
.evidence-panel-text { font-size: 12px; color: var(--color-text-muted); white-space: pre-wrap; margin: 0; }
.evidence-panel-table :deep(table) { font-size: 11px; }
.evidence-panel-image { max-width: 100%; max-height: 240px; border-radius: var(--radius-sm); display: block; }
.evidence-panel-meta { margin-top: var(--space-2); font-size: 10px; color: var(--color-text-faint); }
.evidence-panel-empty { padding: 0 var(--space-3) var(--space-3); font-size: 11px; color: var(--color-text-faint); font-style: italic; }

.evidence-claim {
  padding: var(--space-2) var(--space-3);
  border-top: 1px solid var(--color-border-subtle);
}
.evidence-claim-head { display: flex; align-items: baseline; gap: var(--space-2); }
.chip-support { font-size: 9px; padding: 1px 6px; text-transform: uppercase; letter-spacing: 0.04em; flex-shrink: 0; }
.evidence-claim-text { font-size: 12px; color: var(--color-text); }
.evidence-claim-note { margin: var(--space-1) 0 0; font-size: 11px; color: var(--color-text-muted); font-style: italic; }

/* Calculation breakdown — only rendered when a claim's number was actually
   computed by calc_utils, not asserted by the LLM. */
.calc-breakdown {
  margin-top: var(--space-2);
  padding: var(--space-2) var(--space-3);
  border-left: 2px solid var(--color-accent);
  background: var(--color-accent-weak);
  border-radius: 0 var(--radius-sm) var(--radius-sm) 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.calc-row { display: flex; justify-content: space-between; gap: var(--space-3); font-size: 11px; }
.calc-label { color: var(--color-text-faint); }
.calc-result { color: var(--color-accent); font-weight: 700; }
</style>
