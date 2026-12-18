<template>
  <!-- Teleported to <body>: a `position: fixed` element inside a page that has a
       CSS transform (the pages animate in) is positioned against that page, not
       the window, which left this dialog off-centre and its backdrop short. -->
  <Teleport to="body">
  <transition name="fade">
    <div v-if="open" class="backdrop" @click.self="$emit('minimize')" @keydown.esc.stop="$emit('minimize')">
      <section class="modal" role="dialog" aria-modal="true" aria-labelledby="upm-title">
        <header class="head">
          <span class="head-icon"><Icon name="upload" :size="20" :stroke-width="1.6" /></span>
          <div class="head-text">
            <h2 id="upm-title">Upload documents</h2>
            <p>Add files to this knowledge base.</p>
          </div>
          <button class="close" type="button" aria-label="Minimize to background" @click="$emit('minimize')">
            <Icon name="close" :size="16" />
          </button>
        </header>

        <div class="body">
          <div class="section-label">Ingestion progress</div>

          <article v-for="row in rows" :key="row.key" class="card" :class="{ 'is-failed': row.view.failed }">
            <div class="card-top">
              <span class="state-icon">
                <Icon v-if="row.view.finished" name="checkCircle" :size="16" class="ok" />
                <Icon v-else-if="row.view.failed" name="ban" :size="16" class="bad" />
                <span v-else class="spinner" aria-hidden="true"></span>
              </span>
              <span class="name" :title="row.name">{{ row.name }}</span>
              <span class="pct" :class="{ ok: row.view.finished, bad: row.view.failed }">
                {{ row.view.cancelled ? 'Stopped' : row.view.failed ? 'Failed' : row.view.percent + '%' }}
              </span>
              <!-- Stop sits with the file it stops, always visible while it runs. -->
              <button
                v-if="row.job && row.job.cancellable" type="button" class="stop-btn"
                :disabled="stopping.has(row.key)" :aria-label="'Stop ' + row.name" @click="stop(row)"
              >{{ stopping.has(row.key) ? 'Stopping…' : 'Stop' }}</button>
            </div>

            <JobStepper
              :job="row.job" :uploading="row.uploading" :force-done="row.forceDone" kind="ingestion"
            />

            <div class="meta">
              <span v-if="row.error" class="err">{{ row.error }}</span>
              <template v-else>
                <span class="detail">{{ row.detail }}</span>
                <span v-if="row.eta" class="mono eta">≈ {{ row.eta }} left</span>
              </template>
            </div>
          </article>

          <p v-if="!rows.length" class="empty">Nothing is being processed.</p>
        </div>

        <footer class="foot">
          <span class="foot-note">
            {{ allSettled ? summaryLine : 'You can keep working — progress continues in the corner.' }}
          </span>
          <button v-if="!allSettled" type="button" class="btn ghost" @click="$emit('minimize')">
            <Icon name="arrowRight" :size="14" class="min-ico" /> Minimize to background
          </button>
          <button v-else type="button" class="btn primary" @click="$emit('close')">Done</button>
        </footer>
      </section>
    </div>
  </transition>
  </Teleport>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import api from '@/api/client'
import Icon from '@/components/Icon.vue'
import JobStepper from './JobStepper.vue'
import { describeJob, formatEta, INGESTION_STEPS } from '@/features/collections/jobSteps'

const props = defineProps({
  open: { type: Boolean, default: false },
  // [{ key, name, id|null, uploading, error }] — id is the document id once the
  // upload has returned; progress jobs are keyed by it.
  items: { type: Array, default: () => [] },
  // The collection's documents, used when the tracker has already forgotten a
  // finished job (it keeps them for 45s): a ready document is a finished one.
  documents: { type: Array, default: () => [] },
})
const emit = defineEmits(['close', 'minimize'])

const jobs = ref({})
const stopping = ref(new Set())
let timer = null

