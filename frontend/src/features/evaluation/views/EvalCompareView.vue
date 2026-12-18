<template>
  <div class="page">
    <div class="page-header">
      <div class="page-eyebrow mono">TELEMETRY · CROSS-CHECK</div>
      <h1 class="page-title">Eval Compare</h1>
      <p class="page-sub text-muted">
        Score one query with <strong>both</strong> evaluators — our in-house LLM-judge and the
        RAGAS framework — on the same retrieved context &amp; answer, to see whether they agree.
      </p>
    </div>

    <!-- Input -->
    <div class="panel form-panel">
      <div class="form-row">
        <select v-model="collectionId" class="select">
          <option value="" disabled>Select collection…</option>
          <option v-for="c in collections" :key="c.id" :value="c.id">
            {{ c.name }} ({{ c.document_count }} docs)
          </option>
        </select>
        <select v-model="documentId" class="select" :disabled="!documents.length">
          <option value="">All documents</option>
          <option v-for="d in documents" :key="d.id" :value="d.id">{{ d.filename }}</option>
        </select>
      </div>
      <textarea v-model="query" class="query-input" rows="2" placeholder="Ask a question to evaluate…"></textarea>
      <textarea v-model="groundTruth" class="gt-input" rows="2"
        placeholder="Ground-truth answer — the correct answer to your question, in facts taken from the document. e.g. &quot;Applicants must be at least 18 years old to apply.&quot;"></textarea>
      <p class="gt-help">
        <strong>Required for Context Precision/Recall.</strong> Write the <em>correct answer</em> to your question
        using facts that actually appear in the document — not the question, not the whole document.
        RAGAS scores these two metrics by checking the retrieved chunks against this reference, so a wrong or
        unrelated ground truth will (correctly) score <strong>0%</strong>.
      </p>
      <div class="form-actions">
        <button class="run-btn" :disabled="!canRun || loading" @click="run">
          <span v-if="loading" class="spinner"></span>
          <span v-else>Compare evaluators</span>
        </button>
        <span v-if="loading" class="hint">Running retrieval → generation → both evaluators… this makes many LLM calls, please wait.</span>
      </div>
      <div v-if="error" class="error-banner">{{ error }}</div>
    </div>

    <!-- Results -->
    <template v-if="result">
      <div v-if="!result.ragas_available" class="warn-banner">
        ⚠️ {{ result.note || 'RAGAS is not installed — showing in-house metrics only.' }}
      </div>

      <div v-if="result.ragas_available && comparableRows.length" class="panel summary-panel" :class="allAgree ? 'ok' : 'warn'">
        <span class="summary-big">{{ agreeCount }}/{{ comparableRows.length }}</span>
        <span class="summary-text">
          <strong>comparable</strong> metrics agree (within ±0.15).
          {{ allAgree ? 'The two evaluators are consistent where they can both be measured.' : 'Divergences flagged below — that metric is worth inspecting by hand.' }}
        </span>
      </div>

      <div v-if="result.ragas_available && comparableRows.length < result.rows.length" class="panel gt-hint">
        {{ result.rows.length - comparableRows.length }} metric(s) can’t be compared without a
        <strong>ground-truth answer</strong>. RAGAS computes Context Precision/Recall against a reference —
        add one above to compare all four.
      </div>

      <div v-if="result.latency" class="panel latency-panel">
        <div class="panel-header">
          <div class="panel-title">Latency breakdown</div>
        </div>
        <div class="latency-grid">
          <div class="lat-cell">
            <span class="lat-label">Retrieval</span>
            <span class="lat-val mono">{{ ms(result.latency.retrieval_ms) }}</span>
          </div>
          <div class="lat-cell">
            <span class="lat-label">Generation</span>
            <span class="lat-val mono">{{ ms(result.latency.generation_ms) }}</span>
          </div>
          <div class="lat-cell">
            <span class="lat-label">Evaluation · In-house</span>
            <span class="lat-val mono">{{ ms(result.latency.inhouse_eval_ms) }}</span>
          </div>
          <div class="lat-cell">
            <span class="lat-label">Evaluation · RAGAS</span>
            <span class="lat-val mono">{{ result.latency.ragas_eval_ms != null ? ms(result.latency.ragas_eval_ms) : '—' }}</span>
          </div>
          <div class="lat-cell total">
            <span class="lat-label">Total</span>
            <span class="lat-val mono">{{ ms(result.latency.total_ms) }}</span>
          </div>
        </div>
      </div>

      <div class="panel table-panel">
        <table class="cmp-table">
          <thead>
            <tr>
              <th>Metric</th>
              <th class="num">In-house</th>
              <th class="num">RAGAS</th>
              <th class="num">Δ (ragas − ours)</th>
              <th class="num">Agreement</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="r in result.rows" :key="r.metric" :class="{ diverge: r.agree === false, muted: !r.comparable }">
              <td>{{ label(r.metric) }}</td>
              <td class="num mono">{{ pct(r.inhouse) }}</td>
              <td class="num mono">{{ r.ragas != null ? pct(r.ragas) : '—' }}</td>
              <td class="num mono" :class="deltaClass(r.delta)">{{ r.delta != null ? signed(r.delta) : '—' }}</td>
              <td class="num">
                <span v-if="r.agree === true" class="badge-base badge-nominal">Agree</span>
                <span v-else-if="r.agree === false" class="badge-base badge-warning">Diverges</span>
                <span v-else class="badge-base badge-standby" :title="r.note || ''">N/A</span>
              </td>
            </tr>
          </tbody>
        </table>
        <ul v-if="notedRows.length" class="row-notes">
          <li v-for="r in notedRows" :key="r.metric"><strong>{{ label(r.metric) }}:</strong> {{ r.note }}</li>
        </ul>
      </div>

      <div v-if="retrievalZero" class="panel interp-callout">
        <div class="interp-title">RAGAS scored retrieval near 0% against your ground truth</div>
        <p>This is a <strong>real</strong> score, not a fallback. It means the retrieved chunks don’t support the
        ground-truth answer you entered. Check, in this order:</p>
        <ol>
          <li><strong>Is the ground truth right?</strong> It must be the correct answer <em>using facts that appear in
            this document</em>. If it’s unrelated or paraphrased away from the source wording, RAGAS correctly scores 0.</li>
          <li><strong>If the ground truth is correct, your retriever missed.</strong> The chunks needed to answer weren’t
            fetched — a genuine recall problem. Try rephrasing the query, raising <code>top_k</code>, or re-indexing.</li>
        </ol>
      </div>

      <div class="panel answer-panel">
        <div class="section-label">Answer evaluated</div>
        <div class="markdown" v-html="renderMarkdown(result.answer)"></div>
      </div>
    </template>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, watch } from 'vue'
