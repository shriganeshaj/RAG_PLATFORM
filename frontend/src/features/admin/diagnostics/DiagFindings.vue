<template>
  <div>
    <div class="adm-toolbar" style="margin-bottom: var(--space-3)">
      <label class="adm-label" for="diag-baseline">Compare against</label>
      <select id="diag-baseline" v-model="baseline" class="adm-select" @change="load">
        <option value="auto">Pinned baseline, else previous window</option>
        <option value="prior">Previous window</option>
        <option value="pinned">Pinned baseline only</option>
        <option value="none">No baseline (anomalies only)</option>
      </select>
      <button type="button" class="adm-btn" :disabled="busy" data-test="evaluate-alerts" @click="evaluate">Evaluate &amp; record alerts</button>
      <button type="button" class="adm-btn" :disabled="busy" data-test="pin-baseline" @click="pin">Pin this window as baseline</button>
    </div>
    <p v-if="actionMessage" class="adm-banner" :class="actionError ? 'adm-banner-bad' : 'adm-banner-ok'" role="status">{{ actionMessage }}</p>

    <StateBlock :loading="state.loading.value" :error="state.error.value" :has-data="Boolean(d)" loading-text="Running the diagnostic rules…" @retry="load">
      <template v-if="d">
        <p class="adm-banner" data-test="baseline-info">
          Baseline used: <strong>{{ baselineLabel }}</strong>.
          {{ d.samples.traces }} traced request(s) and {{ d.samples.stage_rows }} stage record(s) in the window.
        </p>
        <p class="adm-help">{{ d.note }}</p>

        <section v-if="alerts.length" class="adm-section" data-test="alerts">
          <h2 class="adm-section-title">Open alerts</h2>
          <div class="adm-alerts">
            <div v-for="a in alerts" :key="a.id" class="adm-alert">
              <span class="adm-alert-dot" :class="`adm-tone-${severityTone(a.severity)}`"></span>
              <span class="adm-alert-text">{{ a.title }}</span>
              <span class="adm-alert-when adm-muted">seen {{ a.occurrences }}× · since {{ fmtDate(a.first_seen) }}</span>
            </div>
          </div>
        </section>

        <StateBlock :empty="!findings.length" empty-text="No findings: nothing abnormal, and no regression against the baseline, was detected with the data available.">
          <article v-for="f in findings" :key="f.fingerprint" class="adm-card dg-finding" :data-test="`finding-${f.rule}`">
            <header class="dg-finding-head">
              <span class="adm-tag" :class="`adm-tag-${severityTone(f.severity)}`">{{ f.severity }}</span>
              <span class="adm-tag adm-tag-neutral">{{ f.kind }}</span>
              <span class="adm-tag adm-tag-neutral" title="Not a verified root cause">hypothesis</span>
              <span class="adm-tag adm-tag-neutral">confidence: {{ f.confidence.replace('_', ' ') }}</span>
              <strong class="dg-finding-title">{{ f.title }}</strong>
            </header>
            <div class="adm-grid-2">
              <div>
                <h4 class="adm-chart-title">Observed</h4>
                <dl class="adm-kv"><template v-for="(v, k) in f.evidence" :key="k"><dt>{{ stageLabel(k) }}</dt><dd>{{ show(v) }}</dd></template></dl>
              </div>
              <div v-if="f.baseline">
                <h4 class="adm-chart-title">Baseline</h4>
                <dl class="adm-kv"><template v-for="(v, k) in f.baseline" :key="k"><dt>{{ stageLabel(k) }}</dt><dd>{{ show(v) }}</dd></template></dl>
              </div>
            </div>
            <div class="adm-grid-2">
              <div><h4 class="adm-chart-title">Likely causes (to check, not conclusions)</h4><ul class="adm-help"><li v-for="c in f.likely_causes" :key="c">{{ c }}</li></ul></div>
              <div><h4 class="adm-chart-title">Recommended investigation</h4><ul class="adm-help"><li v-for="c in f.investigate" :key="c">{{ c }}</li></ul></div>
            </div>
            <footer v-if="f.trace_ids.length" class="dg-finding-foot">
              <span class="adm-muted">Affected traces:</span>
              <RouterLink v-for="t in f.trace_ids" :key="t" :to="`/admin/diagnostics/traces/${t}`" class="adm-mono dg-trace-link">{{ t }}</RouterLink>
            </footer>
          </article>
        </StateBlock>

        <section v-if="d.insufficient_data.length" class="adm-section" data-test="insufficient">
          <h2 class="adm-section-title">Not judged: not enough data</h2>
          <p class="adm-help">These comparisons were skipped rather than reported as healthy. They need more samples on both sides.</p>
          <ul class="adm-help"><li v-for="(i, n) in d.insufficient_data" :key="n"><span class="adm-mono">{{ i.check }}</span> {{ i.stage ? `· ${stageLabel(i.stage)}` : '' }} — {{ i.reason }}</li></ul>
        </section>
      </template>
    </StateBlock>
  </div>
