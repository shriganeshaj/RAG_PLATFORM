<template>
  <!-- Floating, global, and only present when there is something to report, so
       it never competes with the page for attention while idle. -->
  <transition name="slide-up">
    <div v-if="jobs.length" class="progress-panel" :class="{ collapsed }">
      <button class="panel-head" @click="collapsed = !collapsed">
        <span class="head-left">
          <span v-if="activeCount" class="pulse-dot"></span>
          <Icon v-else name="checkCircle" :size="13" class="done-icon" />
          <span class="head-title">
            {{ activeCount ? `${activeCount} job${activeCount > 1 ? 's' : ''} running` : 'All jobs complete' }}
          </span>
        </span>
        <Icon :name="collapsed ? 'arrowLeft' : 'close'" :size="13" class="head-toggle" />
      </button>

      <div v-if="!collapsed" class="panel-body">
        <div v-for="job in jobs" :key="job.job_id" class="job" :class="'job-' + job.status">
          <div class="job-head">
            <Icon :name="job.kind === 'ingestion' ? 'upload' : 'fileText'" :size="12" class="job-icon" />
            <span class="job-label" :title="job.label">{{ job.label }}</span>
            <span class="job-elapsed mono">{{ fmtElapsed(job.elapsed_seconds) }}</span>
            <button
              v-if="job.kind === 'ingestion'" class="job-view" type="button" data-test="view-upload"
              :aria-label="'View upload progress for ' + job.label" @click.stop="viewUpload"
            >View</button>
            <button
              v-if="job.cancellable" class="job-stop" type="button"
              :disabled="stopping.has(job.job_id)"
              :title="stopping.has(job.job_id) ? 'Stopping…' : 'Stop this job'"
              :aria-label="'Stop ' + job.label"
              @click.stop="stopJob(job)"
            >{{ stopping.has(job.job_id) ? 'Stopping…' : 'Stop' }}</button>
          </div>

          <div class="job-stage">
            <span class="stage-name">{{ job.stage }}</span>
            <span v-if="job.total" class="stage-count mono">{{ job.current }}/{{ job.total }}</span>
            <span v-else-if="job.status === 'running'" class="stage-count mono">…</span>
          </div>

          <!-- A determinate bar when we know the total, an indeterminate sweep
               when we don't — never a fake percentage. -->
          <div class="bar" :class="{ 'bar-indeterminate': job.status === 'running' && !job.total }">
            <div
              class="bar-fill"
              :class="'fill-' + job.status"
              :style="job.total ? { width: (job.percent ?? 0) + '%' } : {}"
            ></div>
          </div>

          <div v-if="job.detail || job.error" class="job-detail" :class="{ 'is-error': job.error }">
            {{ job.error || job.detail }}
          </div>

          <!-- Live numbers the backend reports: time left, LLM work done, how much
               was served from cache, and anything that failed. Only the ones
               that apply to this job are shown. -->
          <div v-if="metricsLine(job)" class="job-metrics mono">{{ metricsLine(job) }}</div>

          <!-- The named steps, so a long stage still shows where the job is. -->
          <JobStepper
            v-if="job.kind === 'ingestion' || job.kind === 'summarization'"
            :job="job" :kind="job.kind" compact class="job-stepper"
          />

          <!-- Other kinds: the stages walked so far. -->
          <div v-else-if="job.completed_stages?.length" class="job-trail">
            <span v-for="s in job.completed_stages" :key="s" class="trail-step">{{ s }}</span>
          </div>
        </div>
      </div>
    </div>
  </transition>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '@/stores/auth'
import { useUploadStore } from '@/stores/upload'
import api from '@/api/client'
import Icon from '@/components/Icon.vue'
import JobStepper from './JobStepper.vue'
import { formatEta, formatTokens } from '@/features/collections/jobSteps'

const auth = useAuthStore()
const upload = useUploadStore()

// Everything the tracker reports; `jobs` below is what this panel shows of it.
const allJobs = ref([])
const route = useRoute()
const router = useRouter()

