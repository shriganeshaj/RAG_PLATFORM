<template>
  <section v-if="available" class="gr" aria-label="Safety guardrails" data-test="guardrails-panel">
    <header class="gr-head">
      <div>
        <div class="gr-eyebrow mono">GUARDRAILS · SAFETY</div>
        <h2 class="gr-title">Safety guardrails</h2>
        <p class="gr-sub">Checks on what goes into a question, what reaches the model and what comes back out.</p>
      </div>
      <div class="gr-version">
        <span class="gr-chip" :class="masterSwitch ? 'is-on' : 'is-off'" data-test="gr-master">{{ masterSwitch ? 'Enabled' : 'Disabled by operator' }}</span>
        <span class="gr-chip mono" :title="'Policy version — stamped on every decision'" data-test="gr-version">{{ version }}</span>
      </div>
    </header>

    <p v-if="error" class="gr-error" role="alert" data-test="gr-error">{{ error }}</p>

    <!-- What the guardrails did in the window -->
    <div class="gr-tiles" data-test="gr-tiles">
      <div v-for="t in tiles" :key="t.key" class="gr-tile" :data-test="`gr-tile-${t.key}`">
        <div class="gr-tile-value mono">{{ t.value }}</div>
        <div class="gr-tile-label">{{ t.label }}</div>
      </div>
    </div>

    <div v-if="reasons.length" class="gr-reasons" data-test="gr-reasons">
      <h3 class="gr-h3">By reason · last {{ summary?.window_days || 7 }} days</h3>
      <ul>
        <li v-for="r in reasons" :key="r.code"><span>{{ reasonLabel(r.code) }}</span><span class="mono">{{ r.count }}</span></li>
      </ul>
    </div>

    <!-- Policy in force -->
    <details class="gr-policy" data-test="gr-policy">
      <summary>Policy in force ({{ policyRows.length }} settings)</summary>
      <table>
        <tbody>
          <tr v-for="row in policyRows" :key="row.key">
            <td class="mono">{{ row.key }}</td>
            <td class="mono">{{ String(row.value) }}</td>
            <td class="gr-flag">
              <span v-if="row.locked" class="gr-chip is-locked" title="Set by the operator in the environment; not changeable here.">locked</span>
              <span v-else-if="row.tenant" class="gr-chip" title="A tenant administrator may tighten this.">tenant</span>
              <span v-else class="gr-chip" title="Only the platform administrator may change this.">platform</span>
            </td>
          </tr>
        </tbody>
      </table>
    </details>

    <!-- Tighten (administrators). The server re-checks: tighten-only, tenant keys only. -->
    <form v-if="canEdit" class="gr-tighten" data-test="gr-tighten" @submit.prevent="save">
      <h3 class="gr-h3">Tighten this organisation's policy</h3>
      <p class="gr-note">You can make a setting stricter than the platform's. You cannot loosen one, and the controls marked <em>locked</em> cannot be changed here.</p>
      <div class="gr-fields">
        <label v-for="f in fields" :key="f.key" class="gr-field">
          <span>{{ f.label }}</span>
          <input v-if="f.type === 'number'" v-model.number="draft[f.key]" type="number" :min="f.min" :data-test="`gr-field-${f.key}`" />
          <select v-else-if="f.type === 'select'" v-model="draft[f.key]" :data-test="`gr-field-${f.key}`">
            <option v-for="o in f.options" :key="o" :value="o">{{ o }}</option>
          </select>
          <input v-else type="checkbox" v-model="draft[f.key]" :data-test="`gr-field-${f.key}`" />
        </label>
      </div>
      <div class="gr-actions">
        <button type="submit" class="gr-btn" :disabled="saving" data-test="gr-save">{{ saving ? 'Saving…' : 'Save stricter settings' }}</button>
        <span v-if="saved" class="gr-saved" data-test="gr-saved">Saved</span>
      </div>
    </form>

    <!-- Recent decisions -->
    <div class="gr-events">
      <h3 class="gr-h3">Recent decisions</h3>
      <p v-if="!events.length" class="gr-empty" data-test="gr-empty">No guardrail decisions recorded yet.</p>
      <table v-else data-test="gr-events">
        <thead><tr><th>When</th><th>Stage</th><th>Reason</th><th>Outcome</th><th>Policy</th><th v-if="canEdit">Review</th></tr></thead>
        <tbody>
          <tr v-for="e in events" :key="e.id" :data-test="`gr-event-${e.id}`">
            <td class="mono">{{ when(e.ts) }}</td>
            <td>{{ e.stage }}</td>
            <td>{{ reasonLabel(e.reason) }}</td>
            <td><span class="gr-chip" :class="`is-${e.effective.toLowerCase()}`">{{ outcomeLabel(e.action, e.effective) }}</span></td>
            <td class="mono">{{ e.policy_version }}</td>
            <td v-if="canEdit" class="gr-review">
              <template v-if="e.review">
                <span class="gr-chip" :data-test="`gr-reviewed-${e.id}`">{{ e.review === 'false_positive' ? 'false positive' : 'confirmed' }}</span>
              </template>
              <template v-else>
                <button type="button" class="gr-link" :data-test="`gr-fp-${e.id}`" @click="review(e, 'false_positive')">False positive</button>
                <button type="button" class="gr-link" :data-test="`gr-tp-${e.id}`" @click="review(e, 'true_positive')">Correct</button>
              </template>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import api from '@/api/client'
