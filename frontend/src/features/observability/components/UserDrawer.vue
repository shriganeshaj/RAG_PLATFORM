<template>
  <div class="drawer-backdrop" @click.self="emit('close')">
    <!-- ── User drill-down panel ──────────────────────────────────────────── -->
    <div class="drawer">
      <div class="drawer-head">
        <div>
          <div class="drawer-title">{{ user.email || user.user_id }}</div>
          <div class="drawer-sub mono">{{ user.user_id }}</div>
        </div>
        <button class="icon-btn" @click="emit('close')"><Icon name="close" :size="16" /></button>
      </div>
      <div class="drawer-body">
        <div class="stat-grid">
          <DataTile label="Requests" :value="user.requests?.total_requests" />
          <DataTile label="Sessions" :value="user.session_count" />
          <DataTile label="Chats" :value="user.chat_count" />
          <DataTile label="Documents" :value="user.document_upload_count" />
          <DataTile label="Feedback" :value="user.feedback_count" />
          <DataTile label="Errors" :value="user.error_count" :tone="user.error_count ? 'warn' : ''" />
          <DataTile label="Avg Latency" :value="user.requests?.avg_latency_ms" unit="ms" />
          <DataTile label="Last Active" :value="fmtDateTime(user.last_active_at)" raw />
        </div>

        <div class="section-title">Features used</div>
        <KeyCountTable
          :rows="(user.features || []).map(f => ({ key: f.feature, count: f.count }))"
        />

        <div class="section-title">Recent activity</div>
        <DataTable>
          <thead><tr><th>When</th><th>Event</th><th>Trace</th></tr></thead>
          <tbody>
            <tr v-for="e in user.recent_activity || []" :key="e.event_id">
              <td class="ts">{{ fmtDateTime(e.timestamp) }}</td>
              <td class="mono small">{{ e.event_type }}</td>
              <td><TraceLink :trace-id="e.trace_id" /></td>
            </tr>
            <tr v-if="!(user.recent_activity || []).length">
              <td colspan="3" class="empty">No activity in this range.</td>
            </tr>
          </tbody>
        </DataTable>
      </div>
    </div>
  </div>
</template>

<script setup>
import Icon from '@/components/Icon.vue'
import { fmtDateTime } from '@/features/observability/format'
import DataTable from './DataTable.vue'
import DataTile from './DataTile.vue'
import KeyCountTable from './KeyCountTable.vue'
import TraceLink from './TraceLink.vue'

defineProps({
  user: { type: Object, required: true },
})
const emit = defineEmits(['close'])
</script>

<style scoped>
.drawer-backdrop { position: fixed; inset: 0; background: rgba(0,0,0,0.45); display: flex; justify-content: flex-end; z-index: 50; }
.drawer { width: min(720px, 94vw); height: 100%; background: var(--color-bg); border-left: 1px solid var(--color-border); display: flex; flex-direction: column; }
.drawer-head { display: flex; justify-content: space-between; align-items: flex-start; padding: var(--space-4); border-bottom: 1px solid var(--color-border); }
.drawer-title { font-size: 15px; font-weight: 700; }
.drawer-sub { font-size: 11px; color: var(--color-text-faint); margin-top: 2px; }
.drawer-body { padding: var(--space-4); overflow-y: auto; }
.icon-btn { background: none; border: none; cursor: pointer; color: var(--color-text-muted); padding: 4px; border-radius: var(--radius-sm); }
.icon-btn:hover { color: var(--color-text); background: var(--color-surface-sunken); }

.section-title {
  font-size: 11px; font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase;
  color: var(--color-text-muted); margin: var(--space-5) 0 var(--space-3);
}
.stat-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: var(--space-2); margin-bottom: var(--space-4); }
</style>
