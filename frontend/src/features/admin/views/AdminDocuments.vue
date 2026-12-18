<template>
  <div>
    <div class="adm-head">
      <div>
        <h1 class="adm-title">Documents</h1>
        <p class="adm-sub">
          Every document you can administer, with its ingestion state, any processing error and the pipeline version that
          built its index. {{ isPlatformScope ? 'Spans all tenants.' : 'Limited to your tenant.' }}
        </p>
      </div>
      <div class="adm-toolbar">
        <span v-if="polling" class="adm-help" aria-live="polite">Updating while documents process…</span>
        <button type="button" class="adm-btn" :disabled="loading" @click="reload">Refresh</button>
      </div>
    </div>

    <section v-if="activeJobs.length" class="adm-section" aria-labelledby="jobs-title">
      <h2 id="jobs-title" class="adm-section-title">Ingestion jobs</h2>
      <div class="adm-table-wrap">
        <table class="adm-table" data-test="jobs">
          <thead><tr><th scope="col">Document</th><th scope="col">Stage</th><th scope="col">Progress</th><th scope="col">Status</th></tr></thead>
          <tbody>
            <tr v-for="j in activeJobs" :key="j.job_id">
              <td class="adm-clip">{{ j.label }}</td>
              <td>{{ j.stage }}</td>
              <td class="adm-num">{{ j.percent === null || j.percent === undefined ? '—' : `${j.percent}%` }}</td>
              <td><span class="adm-tag" :class="`adm-tag-${statusTone(j.status === 'done' ? 'ready' : j.status === 'running' ? 'processing' : 'failed')}`">{{ j.status }}</span></td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <form class="adm-filters" role="search" @submit.prevent="applyFilters">
      <input v-model="filters.q" type="search" class="adm-input" placeholder="Search by file name" aria-label="Search documents" data-test="search" />
      <select v-model="filters.status" class="adm-select" aria-label="Filter by status" data-test="status-filter" @change="applyFilters">
        <option value="">Any status</option>
        <option value="ready">Ready</option>
        <option value="processing">Processing</option>
        <option value="failed">Failed</option>
      </select>
      <select v-model="filters.collection_id" class="adm-select" aria-label="Filter by knowledge base" @change="applyFilters">
        <option value="">All knowledge bases</option>
        <option v-for="c in data?.collections || []" :key="c.id" :value="c.id">{{ c.name }}</option>
      </select>
      <button type="submit" class="adm-btn">Search</button>
    </form>

    <p v-if="notice" class="adm-banner adm-banner-ok" role="status" data-test="notice">{{ notice }}</p>

    <StateBlock
      :loading="loading" :error="error" :has-data="Boolean(data)"
      :empty="Boolean(data) && !data.documents.length" empty-text="No documents match these filters."
      loading-text="Loading documents…" @retry="reload"
    >
      <template v-if="data">
        <div class="adm-table-wrap">
          <table class="adm-table">
            <thead>
              <tr>
                <th scope="col">File</th><th scope="col">Status</th><th scope="col">Content</th>
                <th scope="col">Pipeline</th><th scope="col">Added</th><th scope="col">Actions</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="d in data.documents" :key="d.id" data-test="doc-row">
                <td>
                  <div class="adm-clip" :title="d.filename">{{ d.filename }}</div>
                  <div class="adm-muted" style="font-size: 11px">{{ d.collection_name }}<span v-if="isPlatformScope"> · {{ d.tenant_id }}</span></div>
                </td>
                <td>
                  <span class="adm-tag" :class="`adm-tag-${statusTone(d.status)}`">{{ d.status }}</span>
                  <div v-if="d.job" class="adm-help">{{ d.job.stage }}<span v-if="d.job.percent != null"> · {{ d.job.percent }}%</span></div>
                  <div v-if="d.error" class="adm-field-error adm-clip" :title="d.error" data-test="doc-error">{{ d.error }}</div>
                </td>
                <td class="adm-muted" style="font-size: 11.5px">
                  {{ fmtNumber(d.page_count) }} pages · {{ fmtNumber(d.chunk_count) }} chunks<br />
                  {{ d.table_count }} tables · {{ d.image_count }} figures
                </td>
                <td class="adm-mono adm-muted" :title="d.cloned_from ? `Cloned from ${d.cloned_from}` : ''">
                  {{ d.pipeline_version || '—' }}<span v-if="d.cloned_from"> (clone)</span>
                </td>
                <td class="adm-muted">{{ fmtDate(d.created_at) }}</td>
                <td>
                  <div class="adm-actions">
                    <button
                      v-if="d.status !== 'processing'" type="button" class="adm-btn adm-btn-sm" :disabled="!d.can_reindex"
                      :title="d.can_reindex ? '' : 'The original upload is no longer stored, so it cannot be rebuilt. Upload it again.'"
                      data-test="reindex" @click="askReindex(d)"
                    >{{ d.status === 'failed' ? 'Retry' : 'Re-index' }}</button>
                    <button type="button" class="adm-btn adm-btn-sm adm-btn-danger-ghost" data-test="delete" @click="askDelete(d)">Delete</button>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <PaginationBar :total="data.total" :limit="limit" :offset="offset" :disabled="loading" @update:offset="goto" />
      </template>
    </StateBlock>

    <ConfirmDialog
      :open="Boolean(pending)" :title="pending?.title || ''" :message="pending?.message || ''"
      :confirm-label="pending?.confirmLabel || 'Confirm'" :danger="pending?.danger" :busy="busy" :error="actionError"
      @confirm="runPending" @cancel="closePending"
    />
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import ConfirmDialog from '@/features/admin/components/ConfirmDialog.vue'
import PaginationBar from '@/features/admin/components/PaginationBar.vue'
import StateBlock from '@/features/admin/components/StateBlock.vue'
import { adminApi } from '@/api/admin'
import { useAsyncData } from '@/composables/useAsyncData'
import { storeToRefs } from 'pinia'
import { useAdminCapsStore } from '@/stores/adminCaps'
import { describeError, fmtDate, fmtNumber, statusTone } from '@/utils/adminFormat'