async function poll() {
  try {
    const data = await api.listProgress()
    const map = {}
    for (const j of data.jobs || []) map[j.job_id] = j
    jobs.value = map
    stopping.value = new Set([...stopping.value].filter((k) => {
      const row = props.items.find((i) => i.key === k)
      return row && row.id && map[row.id] && map[row.id].status === 'running'
    }))
  } catch {
    // Progress is a nicety; the dialog keeps its last known state.
  }
}

function start() {
  stop_()
  poll()
  timer = setInterval(poll, 1000)
}
function stop_() {
  if (timer) clearInterval(timer)
  timer = null
}
watch(() => props.open, (o) => (o ? start() : stop_()), { immediate: true })
onBeforeUnmount(stop_)

const rows = computed(() =>
  props.items.map((item) => {
    const job = item.id ? jobs.value[item.id] || null : null
    const doc = item.id ? props.documents.find((d) => d.id === item.id) : null
    // No live job: a ready document has finished; a failed one has failed.
    const forceDone = !job && !!doc && doc.status === 'ready'
    const docFailed = !job && !!doc && doc.status === 'failed'
    const effectiveJob = docFailed ? { status: 'failed', stage: 'embedding', error: doc.error } : job
    const view = describeJob(forceDone ? { status: 'done', stage: 'done' } : effectiveJob, {
      steps: INGESTION_STEPS, uploading: item.uploading,
    })
    const error = item.error || (effectiveJob && effectiveJob.error) || ''
    let detail = ''
    if (item.uploading) detail = 'Uploading…'
    else if (view.finished) detail = 'Ready to search'
    else if (job) {
      detail = job.detail || job.stage
      if (job.total) detail += ` (${Math.min(job.current, job.total)}/${job.total})`
    } else if (item.id) detail = 'Waiting to start…'
    return {
      key: item.key, name: item.name, id: item.id, job: effectiveJob, uploading: item.uploading,
      forceDone, view: item.error ? { ...view, failed: true } : view, error, detail,
      eta: job && job.eta_seconds ? formatEta(job.eta_seconds) : '',
    }
  }),
)

const allSettled = computed(
  () => rows.value.length > 0 && rows.value.every((r) => r.view.finished || r.view.failed),
)
const summaryLine = computed(() => {
  const ok = rows.value.filter((r) => r.view.finished).length
  const bad = rows.value.filter((r) => r.view.failed).length
  return bad ? `${ok} ready, ${bad} failed.` : `${ok} document${ok === 1 ? '' : 's'} ready to search.`
})

async function stop(row) {
  if (!row.id) return
  stopping.value = new Set([...stopping.value, row.key])
  try {
    await api.cancelJob(row.id)
  } catch {
    const next = new Set(stopping.value)
    next.delete(row.key)
    stopping.value = next
  }
}
</script>

