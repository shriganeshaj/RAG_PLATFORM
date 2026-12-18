<template>
  <div class="page">
    <AnalyticsHeader :loading="loading" @refresh="loadAll" />

    <DateRangeBar
      :presets="PRESETS" :active-preset="activePreset"
      v-model:start-date="startDate" v-model:end-date="endDate"
      @preset="selectPreset" @custom="onCustomRange"
    />

    <!-- Analytics is admin-gated; surface that instead of showing an empty page. -->
    <div v-if="forbidden" class="error-banner">
      <Icon name="shield" :size="15" />
      <span>Analytics requires admin access. Sign in with an administrator account to view this page.</span>
    </div>
    <div v-else-if="error" class="error-banner"><Icon name="ban" :size="15" /> {{ error }}</div>

    <SectionTabs :sections="SECTIONS" :active="section" @select="section = $event" />

    <div v-if="loading && !overview" class="loading-block">
      <span class="spinner"></span> Loading analytics…
    </div>

    <template v-else>
      <AnalyticsOverviewSection v-show="section === 'overview'" :ov="ov" :charts="charts" />
      <AnalyticsUsersSection
        v-show="section === 'users'" :ov="ov" :users="users" :charts="charts" @select="openUser"
      />
      <AnalyticsRequestsSection
        v-show="section === 'requests'" :rq="rq" :endpoints="endpoints" :charts="charts"
      />
      <AnalyticsFeaturesSection
        v-show="section === 'features'" :features="features" :sessions="sessions" :charts="charts"
      />
      <AnalyticsHealthSection v-show="section === 'health'" :rq="rq" :rag="rag" :health="health" />
      <AnalyticsErrorsSection v-show="section === 'errors'" :errors="errors" :charts="charts" />
      <AnalyticsFeedbackSection v-show="section === 'feedback'" :feedback="feedback" :charts="charts" />
      <AnalyticsActivitySection v-show="section === 'activity'" :activity="activity" />
    </template>

    <UserDrawer v-if="selectedUser" :user="selectedUser" @close="closeUser" />
  </div>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import Icon from '@/components/Icon.vue'
import AnalyticsActivitySection from '@/features/observability/components/AnalyticsActivitySection.vue'
import AnalyticsErrorsSection from '@/features/observability/components/AnalyticsErrorsSection.vue'
import AnalyticsFeaturesSection from '@/features/observability/components/AnalyticsFeaturesSection.vue'
import AnalyticsFeedbackSection from '@/features/observability/components/AnalyticsFeedbackSection.vue'
import AnalyticsHeader from '@/features/observability/components/AnalyticsHeader.vue'
import AnalyticsHealthSection from '@/features/observability/components/AnalyticsHealthSection.vue'
import AnalyticsOverviewSection from '@/features/observability/components/AnalyticsOverviewSection.vue'
import AnalyticsRequestsSection from '@/features/observability/components/AnalyticsRequestsSection.vue'
import AnalyticsUsersSection from '@/features/observability/components/AnalyticsUsersSection.vue'
import DateRangeBar from '@/features/observability/components/DateRangeBar.vue'
import SectionTabs from '@/features/observability/components/SectionTabs.vue'
import UserDrawer from '@/features/observability/components/UserDrawer.vue'
import { useAnalyticsData } from '@/features/observability/composables/useAnalyticsData'
import { PRESETS, useDateRange } from '@/features/observability/composables/useDateRange'

const SECTIONS = [
  { key: 'overview', label: 'Overview', icon: 'gauge' },
  { key: 'users', label: 'Users', icon: 'chat' },
  { key: 'requests', label: 'Requests', icon: 'activity' },
  { key: 'features', label: 'Features', icon: 'layers' },
  { key: 'health', label: 'System Health', icon: 'shield' },
  { key: 'errors', label: 'Errors', icon: 'ban' },
  { key: 'feedback', label: 'Feedback', icon: 'sparkle' },
  { key: 'activity', label: 'Activity', icon: 'inbox' },
]

const section = ref('overview')

const { activePreset, startDate, endDate, params, applyPreset, markCustom } = useDateRange()
const {
  loading, error, forbidden, selectedUser,
  overview, users, rq, sessions, features, errors, feedback, endpoints, activity, rag, health,
  ov, charts, loadAll, openUser, closeUser,
} = useAnalyticsData(params)

function selectPreset(key) {
  applyPreset(key)
  loadAll()
}

function onCustomRange() {
  markCustom()
  loadAll()
}

onMounted(() => selectPreset('7d'))
</script>

<style scoped>
.page { padding: var(--space-7); max-width: 1180px; }

.error-banner {
  display: flex; align-items: center; gap: var(--space-3); flex-wrap: wrap;
  padding: var(--space-3) var(--space-4); margin-bottom: var(--space-4);
  background: var(--color-block-dim); border: 1px solid var(--color-block-line);
  border-radius: var(--radius-md); font-size: 12.5px; color: var(--color-text);
}
.loading-block { display: flex; align-items: center; gap: var(--space-3); padding: var(--space-6); color: var(--color-text-muted); font-size: 13px; }
.spinner { width: 14px; height: 14px; border: 2px solid var(--color-border); border-top-color: var(--color-accent); border-radius: 50%; animation: spin 0.7s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
</style>
