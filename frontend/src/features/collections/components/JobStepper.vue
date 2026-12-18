<template>
  <ol class="stepper" :class="{ compact }" :aria-label="'Progress: ' + view.activeLabel">
    <template v-for="(step, i) in view.steps" :key="step.key">
      <li class="step" :class="'is-' + step.state" :aria-current="step.state === 'active' ? 'step' : undefined">
        <span class="dot">
          <Icon v-if="step.state === 'done'" name="check" :size="compact ? 9 : 14" :stroke-width="2.4" />
          <Icon v-else-if="step.state === 'failed'" name="close" :size="compact ? 9 : 13" :stroke-width="2.4" />
          <span v-else-if="step.state === 'active'" class="spin" aria-hidden="true"></span>
          <Icon v-else name="check" :size="compact ? 9 : 14" :stroke-width="2" class="dim" />
        </span>
        <span class="label">{{ step.label }}</span>
      </li>
      <li v-if="i < view.steps.length - 1" class="link" :class="{ filled: step.state === 'done' }" aria-hidden="true"></li>
    </template>
  </ol>
</template>

<script setup>
import { computed } from 'vue'
import Icon from '@/components/Icon.vue'
import { describeJob, stepsFor } from '@/features/collections/jobSteps'

const props = defineProps({
  // A record from GET /api/progress, or null while the upload itself is in flight.
  job: { type: Object, default: null },
  kind: { type: String, default: 'ingestion' },
  uploading: { type: Boolean, default: false },
  // Finished even though the tracker has already forgotten the job.
  forceDone: { type: Boolean, default: false },
  compact: { type: Boolean, default: false },
})

const view = computed(() =>
  describeJob(
    props.forceDone ? { status: 'done', stage: 'done' } : props.job,
    { steps: stepsFor(props.kind), uploading: props.uploading },
  ),
)
</script>

<style scoped>
.stepper {
  display: flex;
  align-items: flex-start;
  list-style: none;
  margin: 0;
  padding: 0;
  width: 100%;
}
.step {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  flex: 0 0 auto;
  min-width: 0;
}
.dot {
  width: 30px;
  height: 30px;
  border-radius: 50%;
  display: grid;
  place-items: center;
  background: var(--color-surface-sunken, #16181d);
  border: 1px solid var(--color-border);
  color: var(--color-text-faint, #6b7280);
  transition: background 0.2s, border-color 0.2s, color 0.2s;
}
.label {
  font-size: 12px;
  color: var(--color-text-faint, #6b7280);
  white-space: nowrap;
}

.is-done .dot { background: var(--color-accent); border-color: var(--color-accent); color: #fff; }
.is-done .label { color: var(--color-text); }
.is-active .dot { border-color: var(--color-accent); color: var(--color-accent); box-shadow: 0 0 0 3px color-mix(in srgb, var(--color-accent) 22%, transparent); }
.is-active .label { color: var(--color-text); font-weight: 600; }
.is-failed .dot { background: color-mix(in srgb, var(--color-block) 18%, transparent); border-color: var(--color-block); color: var(--color-block); }
.is-failed .label { color: var(--color-block); }
.dim { opacity: 0.45; }

.spin {
  width: 14px;
  height: 14px;
  border-radius: 50%;
  border: 2px solid color-mix(in srgb, var(--color-accent) 30%, transparent);
  border-top-color: var(--color-accent);
  animation: spin 0.8s linear infinite;
}
@keyframes spin { to { transform: rotate(360deg); } }

/* The connector sits level with the dots, not the labels. */
.link {
  flex: 1 1 12px;
  height: 2px;
  margin-top: 14px;
  min-width: 8px;
  background: var(--color-border);
  transition: background 0.2s;
}
.link.filled { background: var(--color-accent); }

.compact .dot { width: 16px; height: 16px; }
.compact .step { gap: 3px; }
.compact .label { font-size: 9px; }
.compact .link { margin-top: 7px; height: 1.5px; }
.compact .spin { width: 8px; height: 8px; border-width: 1.5px; }

@media (prefers-reduced-motion: reduce) {
  .spin { animation-duration: 2.4s; }
}
</style>
