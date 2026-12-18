<template>
  <div class="ci">
    <div class="ci-title-row">
      <span class="ci-spark" aria-hidden="true"><Icon name="star4" :size="24" :stroke-width="1.5" /></span>
      <h1 class="ci-title" data-test="intro-title">{{ title }}</h1>
    </div>
    <p class="ci-sub">{{ subtitle }}</p>
    <EvalStatCards v-if="metricsSummary && hasLatency" :summary="metricsSummary" class="ci-stats" />
  </div>
</template>

<script setup>
import { computed } from 'vue'
import Icon from '@/components/Icon.vue'
import EvalStatCards from './EvalStatCards.vue'

// The page title, what it means, and the evaluation-latency cards. It sits at the top of the
// scrolling conversation (not pinned above it), so once there are answers on screen the
// room goes to them.
const props = defineProps({
  title: { type: String, default: '' },
  subtitle: { type: String, default: '' },
  metricsSummary: { type: Object, default: null },
})

// Operational data is only shown when the server returned some: a plain user is not allowed
// to read it, and an empty deployment has no evaluated answers yet.
const hasLatency = computed(() => props.metricsSummary?.p90_evaluation_ms != null || props.metricsSummary?.p90_evaluation_ms_recent != null)
</script>

<style scoped>
.ci { flex-shrink: 0; }
.ci-title-row { display: flex; align-items: center; gap: 10px; }
.ci-spark { display: grid; place-items: center; color: var(--color-accent); }
.ci-title { margin: 0; font-size: 26px; font-weight: 700; letter-spacing: -0.025em; line-height: 1.2; overflow: hidden; text-overflow: ellipsis; }
.ci-sub { margin: 6px 0 0; font-size: 13.5px; color: var(--color-text-muted); line-height: 1.5; }
.ci-stats { margin-top: 12px; }
.ci-sub, .ci-stats { padding-left: 0; }
</style>
