<template>
  <div>
    <div class="adm-head">
      <div>
        <h1 class="adm-title">Configuration</h1>
        <p class="adm-sub">
          A read-only view of non-sensitive settings. They are read from the environment at startup — change them there and
          restart. Secrets are shown only as set or not set, never with their value.
        </p>
      </div>
      <button type="button" class="adm-btn" :disabled="loading" @click="reload">Refresh</button>
    </div>

    <StateBlock :loading="loading" :error="error" :has-data="Boolean(data)" loading-text="Loading configuration…" @retry="reload">
      <template v-if="data">
        <section class="adm-section" aria-labelledby="cfg-mcp">
          <h2 id="cfg-mcp" class="adm-section-title">Answer gate (MCP) thresholds</h2>
          <div class="adm-card">
            <p class="adm-help" style="margin: 0 0 var(--space-3)">
              An answer is blocked when its context precision or faithfulness falls below these minimums (0 to 1). Applies to
              every tenant immediately; changes are recorded in the audit log.
            </p>
            <StateBlock :loading="mcp.loading.value" :error="mcp.error.value" :has-data="Boolean(mcp.data.value)" @retry="mcp.run()">
              <form v-if="mcp.data.value" class="adm-filters" novalidate @submit.prevent="askSave">
                <div class="adm-field" style="margin: 0">
                  <label for="cfg-cp">Context precision min</label>
                  <input id="cfg-cp" v-model.number="draft.context_precision_min" type="number" step="0.01" min="0" max="1" class="adm-input" :disabled="!editable" data-test="cp" />
                </div>
                <div class="adm-field" style="margin: 0">
                  <label for="cfg-f">Faithfulness min</label>
                  <input id="cfg-f" v-model.number="draft.faithfulness_min" type="number" step="0.01" min="0" max="1" class="adm-input" :disabled="!editable" data-test="faith" />
                </div>
                <button v-if="editable" type="submit" class="adm-btn adm-btn-primary" :disabled="!dirty || Boolean(draftError)" style="align-self: flex-end" data-test="save">
                  Save thresholds
                </button>
              </form>
              <p v-if="draftError && editable" class="adm-field-error" role="alert" data-test="draft-error">{{ draftError }}</p>
              <p v-if="!editable" class="adm-help">Only a platform administrator can change these.</p>
              <p v-if="saved" class="adm-banner adm-banner-ok" role="status" style="margin-top: var(--space-3)">{{ saved }}</p>
            </StateBlock>
          </div>
        </section>

        <section v-for="g in data.groups" :key="g.title" class="adm-section">
          <h2 class="adm-section-title">{{ g.title }}</h2>
          <div class="adm-table-wrap">
            <table class="adm-table">
              <tbody>
                <tr v-for="item in g.items" :key="item.key">
                  <th scope="row" class="adm-mono" style="text-transform: none; letter-spacing: 0">{{ item.key }}</th>
                  <td class="adm-mono">{{ String(item.value) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <section class="adm-section" aria-labelledby="cfg-secrets">
          <h2 id="cfg-secrets" class="adm-section-title">Secrets</h2>
          <div class="adm-table-wrap">
            <table class="adm-table" data-test="secrets">
              <tbody>
                <tr v-for="s in data.secrets" :key="s.key">
                  <th scope="row" class="adm-mono" style="text-transform: none; letter-spacing: 0">{{ s.key }}</th>
                  <td><span class="adm-tag" :class="s.configured ? 'adm-tag-good' : ''">{{ s.configured ? 'configured' : 'not set' }}</span></td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>
      </template>
    </StateBlock>

    <ConfirmDialog
      :open="confirmOpen" title="Change answer-gate thresholds"
      :message="`Context precision min ${draft.context_precision_min}, faithfulness min ${draft.faithfulness_min}. This takes effect for every tenant immediately.`"
      confirm-label="Apply" danger :busy="busy" :error="saveError" @confirm="save" @cancel="closeConfirm"
    />
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue'
import ConfirmDialog from '@/features/admin/components/ConfirmDialog.vue'
import StateBlock from '@/features/admin/components/StateBlock.vue'
import { adminApi } from '@/api/admin'
import { useAsyncData } from '@/composables/useAsyncData'
import { useAdminCapsStore } from '@/stores/adminCaps'
import { describeError } from '@/utils/adminFormat'

const { can } = useAdminCapsStore()

const { data, loading, error, run } = useAsyncData(() => adminApi.config())
const mcp = useAsyncData(() => adminApi.mcpThresholds())

const editable = computed(() => can('edit_mcp_thresholds'))
const draft = reactive({ context_precision_min: 0, faithfulness_min: 0 })
watch(() => mcp.data.value, (v) => {
  if (v) Object.assign(draft, { context_precision_min: v.context_precision_min, faithfulness_min: v.faithfulness_min })
}, { immediate: true })

const dirty = computed(() =>
  mcp.data.value && (draft.context_precision_min !== mcp.data.value.context_precision_min
    || draft.faithfulness_min !== mcp.data.value.faithfulness_min))
// Same bounds the server enforces (0..1); checked here so the user sees why
// before a round trip, not instead of the server check.
const draftError = computed(() => {
  for (const [key, label] of [['context_precision_min', 'Context precision'], ['faithfulness_min', 'Faithfulness']]) {
    const v = draft[key]
    if (typeof v !== 'number' || Number.isNaN(v)) return `${label} minimum must be a number.`
    if (v < 0 || v > 1) return `${label} minimum must be between 0 and 1.`
  }
  return ''
})

const confirmOpen = ref(false)
const busy = ref(false)
const saveError = ref('')
const saved = ref('')

function askSave() { if (dirty.value && !draftError.value) { saveError.value = ''; confirmOpen.value = true } }
function closeConfirm() { if (!busy.value) confirmOpen.value = false }
async function save() {
  busy.value = true
  saveError.value = ''
  try {
    mcp.data.value = await adminApi.setMcpThresholds({ ...draft })
    saved.value = 'Thresholds updated.'
    confirmOpen.value = false
  } catch (e) {
    saveError.value = describeError(e)
  } finally {
    busy.value = false
  }
}

const reload = () => { run(); mcp.run() }
onMounted(reload)
</script>
