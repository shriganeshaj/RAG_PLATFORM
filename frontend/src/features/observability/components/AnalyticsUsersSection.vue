<template>
  <AnalyticsSection>
    <div class="stat-grid">
      <DataTile label="DAU" :value="ov.users.dau" />
      <DataTile label="WAU" :value="ov.users.wau" />
      <DataTile label="MAU" :value="ov.users.mau" />
      <DataTile label="New" :value="ov.users.new_users" />
      <DataTile label="Returning" :value="ov.users.returning_users" />
      <DataTile label="Inactive" :value="ov.users.inactive_users" />
    </div>

    <ChartCard title="User activity trend" wide>
      <Line v-if="charts.activeUsers" :data="charts.activeUsers" :options="lineOpts" />
    </ChartCard>

    <div class="two-col">
      <div>
        <div class="section-title">Top users by requests</div>
        <RankTable
          :rows="users.top_by_requests || []" value-key="request_count"
          @select="emit('select', $event)"
        />
      </div>
      <div>
        <div class="section-title">Top users by sessions</div>
        <RankTable
          :rows="users.top_by_sessions || []" value-key="session_count"
          @select="emit('select', $event)"
        />
      </div>
    </div>

    <div class="section-title">All users</div>
    <DataTable>
      <thead>
        <tr>
          <th>User</th><th>Requests</th><th>Sessions</th>
          <th>Registered</th><th>Last active</th><th></th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="u in users.users || []" :key="u.user_id">
          <td>
            <span class="user-email">{{ u.email || u.user_id }}</span>
            <span v-if="u.is_admin" class="tag tag-admin">admin</span>
          </td>
          <td class="num">{{ u.request_count }}</td>
          <td class="num">{{ u.session_count }}</td>
          <td class="ts">{{ fmtDate(u.created_at) }}</td>
          <td class="ts">{{ fmtDateTime(u.last_active_at) }}</td>
          <td><button class="btn-link" @click="emit('select', u)">Drill down</button></td>
        </tr>
        <tr v-if="!(users.users || []).length"><td colspan="6" class="empty">No users yet.</td></tr>
      </tbody>
    </DataTable>
  </AnalyticsSection>
</template>

<script setup>
import { Line } from 'vue-chartjs'
import { lineOpts } from '@/features/observability/charts'
import { fmtDate, fmtDateTime } from '@/features/observability/format'
import AnalyticsSection from './AnalyticsSection.vue'
import ChartCard from './ChartCard.vue'
import DataTable from './DataTable.vue'
import DataTile from './DataTile.vue'
import RankTable from './RankTable.vue'

defineProps({
  ov: { type: Object, required: true },
  users: { type: Object, required: true },
  charts: { type: Object, required: true },
})
const emit = defineEmits(['select'])
</script>

<style scoped>
.user-email { font-weight: 600; }
</style>
