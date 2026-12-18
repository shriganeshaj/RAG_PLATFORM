<template>
  <div>
    <StateBlock
      :loading="list.loading.value" :error="list.error.value" :has-data="Boolean(list.data.value)"
      :unavailable="list.data.value && !list.data.value.available ? list.data.value.reason : ''" loading-text="Loading benchmark reports…" @retry="list.run()"
    >
      <template v-if="list.data.value?.available">
        <div class="adm-filters">
          <label class="adm-label" for="bm-cur">Run</label>
          <select id="bm-cur" v-model="current" class="adm-select"><option v-for="r in reports" :key="r.name" :value="r.name">{{ r.label }} ({{ r.questions }} q)</option></select>
          <label class="adm-label" for="bm-base">Compare with</label>
          <select id="bm-base" v-model="baseline" class="adm-select"><option value="">— none —</option><option v-for="r in reports" :key="r.name" :value="r.name">{{ r.label }}</option></select>
          <button type="button" class="adm-btn adm-btn-primary" :disabled="!current" data-test="run-diagnosis" @click="run">Diagnose</button>
        </div>

        <StateBlock :loading="diag.loading.value" :error="diag.error.value" :has-data="Boolean(dg)" @retry="run">
          <template v-if="dg">
            <p class="adm-help" data-test="basis-note">{{ dg.basis_note }}</p>
            <h2 class="adm-section-title">Gold evidence funnel</h2>
            <div class="adm-grid">
              <StatCard v-for="f in dg.funnel" :key="f.stage" :label="stageLabel(f.stage)" :value="fmtScore(f.value)"
                :note="f.change_vs_previous == null ? '' : `${f.change_vs_previous >= 0 ? '+' : ''}${f.change_vs_previous.toFixed(3)} vs previous`"
                :tone="f.change_vs_previous < -0.001 ? 'warn' : ''" />
            </div>

            <h2 class="adm-section-title" style="margin-top: var(--space-5)">Failure classes (gold labels only)</h2>
            <StateBlock :empty="!failureRows.length" empty-text="No failures: every labelled question was answered correctly.">
              <div class="adm-table-wrap">
                <table class="adm-table" data-test="failure-classes">
                  <thead><tr><th scope="col">First stage that explains it</th><th scope="col">Class</th><th scope="col" class="adm-num">Questions</th><th scope="col">Examples</th></tr></thead>
                  <tbody>
                    <tr v-for="[name, f] in failureRows" :key="name">
                      <td>{{ f.stage ? stageLabel(f.stage) : '—' }}</td><td>{{ f.title }}</td><td class="adm-num">{{ f.count }}</td>
                      <td class="adm-mono">
                        <template v-for="e in f.examples" :key="e.id">
                          <RouterLink v-if="e.trace_id" :to="`/admin/diagnostics/traces/${e.trace_id}`" class="dg-link">{{ e.id }}</RouterLink><span v-else>{{ e.id }}</span>{{ ' ' }}
                        </template>
                      </td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </StateBlock>

            <div class="adm-grid-2" style="margin-top: var(--space-5)">
              <section class="adm-card" data-test="gold">
                <h3 class="adm-section-title">Gold-label metrics</h3>
                <dl class="adm-kv"><template v-for="(v, k) in dg.gold" :key="k"><dt>{{ stageLabel(k) }}</dt><dd>{{ fmtScore(v) }}</dd></template></dl>
              </section>
              <section class="adm-card" data-test="judge">
                <h3 class="adm-section-title">LLM-judge scores <span class="adm-tag adm-tag-neutral">opinion, not gold</span></h3>
                <p class="adm-help">{{ dg.judge.note }}</p>
                <dl class="adm-kv"><template v-for="k in judgeKeys" :key="k"><dt>{{ stageLabel(k) }}</dt><dd>{{ fmtScore(dg.judge[k]) }}</dd></template></dl>
                <p class="adm-muted">Judge ≥ 0.9 faithful but wrong by gold: <strong>{{ dg.judge_vs_gold['judge_faithfulness_ge_0.9_but_gold_wrong'] }}</strong> answer(s).</p>
              </section>
            </div>
            <p v-if="dg.gold_problems" class="adm-banner adm-banner-warn">{{ dg.gold_problems }} question(s) have no gold evidence in the index; they are excluded from retrieval metrics (a labelling or ingestion problem, not a pipeline miss).</p>
            <p v-if="dg.evaluation_failures.count" class="adm-banner adm-banner-warn">The evaluator failed on {{ dg.evaluation_failures.count }} question(s).</p>
          </template>
        </StateBlock>

        <StateBlock :loading="cmp.loading.value" :error="cmp.error.value" :has-data="Boolean(cp)">
          <section v-if="cp" class="adm-section" style="margin-top: var(--space-5)" data-test="comparison">
            <h2 class="adm-section-title">Comparison: {{ cp.current.label }} vs {{ cp.baseline.label }}</h2>
            <p class="adm-banner" :class="verdictClass" data-test="verdict">
              {{ verdictText }}
            </p>
            <ul v-if="cp.notes.length" class="adm-help"><li v-for="n in cp.notes" :key="n">{{ n }}</li></ul>
            <div v-if="cp.gold.length" class="adm-table-wrap">
              <table class="adm-table">
                <thead><tr><th scope="col">Gold metric</th><th scope="col">Stage</th><th scope="col" class="adm-num">Baseline</th><th scope="col" class="adm-num">Current</th><th scope="col" class="adm-num">Δ</th><th scope="col" class="adm-num">95% CI</th><th scope="col">Verdict</th></tr></thead>
                <tbody>
                  <tr v-for="g in cp.gold" :key="g.metric">
                    <td class="adm-mono">{{ g.metric }}</td><td>{{ stageLabel(g.stage) }}</td><td class="adm-num">{{ fmtScore(g.baseline) }}</td><td class="adm-num">{{ fmtScore(g.current) }}</td>
                    <td class="adm-num">{{ g.delta > 0 ? '+' : '' }}{{ g.delta.toFixed(3) }}</td><td class="adm-num">[{{ g.ci[0].toFixed(3) }}, {{ g.ci[1].toFixed(3) }}]</td>
                    <td><span class="adm-tag" :class="`adm-tag-${g.verdict === 'regression' ? 'bad' : g.verdict === 'improvement' ? 'good' : 'neutral'}`">{{ g.verdict.replace(/_/g, ' ') }}</span></td>
                  </tr>
                </tbody>
              </table>
            </div>
            <div v-if="latencyRegressions.length" class="adm-table-wrap" style="margin-top: var(--space-3)">
              <table class="adm-table">
                <thead><tr><th scope="col">Latency metric</th><th scope="col">Stage</th><th scope="col" class="adm-num">Baseline p95</th><th scope="col" class="adm-num">Current p95</th><th scope="col" class="adm-num">Ratio</th></tr></thead>
                <tbody><tr v-for="l in latencyRegressions" :key="l.key"><td class="adm-mono">{{ l.key }}</td><td>{{ stageLabel(l.stage) }}</td><td class="adm-num">{{ fmtMs(l.baseline_p95) }}</td><td class="adm-num">{{ fmtMs(l.current_p95) }}</td><td class="adm-num">{{ fmtRatio(l.ratio_p95) }}</td></tr></tbody>
              </table>
            </div>
            <p v-if="Object.keys(cp.versions_changed).length" class="adm-muted">Versions that differ between the runs: <span class="adm-mono">{{ Object.keys(cp.versions_changed).join(', ') }}</span></p>
          </section>
        </StateBlock>

        <section class="adm-section" style="margin-top: var(--space-5)" data-test="strategies">
          <h2 class="adm-section-title">Dense, BM25 and hybrid retrieval</h2>
          <StateBlock :loading="strat.loading.value" :error="strat.error.value" :has-data="Boolean(strat.data.value)" :unavailable="strat.data.value && !strat.data.value.available ? strat.data.value.reason : ''">
            <div v-if="strat.data.value?.available" class="adm-table-wrap">
              <table class="adm-table">
                <thead><tr><th scope="col">Strategy</th><th scope="col" class="adm-num">hit@{{ strat.data.value.k }}</th><th scope="col" class="adm-num">recall@{{ strat.data.value.k }}</th><th scope="col" class="adm-num">MRR</th><th scope="col" class="adm-num">nDCG</th><th scope="col" class="adm-num">p95</th></tr></thead>
                <tbody><tr v-for="(s, name) in strat.data.value.strategies" :key="name"><td>{{ name }}</td><td class="adm-num">{{ fmtScore(s.hit_rate) }}</td><td class="adm-num">{{ fmtScore(s.recall) }}</td><td class="adm-num">{{ fmtScore(s.mrr) }}</td><td class="adm-num">{{ fmtScore(s.ndcg) }}</td><td class="adm-num">{{ fmtMs(s.latency_p95_ms) }}</td></tr></tbody>
              </table>
              <p v-for="f in strat.data.value.findings" :key="f.rule" class="adm-banner adm-banner-warn">{{ f.title }} <span class="adm-tag adm-tag-neutral">hypothesis · confidence {{ f.confidence }}</span></p>
            </div>
          </StateBlock>
        </section>
      </template>
    </StateBlock>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'