import { useAuthStore } from '@/stores/auth'

// Shown only to people the server lets read guardrail operations (manager and above); everyone else
// gets a 403 on load and sees nothing. Editing is shown to administrators and re-checked by the server.
const auth = useAuthStore()

const available = ref(false)
const error = ref('')
const policy = ref(null)
const summary = ref(null)
const events = ref([])
const saving = ref(false)
const saved = ref(false)
const draft = reactive({})

const version = computed(() => policy.value?.version || '')
const masterSwitch = computed(() => policy.value?.master_switch !== false)
const canEdit = computed(() => available.value && auth.isAdmin)

const REASONS = {
  injection_suspected: 'Possible prompt injection (flagged)', injection_rejected: 'Prompt injection refused',
  injection_discussion: 'Discussion of prompt injection', query_too_long: 'Question too long',
  query_too_many_tokens: 'Question too long (tokens)', query_empty_after_normalisation: 'Empty question',
  query_control_characters: 'Control characters', chunk_unauthorized: 'Passage outside your access',
  chunk_wrong_collection: 'Passage from another collection', chunk_document_gone: 'Passage of a deleted document',
  chunk_injection_quarantined: 'Instructions inside a document (left out)', chunk_injection_flagged: 'Instructions inside a document (flagged)',
  context_empty: 'No usable evidence left', secret_redacted: 'Secret removed from an answer', pii_redacted: 'Personal data removed',
  prompt_leak: 'System prompt text withheld', unsafe_markup: 'Unsafe markup removed', external_image_removed: 'External image removed',
  output_too_long: 'Answer shortened', file_content_mismatch: 'File does not match its type', file_active_content: 'File with embedded scripts',
  guard_failure: 'Guardrail failed', guard_timeout: 'Guardrail timed out', classifier_unavailable: 'Classifier unavailable',
}
const reasonLabel = (code) => REASONS[code] || String(code || '').replace(/_/g, ' ')
const outcomeLabel = (action, effective) => (action === 'ERROR' ? `Error → ${effective.toLowerCase()}` : effective.replace(/_/g, ' ').toLowerCase())
const when = (ts) => (ts ? new Date(ts).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '')