</template>

<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { RouterLink } from 'vue-router'
import StateBlock from '@/features/admin/components/StateBlock.vue'
import { adminApi } from '@/api/admin'
import { useAsyncData } from '@/composables/useAsyncData'
import { describeError, fmtDate } from '@/utils/adminFormat'
import { severityTone, sortFindings, stageLabel } from '@/utils/diagFormat'

const props = defineProps({ params: { type: Object, required: true } })
const baseline = ref('auto')
const busy = ref(false)
const actionMessage = ref('')
const actionError = ref(false)

const state = useAsyncData((p) => adminApi.diagFindings(p))
const alertState = useAsyncData(() => adminApi.diagAlerts())
const d = computed(() => state.data.value)
const findings = computed(() => sortFindings(d.value?.findings))
const alerts = computed(() => alertState.data.value?.alerts || [])
const baselineLabel = computed(() => {
  const b = d.value?.baseline
  if (!b || b.used === 'none') return b?.reason || 'none'
  return b.used === 'pinned' ? `pinned “${b.name}”` : 'the previous window of equal length'
})

function show(v) {
  if (v === null || v === undefined) return '—'
  if (typeof v === 'object') return JSON.stringify(v)
  return String(v)
}

function load() {
  state.run({ ...props.params, baseline: baseline.value })
  alertState.run()
}

async function evaluate() {
  busy.value = true
  actionMessage.value = ''
  try {
    const r = await adminApi.diagEvaluateAlerts(props.params.hours)
    actionError.value = false
    actionMessage.value = `Alerts evaluated: ${r.created} new, ${r.updated} still firing, ${r.resolved} resolved.`
    alertState.run()
  } catch (e) {
    actionError.value = true
    actionMessage.value = describeError(e)
  } finally {
    busy.value = false
  }
}

async function pin() {
  busy.value = true
  actionMessage.value = ''
  try {
    const r = await adminApi.diagPinBaseline({ name: `window ${new Date().toISOString().slice(0, 16)}`, hours: props.params.hours })
    actionError.value = false
    actionMessage.value = `Baseline pinned from ${r.traces} request(s). Later windows are now compared against it.`
    load()
  } catch (e) {
    actionError.value = true
    actionMessage.value = describeError(e)
  } finally {
    busy.value = false
  }
}

watch(() => props.params, load)
onMounted(load)
</script>

<style scoped>
.dg-finding { margin-bottom: var(--space-4); }
.dg-finding-head { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2); margin-bottom: var(--space-3); }
.dg-finding-title { flex: 1 1 100%; }
.dg-finding-foot { display: flex; flex-wrap: wrap; gap: var(--space-3); margin-top: var(--space-3); align-items: center; }
.dg-trace-link { color: var(--color-accent); text-decoration: none; }
.dg-trace-link:hover { text-decoration: underline; }
</style>