const { isPlatformScope } = storeToRefs(useAdminCapsStore())

const limit = 25
const POLL_MS = 5000

const filters = reactive({ q: '', status: '', collection_id: '' })
const offset = ref(0)
const notice = ref('')

const { data, loading, error, run } = useAsyncData((p) => adminApi.documents(p))
const jobsState = useAsyncData(() => adminApi.jobs())

function params() {
  const p = { limit, offset: offset.value }
  if (filters.q.trim()) p.q = filters.q.trim()
  if (filters.status) p.status = filters.status
  if (filters.collection_id) p.collection_id = filters.collection_id
  return p
}
async function reload() {
  await Promise.all([run(params()), jobsState.run()])
}
function applyFilters() { offset.value = 0; reload() }
function goto(next) { offset.value = next; reload() }

const activeJobs = computed(() =>
  (jobsState.data.value?.jobs || []).filter((j) => j.kind === 'ingestion' && j.status === 'running'))

// Poll only while something is actually processing; stop as soon as nothing is.
const polling = computed(() => (data.value?.documents || []).some((d) => d.status === 'processing') || activeJobs.value.length > 0)
let timer = null
watch(polling, (on) => {
  clearInterval(timer)
  timer = on ? setInterval(() => { if (!loading.value) reload() }, POLL_MS) : null
}, { immediate: true })
onBeforeUnmount(() => clearInterval(timer))

// ── Confirmed actions ──────────────────────────────────────────────────────
const pending = ref(null)
const busy = ref(false)
const actionError = ref('')

function closePending() { if (!busy.value) { pending.value = null; actionError.value = '' } }

function askReindex(d) {
  const retry = d.status === 'failed'
  pending.value = {
    title: retry ? 'Retry ingestion' : 'Re-index document',
    message: retry
      ? `Re-run ingestion for "${d.filename}" from its stored upload.`
      : `Rebuild the index for "${d.filename}" from its stored upload. Its current chunks are removed first, so it will be missing from search results until processing finishes.`,
    confirmLabel: retry ? 'Retry' : 'Re-index',
    danger: !retry,
    action: () => adminApi.reindexDocument(d.id),
    done: `Ingestion restarted for ${d.filename}.`,
  }
}
function askDelete(d) {
  pending.value = {
    title: 'Delete document',
    message: `Permanently delete "${d.filename}" from ${d.collection_name || 'its knowledge base'}: its chunks, vectors, extracted figures and stored upload. This cannot be undone.`,
    confirmLabel: 'Delete permanently',
    danger: true,
    action: () => adminApi.deleteDocument(d.id),
    done: `Deleted ${d.filename}.`,
  }
}
async function runPending() {
  const current = pending.value
  if (!current) return
  busy.value = true
  actionError.value = ''
  try {
    await current.action()
    notice.value = current.done
    pending.value = null
    await reload()
  } catch (e) {
    actionError.value = describeError(e)
  } finally {
    busy.value = false
  }
}

onMounted(reload)
</script>
