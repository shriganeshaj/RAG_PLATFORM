<template>
  <AnalyticsSection>
    <div class="section-title">Pipeline latency (aggregate)</div>
    <div class="stat-grid">
      <DataTile label="API P95" :value="rq.totals.p95_latency_ms" unit="ms" />
      <DataTile label="Retrieval" :value="rag.stage_latency?.avg_retrieval_ms" unit="ms" />
      <DataTile label="Reranking" :value="rag.stage_latency?.avg_rerank_ms" unit="ms" />
      <DataTile label="LLM Generation" :value="rag.stage_latency?.avg_generation_ms" unit="ms" />
      <DataTile label="Evaluation" :value="rag.stage_latency?.avg_evaluation_ms" unit="ms" />
      <DataTile label="Throughput" :value="rq.totals.requests_per_minute" unit="/min" />
    </div>

    <div class="section-title">RAG &amp; LLM aggregates</div>
    <div class="stat-grid">
      <DataTile label="Queries" :value="rag.query_count" />
      <DataTile label="Answers" :value="rag.answers_generated" />
      <DataTile label="Answers Failed" :value="rag.answers_failed" :tone="rag.answers_failed ? 'warn' : ''" />
      <DataTile label="Success Rate" :value="rag.success_rate" unit="%" />
      <DataTile label="Chats Completed" :value="rag.chats_completed" />
      <DataTile label="Rerank Usage" :value="rag.stage_latency?.rerank_usage_percent" unit="%" />
      <DataTile label="Avg Retrieved" :value="rag.stage_latency?.avg_retrieved_count" />
    </div>
    <p class="fine-print">{{ rag.note }}</p>

    <div class="section-title">Telemetry layer</div>
    <div class="stat-grid" v-if="health.telemetry">
      <DataTile label="Writer" :value="health.telemetry.running ? 'running' : 'stopped'" raw
                :tone="health.telemetry.running ? '' : 'bad'" />
      <DataTile label="Queue Depth" :value="health.telemetry.queue_depth" />
      <DataTile label="Written" :value="health.telemetry.written" />
      <DataTile label="Dropped" :value="health.telemetry.dropped"
                :tone="health.telemetry.dropped ? 'warn' : ''" />
      <DataTile label="Failed Flushes" :value="health.telemetry.failed_flushes"
                :tone="health.telemetry.failed_flushes ? 'bad' : ''" />
    </div>
    <p v-if="health.telemetry?.last_error" class="fine-print bad">
      Last telemetry error: {{ health.telemetry.last_error }}
    </p>
    <p class="fine-print">
      Infrastructure metrics (CPU, memory, GPU, concurrency) are not collected here —
      point a Prometheus node/GPU exporter at the host rather than duplicating
      infrastructure monitoring in the application.
    </p>
  </AnalyticsSection>
</template>

<script setup>
import AnalyticsSection from './AnalyticsSection.vue'
import DataTile from './DataTile.vue'

defineProps({
  rq: { type: Object, required: true },
  rag: { type: Object, required: true },
  health: { type: Object, required: true },
})
</script>

<style scoped>
.fine-print { font-size: 11px; color: var(--color-text-faint); margin: 0 0 var(--space-4); line-height: 1.5; max-width: 800px; }
.bad { color: var(--color-block); }
</style>
