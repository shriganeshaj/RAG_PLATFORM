<template>
  <div class="bot-meta">
    <span v-if="msg.isSummary" class="badge-base badge-info"><Icon name="file" :size="12" :stroke-width="1.5" /> Summary</span>
    <span v-else-if="msg.route" class="badge-base badge-info" title="Answered from a stored summary — no retrieval was needed."><Icon name="file" :size="12" :stroke-width="1.5" /> Stored summary</span>
    <span v-else-if="msg.noAnswerReason === 'unverified_claims'" class="badge-base badge-warning" :title="msg.grounding?.verdict_reason || 'The draft answer failed claim verification, so it was withheld.'"><Icon name="ban" :size="12" :stroke-width="1.5" /> Couldn't verify answer</span>
    <span v-else-if="msg.noAnswer" class="badge-base badge-warning" title="Retrieval found nothing relevant enough to answer from, so no answer was generated."><Icon name="ban" :size="12" :stroke-width="1.5" /> Not in knowledge base</span>
    <span v-else-if="msg.blocked" class="badge-base badge-critical"><Icon name="ban" :size="12" :stroke-width="1.5" /> Blocked</span>
    <!-- The ONE verification status (see verification.js). It replaces the old default "Allowed" badge,
         which reported the statistical quality gate but read as "verified". -->
    <span
      v-else class="badge-base" :class="statusClass" :title="status.blurb" :data-test="status.key === 'unverified' ? 'badge-unverified' : 'badge-status-' + status.key"
    ><Icon :name="status.key === 'verified' ? 'checkCircle' : status.key === 'streaming' ? 'info' : status.tone === 'warn' ? 'ban' : 'info'" :size="12" :stroke-width="1.5" /> {{ status.label }}</span>
    <!-- Claim-level grounding verdict — only present when the backend has claim
         verification enabled; a separate, finer-grained signal than the
         Allowed/Blocked badge above (which reflects the statistical MCP gate). -->
    <span
      v-if="msg.grounding"
      class="badge-base"
      :class="msg.grounding.verified ? 'badge-nominal' : 'badge-warning'"
      :title="groundingTitle(msg.grounding)"
    >
      <Icon :name="msg.grounding.verified ? 'checkCircle' : 'ban'" :size="12" :stroke-width="1.5" />
      {{ msg.grounding.verified ? 'Grounded' : 'Partially grounded' }}
      <span v-if="msg.grounding.claim_count" class="mono">
        {{ msg.grounding.supported_claim_count }}/{{ msg.grounding.claim_count }}
      </span>
    </span>
    <span
      v-if="msg.corrected" class="badge-base badge-warning" data-test="badge-corrected"
      title="A safety check removed or changed part of this answer after it started streaming (for example a secret or personal data that is not in your sources)."
    ><Icon name="shield" :size="12" :stroke-width="1.5" /> Edited by safety check</span>
    <!-- Single at-a-glance confidence read: best available signal, see
         confidenceInfo(). -->
    <span
      v-if="confidence"
      class="badge-base"
      :class="'conf-' + confidence.level"
      :title="confidence.title"
    >
      Confidence: {{ confidence.label }}
      <span class="mono">{{ confidence.pct }}%</span>
    </span>
    <span v-if="msg.latency?.retrieval_ms != null" class="badge-base badge-info mono" title="Time spent retrieving context">
      Retrieval {{ Math.round(msg.latency.retrieval_ms) }}ms
    </span>
    <span class="trace-id mono">TRACE·{{ msg.traceId?.slice(-8) }}</span>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import Icon from '@/components/Icon.vue'
import { confidenceInfo, groundingTitle } from '@/features/chat/grounding'
import { verificationStatus } from '@/features/chat/verification'

const props = defineProps({
  msg: { type: Object, required: true },
})

const confidence = computed(() => confidenceInfo(props.msg))
const status = computed(() => verificationStatus(props.msg))
const statusClass = computed(
  () => ({ ok: 'badge-nominal', warn: 'badge-warning', info: 'badge-info' })[status.value.tone] || 'badge-info',
)
</script>

<style scoped>
.bot-meta { display: flex; align-items: center; gap: var(--space-3); margin-bottom: var(--space-3); padding-bottom: var(--space-2); border-bottom: 1px solid var(--color-border-subtle); }
.trace-id { font-size: 9.5px; font-weight: 500; letter-spacing: 0.08em; color: var(--color-text-faint); margin-left: auto; }
.conf-high   { background: color-mix(in srgb, var(--color-allow) 16%, transparent); color: var(--color-allow); }
.conf-medium { background: color-mix(in srgb, var(--color-warn) 16%, transparent);  color: var(--color-warn); }
.conf-low    { background: color-mix(in srgb, var(--color-block) 16%, transparent); color: var(--color-block); }
</style>