import { marked } from 'marked'
import DOMPurify from 'dompurify'
import api from '@/api/client'

marked.setOptions({ gfm: true, breaks: true })
function renderMarkdown(t) { return t ? DOMPurify.sanitize(marked.parse(t)) : '' }

const collections = ref([])
const documents = ref([])
const collectionId = ref('')
const documentId = ref('')
const query = ref('')
const groundTruth = ref('')
const loading = ref(false)
const error = ref('')
const result = ref(null)

const LABELS = {
  context_precision: 'Context Precision',
  context_recall: 'Context Recall',
  faithfulness: 'Faithfulness',
  answer_relevance: 'Answer Relevance',
}
function label(k) { return LABELS[k] || k }
function pct(v) { return v != null ? (v * 100).toFixed(1) + '%' : '—' }
function ms(v) {
  if (v == null) return '—'
  return v >= 1000 ? (v / 1000).toFixed(2) + ' s' : Math.round(v) + ' ms'
}
function signed(v) { return (v > 0 ? '+' : '') + (v * 100).toFixed(1) + '%' }
function deltaClass(v) { return v == null ? '' : Math.abs(v) > 0.15 ? 'delta-big' : 'delta-ok' }

const canRun = computed(() => query.value.trim() && collectionId.value)
// Only rows where BOTH evaluators produced a real, like-for-like number count
// toward agreement. Non-comparable rows (e.g. no ground truth) are excluded so
// a missing RAGAS value never masquerades as a divergence.
const comparableRows = computed(() => result.value ? result.value.rows.filter(r => r.comparable) : [])
const agreeCount = computed(() => comparableRows.value.filter(r => r.agree === true).length)
const allAgree = computed(() => comparableRows.value.length > 0 && comparableRows.value.every(r => r.agree === true))
const notedRows = computed(() => result.value ? result.value.rows.filter(r => r.note) : [])
// Both retrieval metrics were actually computed (ground truth present) yet came
// back near zero — flag it and explain the two possible causes.
const retrievalZero = computed(() => {
  if (!result.value) return false
  const rows = result.value.rows.filter(r => ['context_precision', 'context_recall'].includes(r.metric))
  return rows.length === 2 && rows.every(r => r.comparable && r.ragas != null && r.ragas <= 0.1)
})

