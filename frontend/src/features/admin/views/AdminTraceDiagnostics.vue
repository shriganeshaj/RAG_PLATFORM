<template>
  <div>
    <div class="adm-head">
      <div>
        <RouterLink to="/admin/diagnostics" class="dg-back">← Pipeline diagnostics</RouterLink>
        <h1 class="adm-title">Trace <span class="adm-mono" data-test="trace-id">{{ traceId }}</span></h1>
        <p v-if="t" class="adm-sub">
          <span class="adm-tag" :class="`adm-tag-${statusTone(t.trace.status)}`" data-test="trace-status">{{ t.trace.status }}</span>
          outcome: {{ t.trace.outcome.replace('_', ' ') }} · {{ fmtDate(t.trace.started_at) }} · worker {{ t.trace.worker_id || '—' }}
          · {{ t.trace.cold ? 'cold' : 'warm' }} · {{ t.trace.concurrency }} in flight
          <template v-if="t.trace.abort_reason"> · aborted: <span class="adm-mono">{{ t.trace.abort_reason }}</span></template>
        </p>
      </div>
      <div class="adm-toolbar">
        <a v-if="t && t.langfuse_url" :href="t.langfuse_url" class="adm-btn" target="_blank" rel="noopener noreferrer" data-test="langfuse-link">Open in Langfuse</a>
        <RouterLink v-if="t" :to="t.trace_page" class="adm-btn" data-test="trace-page-link">Full trace (prompt &amp; answer)</RouterLink>
      </div>
    </div>

    <StateBlock :loading="state.loading.value" :error="notFound ? '' : state.error.value" :has-data="Boolean(t)" :unavailable="notFound ? 'This trace does not exist, or is outside what you are allowed to see.' : ''" @retry="state.run(traceId)">
      <template v-if="t">
        <section class="adm-section" v-if="t.hypotheses.length" data-test="hypotheses">
          <h2 class="adm-section-title">Why the request is not a clean success</h2>
          <article v-for="h in t.hypotheses" :key="h.stage" class="adm-card dg-hyp">
            <header class="dg-hyp-head">
              <span class="adm-tag" :class="`adm-tag-${statusTone(h.status)}`">{{ h.status }}</span>
              <strong>{{ stageLabel(h.stage) }}</strong>
              <span v-if="h.fallback_reason" class="adm-mono">{{ h.fallback_reason }}</span>
              <span class="adm-tag adm-tag-neutral">hypothesis</span>
            </header>
            <div class="adm-grid-2">
              <div><h4 class="adm-chart-title">Likely causes (to check)</h4><ul class="adm-help"><li v-for="c in h.likely_causes" :key="c">{{ c }}</li></ul></div>
              <div><h4 class="adm-chart-title">Recommended investigation</h4><ul class="adm-help"><li v-for="c in h.investigate" :key="c">{{ c }}</li></ul></div>
            </div>
          </article>
        </section>

        <section class="adm-section" style="margin-top: var(--space-5)">
          <h2 class="adm-section-title">Timeline</h2>
          <p v-if="!bars.length" class="adm-muted">No stage has measured start and end times.</p>
          <div v-else class="dg-wf" data-test="waterfall" role="img" :aria-label="`Stage timeline of trace ${traceId}`">
            <div v-for="b in bars" :key="b.stage" class="dg-wf-row">
              <span class="dg-wf-name">{{ b.label }}</span>
              <span class="dg-wf-track"><span class="dg-wf-bar" :class="`dg-wf-${statusTone(b.status)}`" :style="{ left: b.left + '%', width: b.width + '%' }"></span></span>
              <span class="dg-wf-ms adm-num">{{ fmtMs(b.duration_ms) }}</span>
            </div>
          </div>
          <p class="adm-help">Sub-stages of retrieval are listed below with their measured durations; their start and end are placed inside the retrieval span, so they are not drawn as bars.</p>
        </section>

        <section class="adm-section" style="margin-top: var(--space-5)">
          <h2 class="adm-section-title">Stages</h2>
          <div class="adm-table-wrap">
            <table class="adm-table" data-test="stage-records">
              <thead><tr><th scope="col">Stage</th><th scope="col">Status</th><th scope="col" class="adm-num">Duration</th><th scope="col" class="adm-num">Queue</th><th scope="col" class="adm-num">Exec.</th><th scope="col" class="adm-num">Retry</th><th scope="col" class="adm-num">In → out</th><th scope="col">Cache</th><th scope="col">Timeout / retries</th><th scope="col">Fallback reason</th><th scope="col">Model / version</th></tr></thead>
              <tbody>
                <tr v-for="s in t.stages" :key="s.stage" :data-test="`stage-${s.stage}`">
                  <td><span v-if="s.parent" class="adm-muted">↳ </span>{{ s.label }}</td>
                  <td><span class="adm-tag" :class="`adm-tag-${statusTone(s.status)}`">{{ s.status }}</span></td>
                  <td class="adm-num">{{ fmtMs(s.duration_ms) }}</td><td class="adm-num">{{ fmtMs(s.queue_ms) }}</td><td class="adm-num">{{ fmtMs(s.execution_ms) }}</td><td class="adm-num">{{ fmtMs(s.retry_ms) }}</td>
                  <td class="adm-num">{{ s.input_count ?? '—' }} → {{ s.output_count ?? '—' }}</td>
                  <td>{{ s.cache || '—' }}</td>
                  <td>{{ s.timed_out ? `timed out${s.deadline_ms ? ` (${fmtMs(s.deadline_ms)})` : ''}` : '—' }}{{ s.retries ? ` · ${s.retries} retr${s.retries > 1 ? 'ies' : 'y'}` : '' }}</td>
                  <td class="adm-mono">{{ s.fallback_reason || '—' }}</td>
                  <td class="adm-mono adm-clip" :title="`${s.model} ${s.config_version}`">{{ [s.model, s.config_version].filter(Boolean).join(' · ') || '—' }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <section class="adm-section" style="margin-top: var(--space-5)" data-test="model-calls">
          <h2 class="adm-section-title">Model calls</h2>
          <p v-if="!t.model_calls.length" class="adm-muted">No model calls were recorded for this trace.</p>
          <div v-else class="adm-table-wrap">
            <table class="adm-table">
              <thead><tr><th scope="col">#</th><th scope="col">Purpose</th><th scope="col">Outcome</th><th scope="col" class="adm-num">Total</th><th scope="col" class="adm-num">Queue</th><th scope="col" class="adm-num">Retry</th><th scope="col" class="adm-num">Provider</th><th scope="col" class="adm-num">TTFT</th><th scope="col" class="adm-num">Tokens in/out</th><th scope="col" class="adm-num">Attempts</th></tr></thead>
              <tbody>
                <tr v-for="c in t.model_calls" :key="c.seq">
                  <td class="adm-muted">{{ c.seq + 1 }}</td><td>{{ c.purpose }}</td>
                  <td><span class="adm-tag" :class="`adm-tag-${c.outcome === 'completed' ? 'good' : 'warn'}`">{{ c.outcome.replace('_', ' ') }}</span></td>
                  <td class="adm-num">{{ fmtMs(c.total_ms) }}</td><td class="adm-num">{{ fmtMs(c.queue_ms) }}</td><td class="adm-num">{{ fmtMs(c.retry_ms) }}</td><td class="adm-num">{{ fmtMs(c.provider_ms) }}</td>
                  <td class="adm-num">{{ fmtMs(c.ttft_ms) }}</td><td class="adm-num">{{ c.prompt_tokens }} / {{ c.completion_tokens }}</td><td class="adm-num">{{ c.attempts }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <section class="adm-section" style="margin-top: var(--space-5)" data-test="spans">
          <h2 class="adm-section-title">Execution evidence (numbers and strategy labels only)</h2>
          <details v-for="(s, name) in t.spans" :key="name" class="dg-span">
            <summary><span class="adm-mono">{{ name }}</span> <span class="adm-muted">{{ fmtMs(s.latency_ms) }}</span></summary>
            <dl class="adm-kv"><template v-for="(v, k) in s.data" :key="k"><dt>{{ stageLabel(k) }}</dt><dd>{{ typeof v === 'object' ? JSON.stringify(v) : v }}</dd></template></dl>
          </details>
          <p class="adm-help">Prompts, retrieved passages and answers are never shown here. Open the full trace for those, subject to your access to the knowledge base.</p>
        </section>
      </template>
    </StateBlock>
  </div>
</template>

<script setup>
import { computed, onMounted, watch } from 'vue'
import { RouterLink } from 'vue-router'
import StateBlock from '@/features/admin/components/StateBlock.vue'
import { adminApi } from '@/api/admin'
import { useAsyncData } from '@/composables/useAsyncData'
import { fmtDate, fmtMs } from '@/utils/adminFormat'
import { stageLabel, statusTone, waterfall } from '@/utils/diagFormat'

const props = defineProps({ traceId: { type: String, required: true } })
const state = useAsyncData((id) => adminApi.diagTrace(id))
const t = computed(() => state.data.value)
const notFound = computed(() => state.status.value === 404)
const bars = computed(() => waterfall(t.value?.stages))

watch(() => props.traceId, (id) => state.run(id))
onMounted(() => state.run(props.traceId))
</script>

<style scoped>
.dg-back { color: var(--color-accent); text-decoration: none; font-size: 0.85rem; }
.dg-hyp { margin-bottom: var(--space-3); }
.dg-hyp-head { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2); margin-bottom: var(--space-2); }
.dg-wf { display: grid; gap: 6px; }
.dg-wf-row { display: grid; grid-template-columns: 200px 1fr 80px; gap: var(--space-3); align-items: center; }
.dg-wf-name { font-size: 0.82rem; color: var(--color-text-muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.dg-wf-track { position: relative; height: 14px; background: var(--color-border); border-radius: var(--radius-full); overflow: hidden; }
.dg-wf-bar { position: absolute; top: 0; bottom: 0; border-radius: var(--radius-full); background: var(--color-accent); }
.dg-wf-warn { background: var(--color-warn); }
.dg-wf-bad { background: var(--color-block); }
.dg-wf-good { background: var(--color-allow); }
.dg-span { margin-bottom: var(--space-2); }
.dg-span summary { cursor: pointer; }
</style>
