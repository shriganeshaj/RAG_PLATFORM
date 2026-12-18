<template>
  <div class="page">
    <div class="page-head">
      <div>
        <h1 class="page-title">My Account</h1>
        <p class="page-sub text-muted">Your profile and your own activity. Only you (or an admin) can see this.</p>
      </div>
      <button class="btn-logout" @click="handleLogout">
        <Icon name="close" :size="15" /> Log out
      </button>
    </div>

    <div v-if="!auth.user" class="loading-block">
      <span class="spinner"></span> Loading your session…
    </div>

    <template v-else>
      <div class="profile-card">
        <span class="profile-avatar">{{ initials }}</span>
        <div class="profile-info">
          <div class="profile-name">
            {{ auth.user.display_name || auth.user.email }}
            <span class="tag" :class="isAdmin ? 'tag-admin' : 'tag-user'">{{ isAdmin ? 'admin' : 'user' }}</span>
          </div>
          <div class="profile-email mono">{{ auth.user.email }}</div>
          <div class="profile-meta">
            Member since {{ fmtDate(auth.user.created_at) }} · Last active {{ fmtDateTime(auth.user.last_active_at) }}
          </div>
        </div>
      </div>

      <div v-if="error" class="error-banner"><Icon name="ban" :size="15" /> {{ error }}</div>

      <div class="section-title">Your activity (last 30 days)</div>
      <div v-if="loading" class="loading-block"><span class="spinner"></span> Loading your activity…</div>
      <template v-else-if="detail">
        <div class="stat-grid">
          <DataTile label="Requests" :value="detail.requests?.total_requests" />
          <DataTile label="Sessions" :value="detail.session_count" />
          <DataTile label="Chats" :value="detail.chat_count" />
          <DataTile label="Avg Latency" :value="detail.requests?.avg_latency_ms" unit="ms" />
        </div>

        <div class="section-title">Recent sessions</div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>Started</th><th>Requests</th><th>Chats</th><th>Duration</th></tr></thead>
            <tbody>
              <tr v-for="s in detail.recent_sessions || []" :key="s.session_id">
                <td class="ts">{{ fmtDateTime(s.started_at) }}</td>
                <td class="num">{{ s.request_count }}</td>
                <td class="num">{{ s.chat_count }}</td>
                <td class="num">{{ fmtDuration(s.duration_seconds) }}</td>
              </tr>
              <tr v-if="!(detail.recent_sessions || []).length"><td colspan="4" class="empty">No sessions yet.</td></tr>
            </tbody>
          </table>
        </div>
      </template>
    </template>
  </div>
</template>

<script setup>
import { computed, h, onMounted, ref } from 'vue'
import api from '@/api/client'
import Icon from '@/components/Icon.vue'
import { storeToRefs } from 'pinia'
import { signOutAndLeave } from '@/composables/useSignOut'
import { useAuthStore } from '@/stores/auth'
import { useRouter } from 'vue-router'

const router = useRouter()
const auth = useAuthStore()
const { isAdmin } = storeToRefs(auth)

const DataTile = (props) => h('div', { class: 'data-tile' }, [
  h('div', { class: 'data-tile-label' }, props.label),
  h('div', { class: 'data-tile-value' }, [
    props.value === null || props.value === undefined ? '—' : props.value,
    props.unit ? h('span', { class: 'data-tile-unit' }, props.unit) : null,
  ]),
])
DataTile.props = ['label', 'value', 'unit']

const detail = ref(null)
const loading = ref(false)
const error = ref('')

const initials = computed(() => {
  const source = auth.user?.display_name || auth.user?.email || '?'
  return source.trim().slice(0, 1).toUpperCase()
})

async function load() {
  if (!auth.user) return
  loading.value = true
  error.value = ''
  try {
    const end = new Date()
    const start = new Date(end)
    start.setDate(start.getDate() - 29)
    detail.value = await api.analyticsUser(auth.user.user_id, {
      start_date: start.toISOString().slice(0, 10),
      end_date: end.toISOString().slice(0, 10),
    })
  } catch (e) {
    error.value = e?.response?.data?.detail || 'Could not load your activity.'
  } finally {
    loading.value = false
  }
}

function handleLogout() {
  return signOutAndLeave(router)
}

