<template>
  <div>
    <div class="adm-head">
      <div>
        <h1 class="adm-title">Pipeline diagnostics</h1>
        <p class="adm-sub">
          Stage-level telemetry for every traced request: where time goes, which stages degraded or failed, and what changed against a baseline.
          Findings are hypotheses to check, never verified root causes.
        </p>
      </div>
      <div class="adm-toolbar">
        <label class="adm-label" for="dg-coll">Knowledge base</label>
        <select id="dg-coll" v-model="collectionId" class="adm-select" data-test="collection-filter">
          <option value="">All you can administer</option>
          <option v-for="c in collections" :key="c.id" :value="c.id">{{ c.name }}</option>
        </select>
        <select v-model.number="hours" class="adm-select" aria-label="Time window" data-test="window">
          <option :value="1">1 hour</option><option :value="24">24 hours</option><option :value="168">7 days</option>
          <option :value="720">30 days</option>
        </select>
        <button type="button" class="adm-btn" @click="refresh">Refresh</button>
      </div>
    </div>

    <div class="adm-tabs" role="tablist" aria-label="Diagnostic sections">
      <button
        v-for="t in tabs" :id="`dgtab-${t.id}`" :key="t.id" type="button" role="tab" class="adm-tab"
        :aria-selected="tab === t.id" :aria-controls="`dgpanel-${t.id}`" :data-test="`tab-${t.id}`" @click="tab = t.id"
      >{{ t.label }}</button>
    </div>

    <div :id="`dgpanel-${tab}`" role="tabpanel" :aria-labelledby="`dgtab-${tab}`">
      <DiagHealth v-if="tab === 'health'" :key="`h${nonce}`" :params="params" />
      <DiagStages v-else-if="tab === 'stages'" :key="`s${nonce}`" :params="params" />
      <DiagFindings v-else-if="tab === 'findings'" :key="`f${nonce}`" :params="params" />
      <DiagTraces v-else-if="tab === 'traces'" :key="`t${nonce}`" :params="params" />
      <DiagQuality v-else-if="tab === 'quality'" :key="`q${nonce}`" :params="params" />
      <DiagModelCalls v-else-if="tab === 'calls'" :key="`m${nonce}`" :params="params" />
      <DiagCaches v-else-if="tab === 'caches'" :key="`c${nonce}`" :params="params" />
      <DiagBenchmarks v-else-if="tab === 'benchmarks' && can('view_benchmarks')" :key="`b${nonce}`" />
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import DiagBenchmarks from '@/features/admin/diagnostics/DiagBenchmarks.vue'
import DiagCaches from '@/features/admin/diagnostics/DiagCaches.vue'
import DiagFindings from '@/features/admin/diagnostics/DiagFindings.vue'
import DiagHealth from '@/features/admin/diagnostics/DiagHealth.vue'
import DiagModelCalls from '@/features/admin/diagnostics/DiagModelCalls.vue'
import DiagQuality from '@/features/admin/diagnostics/DiagQuality.vue'
import DiagStages from '@/features/admin/diagnostics/DiagStages.vue'
import DiagTraces from '@/features/admin/diagnostics/DiagTraces.vue'
import { adminApi } from '@/api/admin'
import { useAdminCapsStore } from '@/stores/adminCaps'

const { can } = useAdminCapsStore()

// What each tab needs. Presentation only: every endpoint re-checks on the server, and a tenant admin's
// requests are confined to their own tenant there whatever this page asks for.
const ALL_TABS = [
  { id: 'health', label: 'Pipeline health' },
  { id: 'stages', label: 'Stage latency' },
  { id: 'findings', label: 'Findings & alerts' },
  { id: 'traces', label: 'Errors & traces' },
  { id: 'quality', label: 'Quality' },
  { id: 'calls', label: 'Model calls' },
  { id: 'caches', label: 'Caches' },
  { id: 'benchmarks', label: 'Benchmarks', needs: 'view_benchmarks' },
]
const tabs = computed(() => ALL_TABS.filter((t) => !t.needs || can(t.needs)))
const tab = ref('health')
const hours = ref(168)
const collectionId = ref('')
const collections = ref([])
const nonce = ref(0)

// A fresh object per change so child components re-fetch exactly once per filter change.
const params = computed(() => {
  const p = { hours: hours.value }
  if (collectionId.value) p.collection_id = collectionId.value
  return p
})
function refresh() { nonce.value += 1 }

onMounted(async () => {
  try { collections.value = (await adminApi.documents({ limit: 1 })).collections || [] } catch { /* the filter is optional */ }
})
</script>