import StatCard from '@/features/admin/components/StatCard.vue'
import StateBlock from '@/features/admin/components/StateBlock.vue'
import { adminApi } from '@/api/admin'
import { useAsyncData } from '@/composables/useAsyncData'
import { fmtMs, fmtScore } from '@/utils/adminFormat'
import { fmtRatio, stageLabel } from '@/utils/diagFormat'

const list = useAsyncData(() => adminApi.diagBenchmarks())
const diag = useAsyncData((name) => adminApi.diagDiagnoseBenchmark(name))
const cmp = useAsyncData((a, b) => adminApi.diagCompareBenchmarks(a, b))
const strat = useAsyncData(() => adminApi.diagStrategies('5'))
const current = ref('')
const baseline = ref('')

const reports = computed(() => list.data.value?.reports || [])
const dg = computed(() => diag.data.value)
const cp = computed(() => cmp.data.value)
const judgeKeys = ['judge_faithfulness', 'judge_answer_relevance', 'judge_context_precision', 'judge_context_recall']
const failureRows = computed(() => Object.entries(dg.value?.failure_classes || {}))
const latencyRegressions = computed(() => (cp.value?.latency || []).filter((l) => l.verdict === 'regression'))
const verdictClass = computed(() => ({
  regression: 'adm-banner-bad', latency_changed: 'adm-banner-warn', insufficient_data: 'adm-banner-warn',
}[cp.value?.verdict] || 'adm-banner-ok'))
const verdictText = computed(() => {
  const v = cp.value?.verdict
  if (v === 'regression') return `Regression detected in ${cp.value.findings.length} check(s).`
  if (v === 'latency_changed') return 'Answers did not change on the gold labels, but stage latency did. Shared endpoints vary between runs: re-run before treating this as a pipeline regression.'
  if (v === 'insufficient_data') return cp.value.reason
  return 'No regression detected across the paired questions.'
})

async function run() {
  if (!current.value) return
  await diag.run(current.value)
  if (baseline.value) await cmp.run(current.value, baseline.value)
}

onMounted(async () => {
  strat.run()
  await list.run()
  if (reports.value.length) {
    current.value = reports.value[0].name
    baseline.value = reports.value[1]?.name || ''
  }
})
</script>

<style scoped>
.dg-link { color: var(--color-accent); text-decoration: none; }
.dg-link:hover { text-decoration: underline; }
</style>