async function loadCollections() {
  collections.value = await api.listCollections()
  if (collections.value.length && !collectionId.value) collectionId.value = collections.value[0].id
}
async function loadDocuments() {
  documents.value = []
  documentId.value = ''
  if (!collectionId.value) return
  try {
    const docs = await api.listDocuments(collectionId.value)
    documents.value = docs.filter(d => d.status === 'ready')
  } catch (e) { /* ignore */ }
}
watch(collectionId, loadDocuments)

async function run() {
  if (!canRun.value) return
  loading.value = true
  error.value = ''
  result.value = null
  try {
    result.value = await api.evaluateCompare({
      query: query.value.trim(),
      collection_id: collectionId.value,
      document_id: documentId.value || null,
      ground_truth: groundTruth.value.trim() || null,
    })
  } catch (e) {
    error.value = e.response?.data?.detail || 'Comparison failed. Check the backend.'
  } finally {
    loading.value = false
  }
}

onMounted(async () => { await loadCollections(); await loadDocuments() })
</script>

<style scoped>
.page { padding: var(--space-7); max-width: 1000px; }
.page-header { margin-bottom: var(--space-5); }
.page-eyebrow { font-size: 10px; font-weight: 600; letter-spacing: 0.14em; color: var(--color-text-faint); margin-bottom: 6px; }
.page-title { font-size: 18px; font-weight: 600; line-height: 1.2; margin: 0 0 var(--space-1); }
.page-sub { font-size: 13px; margin: 0; max-width: 640px; line-height: 1.6; }

.form-panel { padding: var(--space-4); margin-bottom: var(--space-4); display: flex; flex-direction: column; gap: var(--space-3); }
.form-row { display: flex; gap: var(--space-3); }
.select {
  background: var(--color-surface); border: 1px solid var(--color-border); color: var(--color-text);
  padding: 7px var(--space-3); border-radius: var(--radius-sm); font-size: 12.5px; flex: 1;
}
.query-input, .gt-input {
  background: var(--color-surface); border: 1px solid var(--color-border); color: var(--color-text);
  padding: 10px var(--space-3); border-radius: var(--radius-sm); font-family: var(--font-body); font-size: 14px; resize: vertical;
}
.query-input:focus, .gt-input:focus, .select:focus { outline: none; border-color: var(--color-accent); }
.form-actions { display: flex; align-items: center; gap: var(--space-3); }
.run-btn {
  background: var(--gradient-accent); box-shadow: var(--shadow-accent); color: var(--color-accent-contrast); border: none;
  padding: 10px 18px; border-radius: var(--radius-md); font-size: 13px; font-weight: 600;
  cursor: pointer;
  display: inline-flex; align-items: center; gap: 8px; min-width: 190px; justify-content: center;
}
.run-btn:disabled { opacity: 0.4; cursor: not-allowed; }
.hint { font-size: 12px; color: var(--color-text-faint); }
.spinner { width: 14px; height: 14px; border: 2px solid rgba(4,18,28,0.3); border-top-color: currentColor; border-radius: 50%; animation: spin 0.7s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }

.error-banner {
  padding: var(--space-3) var(--space-4); border: 1px solid var(--color-block-line);
  border-left: 4px solid var(--color-block); background: var(--color-block-dim);
  color: var(--color-block); border-radius: var(--radius-md); font-size: 13px; font-weight: 500;
}
.warn-banner {
  padding: var(--space-3) var(--space-4); border: 1px solid var(--color-warn-line);
  border-left: 4px solid var(--color-warn); background: var(--color-warn-dim);
  color: var(--color-warn); border-radius: var(--radius-md); font-size: 13px; font-weight: 500;
  margin-bottom: var(--space-4);
}

.summary-panel { padding: var(--space-3) var(--space-4); margin-bottom: var(--space-4); display: flex; align-items: center; gap: var(--space-4); }
.summary-panel.ok { border-left: 4px solid var(--color-allow); }
.summary-panel.warn { border-left: 4px solid var(--color-warn); }
.summary-big { font-family: var(--font-mono); font-size: 24px; font-weight: 700; line-height: 1; font-feature-settings: 'tnum' 1; }
.summary-panel.ok .summary-big { color: var(--color-allow); }
.summary-panel.warn .summary-big { color: var(--color-warn); }
.summary-text { font-size: 13px; color: var(--color-text-muted); }

