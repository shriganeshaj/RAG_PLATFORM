<template>
  <AnalyticsSection>
    <div class="stat-grid">
      <DataTile label="Total Errors" :value="errors.totals.total_errors"
                :tone="errors.totals.total_errors ? 'warn' : ''" />
      <DataTile label="Error Rate" :value="errors.totals.error_rate" unit="%"
                :tone="errors.totals.error_rate > 5 ? 'bad' : ''" />
    </div>

    <div class="chart-grid">
      <ChartCard title="Errors over time">
        <Bar v-if="charts.errors" :data="charts.errors" :options="barOpts" />
      </ChartCard>
      <ChartCard title="Errors by type">
        <Bar v-if="charts.errorsByType" :data="charts.errorsByType" :options="hBarOpts" />
      </ChartCard>
    </div>

    <div class="two-col">
      <div>
        <div class="section-title">Errors by endpoint</div>
        <KeyCountTable :rows="errors.totals.by_endpoint || []" />
      </div>
      <div>
        <div class="section-title">Top recurring errors</div>
        <DataTable>
          <thead><tr><th>Type</th><th>Message</th><th>Count</th><th>Users</th></tr></thead>
          <tbody>
            <tr v-for="(e, i) in errors.top_errors || []" :key="i">
              <td><span class="tag">{{ e.error_type }}</span></td>
              <td class="msg" :title="e.message">{{ e.message }}</td>
              <td class="num">{{ e.count }}</td>
              <td class="num">{{ e.affected_users }}</td>
            </tr>
            <tr v-if="!(errors.top_errors || []).length"><td colspan="4" class="empty">No errors. </td></tr>
          </tbody>
        </DataTable>
      </div>
    </div>

    <div class="section-title">Recent errors — drill through to Langfuse</div>
    <DataTable>
      <thead>
        <tr><th>When</th><th>Type</th><th>Endpoint</th><th>Message</th><th>User</th><th>Request</th><th>Trace</th></tr>
      </thead>
      <tbody>
        <tr v-for="e in errors.recent || []" :key="e.error_id">
          <td class="ts">{{ fmtDateTime(e.timestamp) }}</td>
          <td><span class="tag" :class="'sev-' + (e.severity || '').toLowerCase()">{{ e.error_type }}</span></td>
          <td class="mono small">{{ e.endpoint }}</td>
          <td class="msg" :title="e.message">{{ e.message }}</td>
          <td class="mono small">{{ e.user_id || '—' }}</td>
          <td class="mono small">{{ e.request_id || '—' }}</td>
          <td><TraceLink :trace-id="e.trace_id" :url="e.langfuse_url" /></td>
        </tr>
        <tr v-if="!(errors.recent || []).length"><td colspan="7" class="empty">No errors in this range.</td></tr>
      </tbody>
    </DataTable>
  </AnalyticsSection>
</template>

<script setup>
import { Bar } from 'vue-chartjs'
import { barOpts, hBarOpts } from '@/features/observability/charts'
import { fmtDateTime } from '@/features/observability/format'
import AnalyticsSection from './AnalyticsSection.vue'
import ChartCard from './ChartCard.vue'
import DataTable from './DataTable.vue'
import DataTile from './DataTile.vue'
import KeyCountTable from './KeyCountTable.vue'
import TraceLink from './TraceLink.vue'

defineProps({
  errors: { type: Object, required: true },
  charts: { type: Object, required: true },
})
</script>
