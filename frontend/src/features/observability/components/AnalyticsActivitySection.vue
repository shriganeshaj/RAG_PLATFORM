<template>
  <AnalyticsSection>
    <div class="section-title">Event totals</div>
    <DataTable>
      <thead><tr><th>Event</th><th>Count</th><th>Unique users</th></tr></thead>
      <tbody>
        <tr v-for="e in activity.totals || []" :key="e.event_type">
          <td class="mono">{{ e.event_type }}</td>
          <td class="num">{{ e.count }}</td>
          <td class="num">{{ e.unique_users }}</td>
        </tr>
      </tbody>
    </DataTable>

    <div class="section-title">Recent activity</div>
    <DataTable>
      <thead><tr><th>When</th><th>Event</th><th>Feature</th><th>User</th><th>Detail</th><th>Trace</th></tr></thead>
      <tbody>
        <tr v-for="e in activity.events || []" :key="e.event_id">
          <td class="ts">{{ fmtDateTime(e.timestamp) }}</td>
          <td class="mono small">{{ e.event_type }}</td>
          <td class="mono small">{{ e.feature || '—' }}</td>
          <td class="mono small">{{ e.user_id || '—' }}</td>
          <td class="msg" :title="e.event_data">{{ e.event_data || '—' }}</td>
          <td><TraceLink :trace-id="e.trace_id" :url="e.langfuse_url" /></td>
        </tr>
      </tbody>
    </DataTable>
  </AnalyticsSection>
</template>

<script setup>
import { fmtDateTime } from '@/features/observability/format'
import AnalyticsSection from './AnalyticsSection.vue'
import DataTable from './DataTable.vue'
import TraceLink from './TraceLink.vue'

defineProps({
  activity: { type: Object, required: true },
})
</script>
