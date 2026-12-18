<template>
  <div>
    <div class="adm-head">
      <div>
        <h1 class="adm-title">Audit log</h1>
        <p class="adm-sub">
          An append-only, tamper-evident record of sign-ins, privilege changes and content actions.
          {{ isPlatformScope ? 'Shows every tenant.' : 'Shows your tenant only.' }} It is read-only: nothing here can be edited or removed.
        </p>
      </div>
      <div class="adm-toolbar">
        <button type="button" class="adm-btn" :disabled="verifying" data-test="verify" @click="verify">
          {{ verifying ? 'Verifying…' : 'Verify integrity' }}
        </button>
        <button type="button" class="adm-btn" :disabled="loading" @click="reload">Refresh</button>
      </div>
    </div>

    <p v-if="verdict" class="adm-banner" :class="verdict.ok ? 'adm-banner-ok' : 'adm-banner-bad'" role="status" data-test="verdict">
      <template v-if="verdict.ok">Chain intact: {{ fmtNumber(verdict.checked) }} events checked, none altered or removed.</template>
      <template v-else>Integrity check FAILED{{ verdict.first_break?.id ? ` at event ${verdict.first_break.id}` : '' }}: {{ verdict.first_break?.reason }}</template>
    </p>
    <p v-if="verifyError" class="adm-banner adm-banner-bad" role="alert">{{ verifyError }}</p>

    <form class="adm-filters" role="search" @submit.prevent="reload">
      <input v-model="filters.action" type="search" class="adm-input" placeholder="Action, e.g. user.* or document.delete" aria-label="Filter by action" data-test="action" />
      <select v-model="filters.outcome" class="adm-select" aria-label="Filter by outcome" @change="reload">
        <option value="">Any outcome</option><option value="success">Success</option>
        <option value="denied">Denied</option><option value="failure">Failure</option>
      </select>
      <label class="adm-label" for="au-since">Since</label>
      <input id="au-since" v-model="filters.since" type="datetime-local" class="adm-input" />
      <button type="submit" class="adm-btn">Apply</button>
    </form>

    <StateBlock
      :loading="loading && !events.length" :error="error" :has-data="events.length > 0"
      :empty="loaded && !events.length" empty-text="No audit events match these filters." loading-text="Loading events…" @retry="reload"
    >
      <div class="adm-table-wrap">
        <table class="adm-table">
          <thead><tr><th scope="col">When</th><th scope="col">Actor</th><th scope="col">Action</th><th scope="col">Target</th><th scope="col">Outcome</th><th scope="col">From</th><th scope="col">Detail</th></tr></thead>
          <tbody>
            <tr v-for="e in events" :key="e.id" data-test="event-row">
              <td class="adm-muted" style="white-space: nowrap">{{ fmtDate(e.ts) }}</td>
              <td><div class="adm-mono">{{ e.actor_id || e.actor_type }}</div><div class="adm-muted" style="font-size: 11px">{{ e.actor_role }}</div></td>
              <td class="adm-mono">{{ e.action }}</td>
              <td class="adm-mono adm-clip" :title="`${e.target_type} ${e.target_id}`">{{ e.target_type }}<span v-if="e.target_id"> · {{ e.target_id }}</span></td>
              <td><span class="adm-tag" :class="outcomeTone(e.outcome)">{{ e.outcome }}</span></td>
              <td class="adm-mono adm-muted">{{ e.ip || '—' }}</td>
              <td class="adm-mono adm-clip adm-muted" :title="detailText(e)">{{ detailText(e) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <div class="adm-pager">
        <span class="adm-pager-info">{{ events.length.toLocaleString() }} event{{ events.length === 1 ? '' : 's' }} loaded</span>
        <button v-if="nextBefore" type="button" class="adm-btn adm-btn-sm" :disabled="loading" data-test="older" @click="older">
          {{ loading ? 'Loading…' : 'Load older events' }}
        </button>
      </div>
    </StateBlock>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import StateBlock from '@/features/admin/components/StateBlock.vue'
import { adminApi } from '@/api/admin'
import { storeToRefs } from 'pinia'
import { useAdminCapsStore } from '@/stores/adminCaps'
import { describeError, fmtDate, fmtNumber, truncate } from '@/utils/adminFormat'

const { isPlatformScope } = storeToRefs(useAdminCapsStore())

const PAGE = 50
const filters = reactive({ action: '', outcome: '', since: '' })
const events = ref([])
const nextBefore = ref(null)
const loading = ref(false)
const loaded = ref(false)
const error = ref('')

const verifying = ref(false)
const verdict = ref(null)
const verifyError = ref('')

function query(beforeId) {
  const p = { limit: PAGE }
  if (filters.action.trim()) p.action = filters.action.trim()
  if (filters.outcome) p.outcome = filters.outcome
  if (filters.since) p.since = new Date(filters.since).toISOString()
  if (beforeId) p.before_id = beforeId
  return p
}

async function load(beforeId) {
  loading.value = true
  error.value = ''
  try {
    const body = await adminApi.audit(query(beforeId))
    events.value = beforeId ? [...events.value, ...body.events] : body.events
    nextBefore.value = body.next_before_id
    loaded.value = true
  } catch (e) {
    error.value = describeError(e)
  } finally {
    loading.value = false
  }
}
const reload = () => load(null)
const older = () => load(nextBefore.value)

async function verify() {
  verifying.value = true
  verdict.value = null
  verifyError.value = ''
  try {
    verdict.value = await adminApi.verifyAudit()
  } catch (e) {
    verifyError.value = describeError(e)
  } finally {
    verifying.value = false
  }
}

const outcomeTone = (o) => (o === 'success' ? 'adm-tag-good' : o === 'denied' ? 'adm-tag-warn' : 'adm-tag-bad')
// Detail is whatever the server chose to record (never secrets); shown compactly.
const detailText = (e) => (e.detail && Object.keys(e.detail).length ? truncate(JSON.stringify(e.detail), 160) : '')

onMounted(reload)
</script>
