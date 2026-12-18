<template>
  <StateBlock :loading="state.loading.value" :error="state.error.value" :has-data="Boolean(q)" loading-text="Loading quality checks…" @retry="load">
    <template v-if="q">
      <section class="adm-section" data-test="live-signals">
        <h2 class="adm-section-title">Live pipeline signals</h2>
        <p class="adm-help">{{ q.live.note }} These are the pipeline's own checks ({{ q.live.basis }}), not gold relevance and not an LLM judge score.</p>
        <div class="adm-grid">
          <StatCard label="Claim-verified answers" :value="fmtNumber(q.live.claim_verified_traces)" :note="`of ${fmtNumber(q.live.traces)} traced`" />
          <StatCard label="Unsupported or contradicted claims" :value="fmtRate(q.live.unsupported_claim_rate)" :tone="q.live.unsupported_claim_rate > 0 ? 'warn' : ''" :note="`${fmtNumber(q.live.claims_checked)} claims checked`" />
          <StatCard label="Invalid citations removed" :value="fmtNumber(q.live.invalid_citations_removed)" :tone="q.live.invalid_citations_removed ? 'warn' : ''" />
          <StatCard label="Answer repairs" :value="fmtNumber(q.live.repairs)" />
          <StatCard label="Abstentions" :value="fmtRate(q.live.abstention_rate)" hint="Whether an abstention was correct needs labels: see Benchmarks" />
          <StatCard label="Held by the quality gate" :value="fmtRate(q.live.gated_rate)" />
          <StatCard label="Rejected at input" :value="fmtRate(q.live.rejected_input_rate)" />
        </div>
      </section>

      <section class="adm-section" style="margin-top: var(--space-5)" data-test="index-health">
        <h2 class="adm-section-title">Ingestion and index health</h2>
        <StateBlock :unavailable="q.index_health.available ? '' : q.index_health.reason">
          <p class="adm-banner" :class="`adm-banner-${bannerTone}`">Overall: {{ q.index_health.status }}</p>
          <div class="adm-table-wrap">
            <table class="adm-table">
              <thead><tr><th scope="col">Check</th><th scope="col">Result</th><th scope="col" class="adm-num">Count</th><th scope="col">Detail</th></tr></thead>
              <tbody>
                <tr v-for="c in q.index_health.checks" :key="c.id" :data-test="`check-${c.id}`">
                  <td>{{ c.title }}</td>
                  <td><span class="adm-tag" :class="`adm-tag-${checkTone(c.status)}`">{{ c.status }}</span></td>
                  <td class="adm-num">{{ fmtNumber(c.count) }}</td>
                  <td class="adm-muted">{{ detail(c) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </StateBlock>
      </section>
    </template>
  </StateBlock>
</template>

<script setup>
import { computed, onMounted, watch } from 'vue'
import StatCard from '@/features/admin/components/StatCard.vue'
import StateBlock from '@/features/admin/components/StateBlock.vue'
import { adminApi } from '@/api/admin'
import { useAsyncData } from '@/composables/useAsyncData'
import { fmtNumber } from '@/utils/adminFormat'
import { fmtRate } from '@/utils/diagFormat'

const props = defineProps({ params: { type: Object, required: true } })
const state = useAsyncData((p) => adminApi.diagQuality(p))
const q = computed(() => state.data.value)
const bannerTone = computed(() => ({ pass: 'ok', warn: 'warn', fail: 'bad' }[q.value?.index_health?.status] || 'warn'))

const checkTone = (s) => ({ pass: 'good', warn: 'warn', fail: 'bad' }[s] || 'neutral')
function detail(c) {
  if (c.reason) return c.reason
  if (c.top_error_classes?.length) return c.top_error_classes.map((e) => `${e.class} (${e.count})`).join('; ')
  if (c.sample_document_ids?.length) return `e.g. ${c.sample_document_ids.slice(0, 3).join(', ')}`
  return c.note || ''
}

function load() { state.run(props.params) }
watch(() => props.params, load)
onMounted(load)
</script>
