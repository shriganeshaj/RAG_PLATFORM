<template>
  <AnalyticsSection>
    <div class="section-title">Feature usage &amp; adoption</div>
    <DataTable>
      <thead>
        <tr><th>Feature</th><th>Usage</th><th>Unique users</th><th>Adoption</th><th></th></tr>
      </thead>
      <tbody>
        <tr v-for="f in features.features || []" :key="f.feature">
          <td class="mono">{{ f.feature }}</td>
          <td class="num">{{ f.usage_count }}</td>
          <td class="num">{{ f.unique_users }}</td>
          <td class="num">{{ f.adoption_percent }}%</td>
          <td class="bar-cell">
            <div class="mini-bar"><div class="mini-fill" :style="{ width: f.adoption_percent + '%' }"></div></div>
          </td>
        </tr>
      </tbody>
    </DataTable>
    <ChartCard title="Feature usage over time" wide>
      <Line v-if="charts.features" :data="charts.features" :options="lineOpts" />
    </ChartCard>

    <div class="section-title">Sessions</div>
    <div class="stat-grid">
      <DataTile label="Total Sessions" :value="sessions.totals.total_sessions" />
      <DataTile label="Active now" :value="sessions.totals.active_sessions" />
      <DataTile label="Avg Duration" :value="fmtDuration(sessions.totals.avg_session_duration_seconds)" raw />
      <DataTile label="Avg Requests / Session" :value="sessions.totals.avg_requests_per_session" />
      <DataTile label="Avg Chats / Session" :value="sessions.totals.avg_chats_per_session" />
    </div>
  </AnalyticsSection>
</template>

<script setup>
import { Line } from 'vue-chartjs'
import { lineOpts } from '@/features/observability/charts'
import { fmtDuration } from '@/features/observability/format'
import AnalyticsSection from './AnalyticsSection.vue'
import ChartCard from './ChartCard.vue'
import DataTable from './DataTable.vue'
import DataTile from './DataTile.vue'

defineProps({
  features: { type: Object, required: true },
  sessions: { type: Object, required: true },
  charts: { type: Object, required: true },
})
</script>

<style scoped>
.bar-cell { width: 110px; }
.mini-bar { background: var(--color-border); border-radius: var(--radius-sm); height: 4px; overflow: hidden; }
.mini-fill { height: 100%; background: var(--color-accent); }
</style>