// Uploads are normally followed in the Upload dialog, so they are not repeated
// here. But once that dialog is MINIMIZED it promises "progress continues in the
// corner" - so those uploads (and only those) appear here, with a way back.
const trackedUploadIds = computed(() => new Set(upload.items.map((i) => i.id).filter(Boolean)))
const jobs = computed(() =>
  allJobs.value.filter((j) => j.kind !== 'ingestion' || (!upload.open && trackedUploadIds.value.has(j.job_id))))

function viewUpload() {
  upload.reopen()
  if (route.path !== '/collections') router.push('/collections')
}
const collapsed = ref(false)
let timer = null
let failures = 0

const activeCount = computed(() => jobs.value.filter((j) => j.status === 'running').length)

// Jobs asked to stop but not yet finished. Stop is cooperative: the job ends at
// its next checkpoint, so the button reads "Stopping…" until the poll sees the
// job leave the running state.
const stopping = ref(new Set())

async function stopJob(job) {
  stopping.value = new Set([...stopping.value, job.job_id])
  try {
    await api.cancelJob(job.job_id)
  } catch {
    // Already finished, or unreachable. The next poll shows the real state.
    const next = new Set(stopping.value)
    next.delete(job.job_id)
    stopping.value = next
  }
}

// Poll faster while work is in flight, slower when idle. The endpoint reads an
// in-memory dict and is excluded from request telemetry, so this costs nothing
// and never shows up as user traffic in analytics.
const ACTIVE_MS = 1200
const IDLE_MS = 4000

async function poll() {
  try {
    // Signed out (or not yet signed in): nothing to ask for, and asking would only collect 401s.
    if (!auth.user) { allJobs.value = []; failures = 0; return }
    const data = await api.listProgress()
    allJobs.value = data.jobs || []
    // A stop is settled once its job is no longer running.
    stopping.value = new Set(
      allJobs.value.filter((j) => j.status === 'running' && stopping.value.has(j.job_id)).map((j) => j.job_id)
    )
    failures = 0
  } catch {
    // Back off rather than hammering a backend that is down; the panel simply
    // shows nothing until it recovers.
    failures += 1
    if (failures > 3) allJobs.value = []
  } finally {
    schedule()
  }
}

function schedule() {
  clearTimeout(timer)
  const base = activeCount.value ? ACTIVE_MS : IDLE_MS
  timer = setTimeout(poll, failures ? Math.min(30000, base * 2 ** failures) : base)
}

// "ETA 1m 15s · 12k tok in / 1.1k out · 63% cached · 2 failed" — parts appear only
// when they have something to say (a job that makes no LLM calls shows none).
function metricsLine(job) {
  const parts = []
  if (job.status === 'running' && job.eta_seconds) parts.push(`ETA ${formatEta(job.eta_seconds)}`)
  if (job.llm_calls || job.cache_hits) {
    if (job.tokens_in || job.tokens_out) {
      parts.push(`${formatTokens(job.tokens_in)} tok in / ${formatTokens(job.tokens_out)} out`)
    }
    if (job.cache_hit_rate != null) parts.push(`${Math.round(job.cache_hit_rate * 100)}% cached`)
    if (job.avg_latency_ms) parts.push(`${(job.avg_latency_ms / 1000).toFixed(1)}s/call`)
    if (job.cost_usd) parts.push(`$${job.cost_usd.toFixed(2)}`)
  }
  if (job.failed) parts.push(`${job.failed} failed`)
  return parts.join(' · ')
}

function fmtElapsed(seconds) {
  const s = Math.round(seconds || 0)
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  return m < 60 ? `${m}m ${s % 60}s` : `${Math.floor(m / 60)}h ${m % 60}m`
}

onMounted(poll)
onUnmounted(() => clearTimeout(timer))
</script>

<style scoped>
.progress-panel {
  position: fixed;
  right: var(--space-4);
  bottom: var(--space-4);
  width: 340px;
  max-width: calc(100vw - var(--space-6));
  background: var(--color-surface-raised);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  box-shadow: var(--shadow-lg);
  z-index: 60;
  overflow: hidden;
}
.progress-panel.collapsed { width: auto; }

