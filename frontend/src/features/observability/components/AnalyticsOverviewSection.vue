<template>
  <AnalyticsSection>
    <div class="section-title">Users</div>
    <div class="stat-grid">
      <DataTile label="Total Users" :value="ov.users.total_users" />
      <DataTile label="Active (range)" :value="ov.users.active_users" />
      <DataTile label="DAU" :value="ov.users.dau" hint="Active in the last 24h" />
      <DataTile label="WAU" :value="ov.users.wau" hint="Active in the last 7 days" />
      <DataTile label="MAU" :value="ov.users.mau" hint="Active in the last 30 days" />
      <DataTile label="New Users" :value="ov.users.new_users" />
      <DataTile label="Returning" :value="ov.users.returning_users" />
    </div>

    <div class="section-title">Traffic &amp; Reliability</div>
    <div class="stat-grid">
      <DataTile label="Total Requests" :value="ov.requests.total_requests" />
      <DataTile label="Succeeded" :value="ov.requests.successful_requests" />
      <DataTile label="Failed" :value="ov.requests.failed_requests" :tone="ov.requests.failed_requests ? 'warn' : ''" />
      <DataTile label="Success Rate" :value="ov.requests.success_rate" unit="%" :tone="successTone" />
      <DataTile label="Error Rate" :value="ov.requests.error_rate" unit="%" :tone="ov.requests.error_rate > 5 ? 'bad' : ''" />
      <DataTile label="Avg Latency" :value="ov.requests.avg_latency_ms" unit="ms" />
      <DataTile label="Total Sessions" :value="ov.sessions.total_sessions" />
      <DataTile label="Total Chats" :value="ov.sessions.total_chats" />
    </div>

    <div class="chart-grid">
      <ChartCard title="Requests over time">
        <Line v-if="charts.requests" :data="charts.requests" :options="lineOpts" />
      </ChartCard>
      <ChartCard title="Active users over time">
        <Line v-if="charts.activeUsers" :data="charts.activeUsers" :options="lineOpts" />
      </ChartCard>
      <ChartCard title="Sessions over time">
        <Bar v-if="charts.sessions" :data="charts.sessions" :options="barOpts" />
      </ChartCard>
      <ChartCard title="Errors over time">
        <Bar v-if="charts.errors" :data="charts.errors" :options="barOpts" />
      </ChartCard>
    </div>
  </AnalyticsSection>
</template>

<script setup>
import { computed } from 'vue'
import { Bar, Line } from 'vue-chartjs'
import { barOpts, lineOpts } from '@/features/observability/charts'
import AnalyticsSection from './AnalyticsSection.vue'
import ChartCard from './ChartCard.vue'
import DataTile from './DataTile.vue'

const props = defineProps({
  ov: { type: Object, required: true },
  charts: { type: Object, required: true },
})

const successTone = computed(() => {
  const rate = props.ov.requests?.success_rate
  if (rate === undefined || rate === null) return ''
  return rate >= 99 ? 'good' : rate >= 95 ? '' : 'warn'
})
</script>
