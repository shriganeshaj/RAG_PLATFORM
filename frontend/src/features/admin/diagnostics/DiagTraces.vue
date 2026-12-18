<template>
  <div>
    <div class="adm-filters">
      <label class="adm-label" for="dg-status">Status</label>
      <select id="dg-status" v-model="status" class="adm-select" @change="reset">
        <option value="">Any</option><option value="failed">Failed</option><option value="degraded">Degraded</option>
        <option value="cancelled">Cancelled</option><option value="success">Success</option>
      </select>
      <label class="adm-label" for="dg-stage">Failing stage</label>
      <select id="dg-stage" v-model="stage" class="adm-select" @change="reset">
        <option value="">Any</option>
        <option v-for="s in STAGES" :key="s" :value="s">{{ stageLabel(s) }}</option>
      </select>
    </div>
    <StateBlock
      :loading="state.loading.value" :error="state.error.value" :has-data="Boolean(d)"
      :empty="Boolean(d) && !d.traces.length" empty-text="No traces match these filters." @retry="load"
    >
      <template v-if="d">
        <div class="adm-table-wrap">
          <table class="adm-table" data-test="trace-table">
            <thead><tr><th scope="col">When</th><th scope="col">Trace</th><th scope="col">Status</th><th scope="col">Outcome</th><th scope="col">Failed / degraded stages</th><th scope="col">Fallback</th><th scope="col" class="adm-num">Pipeline</th><th scope="col" class="adm-num">Request</th><th scope="col"></th></tr></thead>
            <tbody>
              <tr v-for="t in d.traces" :key="t.trace_id">
                <td class="adm-muted">{{ fmtDate(t.started_at) }}</td>
                <td class="adm-mono">{{ t.trace_id }}</td>
                <td><span class="adm-tag" :class="`adm-tag-${statusTone(t.status)}`">{{ t.status }}</span></td>
                <td>{{ t.outcome.replace('_', ' ') }}</td>
                <td>{{ stagesOf(t) }}</td>
                <td class="adm-mono adm-clip" :title="t.fallbacks.join(', ')">{{ t.fallbacks.join(', ') || '—' }}</td>
                <td class="adm-num">{{ fmtMs(t.pipeline_ms) }}</td><td class="adm-num">{{ fmtMs(t.request_ms) }}</td>
                <td><RouterLink class="adm-btn adm-btn-sm" :to="`/admin/diagnostics/traces/${t.trace_id}`" :data-test="`open-${t.trace_id}`">Inspect</RouterLink></td>
              </tr>
            </tbody>
          </table>
        </div>
        <PaginationBar :total="d.total" :limit="d.limit" :offset="d.offset" @update:offset="page" />
      </template>
    </StateBlock>
  </div>
</template>

<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import PaginationBar from '@/features/admin/components/PaginationBar.vue'
import StateBlock from '@/features/admin/components/StateBlock.vue'
import { adminApi } from '@/api/admin'
import { useAsyncData } from '@/composables/useAsyncData'
import { fmtDate, fmtMs } from '@/utils/adminFormat'
import { stageLabel, statusTone } from '@/utils/diagFormat'

const props = defineProps({ params: { type: Object, required: true } })
const STAGES = ['query_validation', 'query_rewriting', 'embedding', 'dense_retrieval', 'sparse_retrieval', 'exact_retrieval', 'hybrid_fusion',
  'retrieval', 'reranking', 'candidate_filtering', 'context_construction', 'compression', 'generation', 'claim_verification',
  'citation_validation', 'evaluation']
const status = ref('')
const stage = ref('')
const offset = ref(0)
const limit = 25

const state = useAsyncData((p) => adminApi.diagTraces(p))
const d = computed(() => state.data.value)

function stagesOf(t) {
  const names = [...(t.failed_stage ? [t.failed_stage] : []), ...t.degraded_stages.filter((s) => s !== t.failed_stage)]
  return names.length ? names.map(stageLabel).join(', ') : '—'
}
function load() {
  const p = { ...props.params, limit, offset: offset.value }
  if (status.value) p.status = status.value
  if (stage.value) p.stage = stage.value
  state.run(p)
}
function reset() { offset.value = 0; load() }
function page(next) { offset.value = next; load() }
watch(() => props.params, reset)
onMounted(load)
</script>