.panel-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-3);
  width: 100%;
  padding: 9px var(--space-3);
  background: transparent;
  border: none;
  border-bottom: 1px solid var(--color-border-subtle);
  cursor: pointer;
  color: var(--color-text);
  font-family: inherit;
}
.collapsed .panel-head { border-bottom: none; }
.head-left { display: flex; align-items: center; gap: var(--space-2); min-width: 0; }
.head-title { font-size: 11.5px; font-weight: 600; white-space: nowrap; }
.head-toggle { color: var(--color-text-faint); flex-shrink: 0; }
.done-icon { color: var(--color-allow); }

.pulse-dot {
  width: 7px; height: 7px; border-radius: var(--radius-full);
  background: var(--color-accent); flex-shrink: 0;
  animation: pulse 1.3s ease-in-out infinite;
}
@keyframes pulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.3; } }

.panel-body { max-height: 340px; overflow-y: auto; padding: var(--space-2); }

.job { padding: var(--space-2) var(--space-2) var(--space-3); }
.job + .job { border-top: 1px solid var(--color-border-subtle); }

.job-head { display: flex; align-items: center; gap: 6px; margin-bottom: 5px; }
.job-icon { color: var(--color-text-faint); flex-shrink: 0; }
.job-label {
  font-size: 11.5px; font-weight: 600; flex: 1; min-width: 0;
  overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
}
.job-elapsed { font-size: 10px; color: var(--color-text-faint); flex-shrink: 0; }
.job-stop {
  flex-shrink: 0;
  font-family: inherit;
  font-size: 10.5px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: var(--radius-full);
  border: 1px solid var(--color-block-line);
  background: var(--color-block-dim);
  color: var(--color-block);
  cursor: pointer;
  transition: background 0.2s, color 0.2s;
}
.job-stop:hover:not(:disabled) { background: var(--color-block); color: #fff; }
.job-stop:disabled { opacity: 0.6; cursor: wait; }
.job-view {
  font: inherit; font-size: 10.5px; font-weight: 600; cursor: pointer; padding: 2px 8px; border-radius: 999px;
  color: var(--color-accent); background: none; border: 1px solid var(--color-accent-border);
}
.job-view:hover { background: var(--color-accent-weak); }
.fill-cancelled { background: var(--color-warn); width: 100% !important; }

.job-stage { display: flex; align-items: baseline; justify-content: space-between; gap: var(--space-2); margin-bottom: 5px; }
.stage-name {
  font-size: 10px; font-weight: 600; letter-spacing: 0.06em; text-transform: uppercase;
  color: var(--color-accent);
}
.job-done .stage-name { color: var(--color-allow); }
.job-failed .stage-name { color: var(--color-block); }
.stage-count { font-size: 10.5px; color: var(--color-text-muted); font-feature-settings: 'tnum' 1; }

.bar { height: 4px; background: var(--color-border); border-radius: var(--radius-full); overflow: hidden; position: relative; }
.bar-fill {
  height: 100%; background: var(--color-accent); border-radius: var(--radius-full);
  transition: width var(--transition-slow);
}
.fill-done { background: var(--color-allow); width: 100% !important; }
.fill-failed { background: var(--color-block); width: 100% !important; }

/* No total to divide by (parsing, indexing) — sweep instead of inventing a %. */
.bar-indeterminate .bar-fill { width: 35%; animation: sweep 1.4s ease-in-out infinite; }
@keyframes sweep {
  0% { transform: translateX(-100%); }
  100% { transform: translateX(300%); }
}

.job-detail { margin-top: 5px; font-size: 10.5px; color: var(--color-text-faint); line-height: 1.4; }
.job-detail.is-error { color: var(--color-block); }
.job-metrics { margin-top: 4px; font-size: 10.5px; color: var(--color-text-muted); }
.job-stepper { margin-top: 10px; }

.job-trail { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 6px; }
.trail-step {
  font-size: 9px; letter-spacing: 0.04em; text-transform: uppercase;
  color: var(--color-text-faint); background: var(--color-surface-sunken);
  border-radius: var(--radius-sm); padding: 1px 5px;
}

.slide-up-enter-active, .slide-up-leave-active { transition: all var(--transition-base); }
.slide-up-enter-from, .slide-up-leave-to { opacity: 0; transform: translateY(8px); }
</style>
