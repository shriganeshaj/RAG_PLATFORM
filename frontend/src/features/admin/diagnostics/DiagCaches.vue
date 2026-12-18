<template>
  <StateBlock :loading="state.loading.value" :error="state.error.value" :has-data="Boolean(c)" loading-text="Loading cache statistics…" @retry="load">
    <template v-if="c">
      <section class="adm-section" data-test="avoided-work">
        <h2 class="adm-section-title">What the caches actually saved</h2>
        <p class="adm-help">Hit rate alone is not a benefit. This compares the median stage time of cache hits against misses across all workers.</p>
        <StateBlock :empty="!c.avoided_work.length" empty-text="No cache-aware stage records in this window.">
          <div class="adm-table-wrap">
            <table class="adm-table">
              <thead><tr><th scope="col">Stage</th><th scope="col" class="adm-num">Lookups</th><th scope="col" class="adm-num">Hit rate</th><th scope="col" class="adm-num">Hit p50</th><th scope="col" class="adm-num">Miss p50</th><th scope="col" class="adm-num">Median saved</th><th scope="col">Reading</th></tr></thead>
              <tbody>
                <tr v-for="a in c.avoided_work" :key="a.stage">
                  <td>{{ stageLabel(a.stage) }}</td><td class="adm-num">{{ fmtNumber(a.lookups) }}</td><td class="adm-num">{{ fmtRate(a.hit_rate) }}</td>
                  <td class="adm-num">{{ fmtMs(a.hit_p50_ms) }}</td><td class="adm-num">{{ fmtMs(a.miss_p50_ms) }}</td><td class="adm-num">{{ fmtMs(a.median_saved_ms) }}</td>
                  <td :class="{ 'adm-tone-warn': a.reading.startsWith('hits are not') }">{{ a.reading }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </StateBlock>
      </section>

      <section class="adm-section" style="margin-top: var(--space-5)" data-test="process-caches">
        <h2 class="adm-section-title">Cache layers and Redis (this worker)</h2>
        <StateBlock :unavailable="c.process.available === false ? c.process.reason : ''">
          <template v-if="c.process.layers">
            <div class="adm-table-wrap">
              <table class="adm-table">
                <thead><tr><th scope="col">Layer</th><th scope="col">Kind</th><th scope="col" class="adm-num">Hits</th><th scope="col" class="adm-num">Misses</th><th scope="col" class="adm-num">Hit rate</th><th scope="col" class="adm-num">Size</th><th scope="col" class="adm-num">Evictions</th></tr></thead>
                <tbody>
                  <tr v-for="l in c.process.layers" :key="l.name">
                    <td>{{ l.name }}</td><td class="adm-muted">{{ l.kind }}</td><td class="adm-num">{{ fmtNumber(l.hits) }}</td><td class="adm-num">{{ fmtNumber(l.misses) }}</td>
                    <td class="adm-num">{{ fmtRate(l.hit_rate) }}</td><td class="adm-num">{{ fmtNumber(l.size) }}</td><td class="adm-num">{{ fmtNumber(l.evictions) }}</td>
                  </tr>
                </tbody>
              </table>
            </div>

            <h3 class="adm-section-title" style="margin-top: var(--space-4)">Redis</h3>
            <p v-if="!c.process.redis.configured" class="adm-state adm-state-muted" data-test="redis-off">Redis is not configured on this deployment; everything above runs in process.</p>
            <template v-else>
              <p class="adm-banner" :class="c.process.redis.reachable ? 'adm-banner-ok' : 'adm-banner-bad'" data-test="redis-status">
                {{ c.process.redis.reachable ? `Reachable (ping ${fmtMs(c.process.redis.ping_ms)})` : 'Not reachable from this worker; callers are running without it.' }}
              </p>
              <div v-if="redisOps.length" class="adm-table-wrap">
                <table class="adm-table">
                  <thead><tr><th scope="col">Operation</th><th scope="col" class="adm-num">Calls</th><th scope="col" class="adm-num">p50</th><th scope="col" class="adm-num">p95</th><th scope="col" class="adm-num">p99</th><th scope="col" class="adm-num">Errors</th><th scope="col" class="adm-num">Skipped (down)</th></tr></thead>
                  <tbody>
                    <tr v-for="[name, o] in redisOps" :key="name">
                      <td class="adm-mono">{{ name }}</td><td class="adm-num">{{ fmtNumber(o.calls) }}</td><td class="adm-num">{{ fmtMs(o.p50_ms) }}</td><td class="adm-num">{{ fmtMs(o.p95_ms) }}</td><td class="adm-num">{{ fmtMs(o.p99_ms) }}</td>
                      <td class="adm-num" :class="{ 'adm-tone-bad': o.errors }">{{ fmtNumber(o.errors) }}</td><td class="adm-num" :class="{ 'adm-tone-warn': o.skipped_down }">{{ fmtNumber(o.skipped_down) }}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </template>
            <ul class="adm-help" style="margin-top: var(--space-3)"><li v-for="l in c.process.limits" :key="l">{{ l }}</li></ul>
          </template>
        </StateBlock>
      </section>
    </template>
  </StateBlock>
</template>

<script setup>
import { computed, onMounted, watch } from 'vue'
import StateBlock from '@/features/admin/components/StateBlock.vue'
import { adminApi } from '@/api/admin'
import { useAsyncData } from '@/composables/useAsyncData'
import { fmtMs, fmtNumber } from '@/utils/adminFormat'
import { fmtRate, stageLabel } from '@/utils/diagFormat'

const props = defineProps({ params: { type: Object, required: true } })
const state = useAsyncData((p) => adminApi.diagCaches(p))
const c = computed(() => state.data.value)
const redisOps = computed(() => Object.entries(c.value?.process?.redis?.ops || {}))

function load() { state.run(props.params) }
watch(() => props.params, load)
onMounted(load)
</script>