const tiles = computed(() => {
  const a = summary.value?.by_action || {}
  const fp = summary.value?.false_positive_rate_reviewed
  return [
    { key: 'refused', label: 'Refused', value: (a.REJECT || 0) },
    { key: 'abstained', label: 'Abstained', value: (a.ABSTAIN || 0) },
    { key: 'redacted', label: 'Redacted', value: (a.ALLOW_WITH_REDACTION || 0) },
    { key: 'errors', label: 'Guard errors', value: summary.value?.guard_errors ?? 0 },
    { key: 'fp', label: 'False-positive rate (reviewed)', value: fp == null ? '—' : `${Math.round(fp * 100)}%` },
  ]
})
const reasons = computed(() => Object.entries(summary.value?.by_reason || {})
  .map(([code, count]) => ({ code, count })).sort((x, y) => y.count - x.count).slice(0, 8))

const policyRows = computed(() => {
  const p = policy.value
  if (!p) return []
  return Object.entries(p.policy).map(([key, value]) => ({
    key, value, locked: (p.locked || []).includes(key), tenant: key in (p.tenant_tunable || {}),
  }))
})

// The settings a tenant may tighten, with the control that suits each.
const FIELD_DEFS = [
  { key: 'max_query_chars', label: 'Longest question (characters)', type: 'number', min: 200 },
  { key: 'max_query_tokens', label: 'Longest question (tokens)', type: 'number', min: 50 },
  { key: 'injection_action', label: 'High-confidence injection', type: 'select', options: ['flag', 'reject'] },
  { key: 'chunk_injection_action', label: 'Instructions inside documents', type: 'select', options: ['flag', 'quarantine'] },
  { key: 'stream_policy', label: 'Streaming', type: 'select', options: ['provisional', 'buffered'] },
  { key: 'redact_pii', label: 'Remove personal data not in your sources', type: 'checkbox' },
  { key: 'block_external_images', label: 'Block external images', type: 'checkbox' },
]
const fields = computed(() => FIELD_DEFS.filter((f) => f.key in (policy.value?.tenant_tunable || {})))

function fillDraft() {
  for (const f of fields.value) draft[f.key] = policy.value.policy[f.key]
}

async function load() {
  try {
    const [p, s, e] = await Promise.all([api.guardrailPolicy(), api.guardrailSummary({ days: 7 }), api.guardrailEvents({ limit: 25 })])
    policy.value = p
    summary.value = s
    events.value = e
    available.value = true
    fillDraft()
  } catch (err) {
    // 401/403: not for this person. Anything else is worth saying, but not at the cost of the page.
    const status = err?.response?.status
    if (status && status !== 401 && status !== 403) {
      available.value = true
      error.value = err?.response?.data?.detail || 'Guardrail information could not be loaded.'
    }
  }
}

async function save() {
  saving.value = true
  saved.value = false
  error.value = ''
  try {
    // Only what differs from the policy in force: nothing else is being asked to change.
    const changes = {}
    for (const f of fields.value) if (draft[f.key] !== policy.value.policy[f.key]) changes[f.key] = draft[f.key]
    const merged = { ...(policy.value.overrides?.tenant || {}), ...changes }
    await api.updateTenantGuardrailPolicy(policy.value.tenant_id, merged)
    saved.value = true
    await load()
  } catch (err) {
    error.value = err?.response?.data?.detail || 'The policy could not be saved.'
  } finally {
    saving.value = false
  }
}

async function review(event, verdict) {
  try {
    await api.reviewGuardrailEvent(event.id, verdict)
    event.review = verdict
    summary.value = await api.guardrailSummary({ days: 7 })
  } catch (err) {
    error.value = err?.response?.data?.detail || 'The review could not be saved.'
  }
}

onMounted(load)
</script>