/* Telemetry strip — one tile per phase, monospace bold neutral values. */
.latency-panel { padding: var(--space-4); margin-bottom: var(--space-4); }
.latency-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: var(--space-2); }
.lat-cell {
  display: flex; flex-direction: column; gap: var(--space-2);
  padding: var(--space-3); border: 1px solid var(--color-border);
  border-radius: var(--radius-md); background: var(--color-surface);
}
.lat-cell.total { border-color: var(--color-accent-border); background: var(--color-accent-weak); }
.lat-label { font-size: 10px; letter-spacing: 0.08em; text-transform: uppercase; color: var(--color-text-muted); font-weight: 600; }
.lat-val { font-size: 20px; font-weight: 700; line-height: 1; color: var(--color-data); font-feature-settings: 'tnum' 1; }
.lat-cell.total .lat-val { color: var(--color-accent); }

.table-panel { padding: var(--space-4); margin-bottom: var(--space-4); }
.cmp-table { width: 100%; border-collapse: collapse; font-size: 13px; }
.cmp-table th { text-align: left; font-size: 10px; letter-spacing: 0.08em; text-transform: uppercase; color: var(--color-text-muted); font-weight: 600; padding: 0 var(--space-3) var(--space-2); border-bottom: 1px solid var(--color-border); }
.cmp-table th.num, .cmp-table td.num { text-align: right; }
.cmp-table td { padding: var(--space-2) var(--space-3); border-bottom: 1px solid var(--color-border-subtle); color: var(--color-text); }
.cmp-table td.mono { font-weight: 600; color: var(--color-data); font-feature-settings: 'tnum' 1; }
.cmp-table tbody tr:last-child td { border-bottom: none; }
.cmp-table tr.diverge { background: var(--color-warn-dim); }
.cmp-table tr.muted td { color: var(--color-text-faint); }
.cmp-table tr.muted td.mono { color: var(--color-text-faint); }

.gt-hint {
  padding: var(--space-3) var(--space-4); margin-bottom: var(--space-4);
  font-size: 12.5px; color: var(--color-text-muted); line-height: 1.5;
  border-left: 4px solid var(--color-accent);
}
.row-notes {
  margin: var(--space-4) 0 0; padding: var(--space-3) 0 0;
  border-top: 1px solid var(--color-border); list-style: none;
  font-size: 12px; color: var(--color-text-muted); line-height: 1.6;
}
.row-notes li { margin-bottom: 2px; }

.gt-help { font-size: 12px; color: var(--color-text-muted); line-height: 1.55; margin: -4px 0 0; }
.gt-help em { font-style: italic; }

.interp-callout {
  padding: var(--space-4); margin-bottom: var(--space-4);
  border-left: 4px solid var(--color-warn); font-size: 13px; line-height: 1.6;
}
.interp-title { font-weight: 700; color: var(--color-warn); margin-bottom: var(--space-2); letter-spacing: 0.02em; }
.interp-callout p { margin: 0 0 var(--space-3); color: var(--color-text-muted); }
.interp-callout ol { margin: 0; padding-left: 1.3em; color: var(--color-text); }
.interp-callout li { margin-bottom: var(--space-2); }
.interp-callout code { font-family: var(--font-mono, monospace); font-size: 12px; background: var(--color-surface-raised); padding: 1px 4px; border-radius: 3px; }
/* Delta carries its own signal, so it must win over the generic neutral
   readout color applied to .cmp-table td.mono. */
.cmp-table td.delta-ok { color: var(--color-text-muted); }
.cmp-table td.delta-big { color: var(--color-warn); font-weight: 700; }

.answer-panel { padding: var(--space-4); }
.section-label { font-size: 10px; font-weight: 600; letter-spacing: 0.1em; text-transform: uppercase; color: var(--color-text-muted); margin-bottom: var(--space-3); padding-bottom: var(--space-2); border-bottom: 1px solid var(--color-border-subtle); }
.markdown :deep(p) { margin: 0 0 0.6em; }
.markdown :deep(strong) { font-weight: 600; }
.markdown :deep(ul), .markdown :deep(ol) { margin: 0 0 0.6em; padding-left: 1.4em; }
</style>