<style scoped>
.backdrop {
  position: fixed; inset: 0; z-index: 1000; width: 100vw; height: 100vh; height: 100dvh;
  background: rgba(8, 9, 12, 0.62); backdrop-filter: blur(6px);
  display: grid; place-items: center; padding: var(--space-4);
}
.modal {
  width: min(720px, 100%); max-height: min(calc(100vh - 48px), calc(100dvh - 48px)); margin: auto;
  display: flex; flex-direction: column;
  background: var(--color-surface-raised); border: 1px solid var(--color-border);
  border-radius: 18px; box-shadow: 0 24px 80px rgba(0, 0, 0, 0.5);
  overflow: hidden;
}
.head { display: flex; align-items: center; gap: var(--space-4); padding: 24px 28px 20px; }
.head-icon {
  width: 52px; height: 52px; border-radius: 14px; flex: none; display: grid; place-items: center;
  background: var(--color-surface-sunken, #16181d); border: 1px solid var(--color-border);
  color: var(--color-accent);
}
.head-text h2 { margin: 0; font-size: 20px; font-weight: 600; }
.head-text p { margin: 4px 0 0; font-size: 14px; color: var(--color-text-muted); }
.close {
  margin-left: auto; align-self: flex-start; background: none; border: 0; cursor: pointer;
  color: var(--color-text-muted); padding: 6px; border-radius: 8px;
}
.close:hover { background: var(--color-surface-sunken, #16181d); color: var(--color-text); }

.body { padding: 22px 28px 26px; border-top: 1px solid var(--color-border); overflow-y: auto; }
.section-label {
  font-size: 11px; font-weight: 600; letter-spacing: 0.14em; text-transform: uppercase;
  color: var(--color-text-faint, #6b7280); margin-bottom: 14px;
}
.card {
  border: 1px solid var(--color-border); border-radius: 14px; padding: 18px 20px 16px;
  display: flex; flex-direction: column; gap: 18px; margin-bottom: 14px;
  background: color-mix(in srgb, var(--color-surface-sunken, #16181d) 55%, transparent);
}
.card.is-failed { border-color: color-mix(in srgb, var(--color-block) 45%, var(--color-border)); }
.card-top { display: flex; align-items: center; gap: 12px; min-width: 0; }
.name { font-weight: 600; font-size: 15px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; flex: 1; }
.pct {
  font-size: 13px; font-weight: 600; padding: 4px 12px; border-radius: 999px; flex: none;
  color: var(--color-accent); background: color-mix(in srgb, var(--color-accent) 16%, transparent);
  border: 1px solid color-mix(in srgb, var(--color-accent) 40%, transparent);
}
.pct.ok { color: var(--color-allow); background: var(--color-allow-dim); border-color: var(--color-allow-line); }
.pct.bad { color: var(--color-block); background: color-mix(in srgb, var(--color-block) 14%, transparent); border-color: color-mix(in srgb, var(--color-block) 40%, transparent); }
.state-icon { width: 18px; height: 18px; display: grid; place-items: center; flex: none; }
.ok { color: var(--color-allow); }
.bad { color: var(--color-block); }
.spinner {
  width: 16px; height: 16px; border-radius: 50%;
  border: 2px solid color-mix(in srgb, var(--color-accent) 28%, transparent);
  border-top-color: var(--color-accent); animation: spin 0.8s linear infinite;
}
@keyframes spin { to { transform: rotate(360deg); } }

.meta { display: flex; align-items: center; gap: 12px; font-size: 12.5px; color: var(--color-text-muted); min-height: 20px; }
.detail { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
.eta { margin-left: auto; flex: none; }
.err { color: var(--color-block); }
.stop-btn {
  flex: none; font: inherit; font-size: 13px; font-weight: 600; cursor: pointer;
  padding: 4px 16px; border-radius: 999px;
  color: var(--color-block); border: 1px solid var(--color-block);
  background: color-mix(in srgb, var(--color-block) 14%, transparent);
}
.stop-btn:hover:not(:disabled) { background: color-mix(in srgb, var(--color-block) 26%, transparent); }
.stop-btn:disabled { opacity: 0.6; cursor: default; }
.empty { color: var(--color-text-muted); font-size: 14px; }

.foot {
  display: flex; align-items: center; justify-content: space-between; gap: var(--space-4);
  padding: 18px 28px; border-top: 1px solid var(--color-border);
}
.foot-note { font-size: 13px; color: var(--color-text-muted); }
.btn {
  font: inherit; font-weight: 600; font-size: 14px; cursor: pointer; display: inline-flex;
  align-items: center; gap: 8px; padding: 9px 18px; border-radius: 10px; border: 1px solid transparent;
}
.btn.ghost { background: none; color: var(--color-text); }
.btn.ghost:hover { background: var(--color-surface-sunken, #16181d); }
.btn.primary { background: var(--color-accent); color: #fff; }
.btn.primary:hover { filter: brightness(1.1); }
.min-ico { transform: rotate(90deg); }   /* arrow pointing down: tuck it away */

.fade-enter-active, .fade-leave-active { transition: opacity 0.18s; }
.fade-enter-from, .fade-leave-to { opacity: 0; }

@media (max-width: 560px) {
  .head, .body, .foot { padding-left: 18px; padding-right: 18px; }
  .foot { flex-direction: column; align-items: stretch; text-align: center; }
}
@media (prefers-reduced-motion: reduce) { .spinner { animation-duration: 2.4s; } }
</style>
