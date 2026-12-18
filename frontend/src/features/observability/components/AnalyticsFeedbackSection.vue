<template>
  <AnalyticsSection>
    <div class="stat-grid">
      <DataTile label="Total Feedback" :value="feedback.totals.total_feedback" />
      <DataTile label="Positive" :value="feedback.totals.positive_feedback" tone="good" />
      <DataTile label="Negative" :value="feedback.totals.negative_feedback"
                :tone="feedback.totals.negative_feedback ? 'warn' : ''" />
      <DataTile label="Positive %" :value="feedback.totals.positive_percent" unit="%" />
      <DataTile label="Negative %" :value="feedback.totals.negative_percent" unit="%" />
      <DataTile label="Feedback Rate" :value="feedback.totals.feedback_rate" unit="%"
                hint="Share of generated answers that received feedback" />
    </div>

    <ChartCard title="Feedback over time" wide>
      <Bar v-if="charts.feedback" :data="charts.feedback" :options="stackedBarOpts" />
    </ChartCard>

    <div class="section-title">Recent feedback — drill through to Langfuse</div>
    <DataTable>
      <thead>
        <tr><th>When</th><th>Rating</th><th>Comment</th><th>User</th><th>Request</th><th>Trace</th></tr>
      </thead>
      <tbody>
        <tr v-for="f in feedback.recent || []" :key="f.feedback_id">
          <td class="ts">{{ fmtDateTime(f.timestamp) }}</td>
          <td>
            <span class="tag" :class="f.is_positive ? 'tag-good' : 'tag-bad'">
              {{ f.is_positive ? 'positive' : 'negative' }} ({{ f.rating }})
            </span>
          </td>
          <td class="msg" :title="f.feedback">{{ f.feedback || '—' }}</td>
          <td class="mono small">{{ f.user_id || '—' }}</td>
          <td class="mono small">{{ f.request_id || '—' }}</td>
          <td><TraceLink :trace-id="f.trace_id" :url="f.langfuse_url" /></td>
        </tr>
        <tr v-if="!(feedback.recent || []).length"><td colspan="6" class="empty">No feedback in this range.</td></tr>
      </tbody>
    </DataTable>
  </AnalyticsSection>
</template>

<script setup>
import { Bar } from 'vue-chartjs'
import { stackedBarOpts } from '@/features/observability/charts'
import { fmtDateTime } from '@/features/observability/format'
import AnalyticsSection from './AnalyticsSection.vue'
import ChartCard from './ChartCard.vue'
import DataTable from './DataTable.vue'
import DataTile from './DataTile.vue'
import TraceLink from './TraceLink.vue'

defineProps({
  feedback: { type: Object, required: true },
  charts: { type: Object, required: true },
})
</script>
