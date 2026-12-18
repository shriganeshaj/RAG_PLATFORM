<template>
  <AnalyticsSection>
    <div class="stat-grid">
      <DataTile label="Total" :value="rq.totals.total_requests" />
      <DataTile label="Succeeded" :value="rq.totals.successful_requests" />
      <DataTile label="Failed" :value="rq.totals.failed_requests" :tone="rq.totals.failed_requests ? 'warn' : ''" />
      <DataTile label="Success Rate" :value="rq.totals.success_rate" unit="%" />
      <DataTile label="Error Rate" :value="rq.totals.error_rate" unit="%" />
      <DataTile label="Avg" :value="rq.totals.avg_latency_ms" unit="ms" />
      <DataTile label="P50" :value="rq.totals.p50_latency_ms" unit="ms" />
      <DataTile label="P95" :value="rq.totals.p95_latency_ms" unit="ms" />
      <DataTile label="P99" :value="rq.totals.p99_latency_ms" unit="ms" />
      <DataTile label="Req / min" :value="rq.totals.requests_per_minute" />
    </div>

    <div class="chart-grid">
      <ChartCard title="Requests over time">
        <Line v-if="charts.requests" :data="charts.requests" :options="lineOpts" />
      </ChartCard>
      <ChartCard title="Latency over time (avg ms)">
        <Line v-if="charts.latency" :data="charts.latency" :options="lineOpts" />
      </ChartCard>
      <ChartCard title="Requests by endpoint">
        <Bar v-if="charts.byEndpoint" :data="charts.byEndpoint" :options="hBarOpts" />
      </ChartCard>
      <ChartCard title="Requests by status code">
        <Bar v-if="charts.byStatus" :data="charts.byStatus" :options="barOpts" />
      </ChartCard>
    </div>

    <div class="section-title">Endpoint performance</div>
    <div class="callout" v-if="endpoints.slowest_endpoint">
      Slowest endpoint: <strong class="mono">{{ endpoints.slowest_endpoint.endpoint }}</strong>
      (P95 {{ endpoints.slowest_endpoint.p95_latency_ms }}ms)
      <template v-if="endpoints.most_errors_endpoint">
        · Most errors: <strong class="mono">{{ endpoints.most_errors_endpoint.endpoint }}</strong>
        ({{ endpoints.most_errors_endpoint.failure_count }})
      </template>
    </div>
    <DataTable>
      <thead>
        <tr>
          <th>Endpoint</th><th>Count</th><th>Errors</th><th>Error %</th>
          <th>Avg</th><th>P50</th><th>P95</th><th>P99</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="e in endpoints.endpoints || []" :key="e.endpoint">
          <td class="mono">{{ e.endpoint }}</td>
          <td class="num">{{ e.request_count }}</td>
          <td class="num">{{ e.failure_count }}</td>
          <td class="num" :class="{ bad: e.error_rate > 5 }">{{ e.error_rate }}%</td>
          <td class="num">{{ e.avg_latency_ms }}</td>
          <td class="num">{{ e.p50_latency_ms }}</td>
          <td class="num">{{ e.p95_latency_ms }}</td>
          <td class="num">{{ e.p99_latency_ms }}</td>
        </tr>
      </tbody>
    </DataTable>

    <div class="section-title">Slowest individual requests</div>
    <DataTable>
      <thead>
        <tr><th>Latency</th><th>Endpoint</th><th>Status</th><th>User</th><th>When</th><th>Trace</th></tr>
      </thead>
      <tbody>
        <tr v-for="r in rq.slowest_requests || []" :key="r.request_id">
          <td class="num bad">{{ r.latency_ms }}ms</td>
          <td class="mono">{{ r.method }} {{ r.endpoint }}</td>
          <td class="num">{{ r.status_code }}</td>
          <td class="mono small">{{ r.user_id || '—' }}</td>
          <td class="ts">{{ fmtDateTime(r.timestamp) }}</td>
          <td><TraceLink :trace-id="r.trace_id" /></td>
        </tr>
      </tbody>
    </DataTable>
  </AnalyticsSection>
</template>

<script setup>
import { Bar, Line } from 'vue-chartjs'
import { barOpts, hBarOpts, lineOpts } from '@/features/observability/charts'
import { fmtDateTime } from '@/features/observability/format'
import AnalyticsSection from './AnalyticsSection.vue'
import ChartCard from './ChartCard.vue'
import DataTable from './DataTable.vue'
import DataTile from './DataTile.vue'
import TraceLink from './TraceLink.vue'

defineProps({
  rq: { type: Object, required: true },
  endpoints: { type: Object, required: true },
  charts: { type: Object, required: true },
})
</script>

<style scoped>
.callout {
  font-size: 12px; color: var(--color-text-muted); padding: var(--space-2) var(--space-3);
  background: var(--color-surface-sunken); border-left: 2px solid var(--color-accent);
  border-radius: var(--radius-sm); margin-bottom: var(--space-3);
}
</style>