function fmtDate(iso) {
  return iso ? new Date(iso).toLocaleDateString() : '—'
}
function fmtDateTime(iso) {
  return iso ? new Date(iso).toLocaleString([], { dateStyle: 'short', timeStyle: 'medium' }) : '—'
}
function fmtDuration(seconds) {
  if (!seconds) return '0s'
  const s = Math.round(seconds)
  if (s < 60) return `${s}s`
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`
}

onMounted(load)
</script>

<style scoped>
.page { padding: var(--space-7); max-width: 900px; }
.page-head { display: flex; justify-content: space-between; align-items: flex-start; gap: var(--space-4); margin-bottom: var(--space-5); }
.page-title { font-size: 24px; font-weight: 700; margin: 0 0 4px; }
.page-sub { font-size: 13.5px; margin: 0; }

.profile-card {
  display: flex; align-items: center; gap: var(--space-4);
  background: var(--color-surface); border: 1px solid var(--color-border); border-radius: var(--radius-lg);
  padding: var(--space-5); margin-bottom: var(--space-5);
}
.profile-avatar {
  display: grid; place-items: center; width: 56px; height: 56px; flex-shrink: 0;
  border-radius: var(--radius-full); background: var(--gradient-accent); color: #fff;
  font-size: 20px; font-weight: 700;
}
.profile-name { font-size: 16px; font-weight: 700; color: var(--color-text); display: flex; align-items: center; gap: 8px; }
.profile-email { font-size: 12.5px; color: var(--color-text-muted); margin-top: 2px; }
.profile-meta { font-size: 11.5px; color: var(--color-text-faint); margin-top: 6px; }

.tag {
  display: inline-block; font-size: 9.5px; font-weight: 700; letter-spacing: 0.06em;
  text-transform: uppercase; padding: 2px 7px; border-radius: var(--radius-sm);
}
.tag-admin { background: var(--color-accent-weak); color: var(--color-accent); }
.tag-user { background: var(--color-border); color: var(--color-text-muted); }

.section-title {
  font-size: 11px; font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase;
  color: var(--color-text-muted); margin: var(--space-5) 0 var(--space-3);
}
.stat-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: var(--space-2); margin-bottom: var(--space-4); }
.data-tile { background: var(--color-surface); border: 1px solid var(--color-border); border-radius: var(--radius-md); padding: var(--space-3); }
.data-tile-label { font-size: 10.5px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.08em; color: var(--color-text-muted); margin-bottom: var(--space-2); }
.data-tile-value { font-family: var(--font-mono); font-size: 28px; font-weight: 700; color: var(--color-data); line-height: 1; }
.data-tile-unit { font-family: var(--font-mono); font-size: 11px; font-weight: 400; color: var(--color-text-faint); margin-left: 4px; }

.table-wrap { overflow-x: auto; border: 1px solid var(--color-border); border-radius: var(--radius-md); background: var(--color-surface); }
.data-table { width: 100%; border-collapse: collapse; font-size: 12px; }
.data-table th {
  text-align: left; padding: 8px 10px; font-size: 10px; font-weight: 700;
  letter-spacing: 0.06em; text-transform: uppercase; color: var(--color-text-muted);
  border-bottom: 1px solid var(--color-border);
}
.data-table td { padding: 7px 10px; border-bottom: 1px solid var(--color-border-subtle); }
.data-table tr:last-child td { border-bottom: none; }
.num { font-family: var(--font-mono); font-weight: 600; text-align: right; }
.ts { font-size: 11px; color: var(--color-text-muted); white-space: nowrap; }
.empty { text-align: center; color: var(--color-text-faint); padding: var(--space-4); font-style: italic; }

.btn-logout {
  display: inline-flex; align-items: center; gap: 6px;
  background: var(--color-surface); border: 1px solid var(--color-block-line);
  color: var(--color-block); border-radius: var(--radius-sm);
  padding: 8px 14px; font-size: 12.5px; font-weight: 600; cursor: pointer;
}
.btn-logout:hover { background: var(--color-block-dim); }

.error-banner {
  display: flex; align-items: center; gap: var(--space-3);
  padding: var(--space-3) var(--space-4); margin-bottom: var(--space-4);
  background: var(--color-block-dim); border: 1px solid var(--color-block-line);
  border-radius: var(--radius-md); font-size: 12.5px; color: var(--color-text);
}
.loading-block { display: flex; align-items: center; gap: var(--space-3); padding: var(--space-6); color: var(--color-text-muted); font-size: 13px; }
.spinner { width: 14px; height: 14px; border: 2px solid var(--color-border); border-top-color: var(--color-accent); border-radius: 50%; animation: spin 0.7s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
</style>