<style scoped>
.gr { margin-top: var(--space-6); padding: var(--space-5); background: var(--color-surface); border: 1px solid var(--color-border); border-radius: var(--radius-lg); }
.gr-head { display: flex; align-items: flex-start; justify-content: space-between; gap: var(--space-4); flex-wrap: wrap; margin-bottom: var(--space-4); }
.gr-eyebrow { font-size: 10px; font-weight: 600; letter-spacing: 0.14em; color: var(--color-text-faint); margin-bottom: 6px; }
.gr-title { margin: 0 0 4px; font-size: 18px; font-weight: 700; }
.gr-sub { margin: 0; font-size: 13px; color: var(--color-text-muted); }
.gr-version { display: flex; gap: var(--space-2); align-items: center; }
.gr-chip { display: inline-flex; align-items: center; padding: 3px 9px; border-radius: var(--radius-full); font-size: 11.5px; font-weight: 600; background: var(--color-surface-sunken); color: var(--color-text-muted); border: 1px solid var(--color-border-subtle); }
.gr-chip.is-on, .gr-chip.is-allow, .gr-chip.is-allow_with_redaction { background: var(--color-allow-dim); color: var(--color-allow); }
.gr-chip.is-off, .gr-chip.is-reject { background: var(--color-block-dim); color: var(--color-block); }
.gr-chip.is-abstain { background: var(--color-warn-dim); color: var(--color-warn); }
.gr-chip.is-locked { background: var(--color-accent-weak); color: var(--color-accent); }
.gr-error { padding: 10px 14px; border-radius: var(--radius-md); background: var(--color-block-dim); color: var(--color-block); font-size: 13px; margin: 0 0 var(--space-3); }
.gr-tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: var(--space-3); margin-bottom: var(--space-4); }
.gr-tile { padding: 12px 14px; border: 1px solid var(--color-border); border-radius: var(--radius-md); background: var(--color-bg); }
.gr-tile-value { font-size: 22px; font-weight: 700; }
.gr-tile-label { font-size: 12px; color: var(--color-text-muted); margin-top: 2px; }
.gr-h3 { margin: 0 0 var(--space-2); font-size: 13px; font-weight: 700; }
.gr-reasons ul { list-style: none; margin: 0 0 var(--space-4); padding: 0; display: grid; gap: 4px; }
.gr-reasons li { display: flex; justify-content: space-between; font-size: 13px; padding: 4px 0; border-bottom: 1px solid var(--color-border-subtle); }
.gr-policy { margin-bottom: var(--space-4); }
.gr-policy summary { cursor: pointer; font-size: 13px; font-weight: 600; margin-bottom: var(--space-2); }
.gr-policy table, .gr-events table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
.gr-policy td { padding: 5px 8px; border-bottom: 1px solid var(--color-border-subtle); }
.gr-events th { text-align: left; font-size: 11px; letter-spacing: 0.06em; text-transform: uppercase; color: var(--color-text-faint); padding: 6px 8px; }
.gr-events td { padding: 7px 8px; border-top: 1px solid var(--color-border-subtle); vertical-align: middle; }
.gr-empty { font-size: 13px; color: var(--color-text-muted); }
.gr-tighten { margin-bottom: var(--space-4); padding: var(--space-4); border: 1px dashed var(--color-border-strong); border-radius: var(--radius-md); }
.gr-note { margin: 0 0 var(--space-3); font-size: 12.5px; color: var(--color-text-muted); }
.gr-fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: var(--space-3); }
.gr-field { display: flex; justify-content: space-between; align-items: center; gap: var(--space-3); font-size: 13px; }
.gr-field input[type='number'], .gr-field select { width: 130px; padding: 6px 8px; border: 1px solid var(--color-border); border-radius: var(--radius-sm); background: var(--color-surface); color: var(--color-text); }
.gr-actions { display: flex; align-items: center; gap: var(--space-3); margin-top: var(--space-3); }
.gr-btn { padding: 8px 16px; border: 0; border-radius: var(--radius-md); background: var(--color-accent); color: var(--color-accent-contrast); font-weight: 600; cursor: pointer; }
.gr-btn:disabled { opacity: 0.6; cursor: default; }
.gr-saved { font-size: 13px; color: var(--color-allow); font-weight: 600; }
.gr-review { white-space: nowrap; }
.gr-link { border: 0; background: none; color: var(--color-accent); font: inherit; font-size: 12px; font-weight: 600; cursor: pointer; padding: 0 8px 0 0; }
.gr-link:hover { text-decoration: underline; }
</style>
