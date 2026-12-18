<template>
  <nav class="rail-nav" aria-label="Primary">
    <template v-for="section in sections" :key="section.label || 'main'">
      <div v-if="section.label" class="rail-nav-label">{{ section.label }}</div>
      <template v-for="item in section.items" :key="item.label">
        <RouterLink
          v-if="item.to && !item.disabled"
          :to="item.to" class="rail-link" :active-class="item.exact ? '' : 'rail-link-active'"
          :exact-active-class="item.exact ? 'rail-link-active' : ''" :title="item.label"
        >
          <span class="rail-link-icon"><Icon :name="item.icon" :size="18" :stroke-width="1.6" /></span>
          <span class="rail-link-text">{{ item.label }}</span>
        </RouterLink>
        <!-- A destination the platform has not built (or that this role may not open):
             shown so the navigation reads complete, but it does not pretend to go anywhere. -->
        <span
          v-else class="rail-link rail-link-disabled" role="link" aria-disabled="true"
          :title="item.hint || 'Not available yet'"
        >
          <span class="rail-link-icon"><Icon :name="item.icon" :size="18" :stroke-width="1.6" /></span>
          <span class="rail-link-text">{{ item.label }}</span>
          <span v-if="item.soon" class="rail-soon">Soon</span>
        </span>
      </template>
    </template>
  </nav>
</template>

<script setup>
import { computed } from 'vue'
import { storeToRefs } from 'pinia'
import Icon from '@/components/Icon.vue'
import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()
const { isAdmin, isSuperAdmin } = storeToRefs(auth)

const sections = computed(() => [
  {
    label: '',
    items: [
      { to: '/chat', icon: 'chat', label: 'Query' },
      { to: '/collections', icon: 'layers', label: 'Collections' },
      { to: '/traces', icon: 'activity', label: 'Traces' },
      { to: '/metrics', icon: 'chart', label: 'Metrics' },
      { to: '/eval-compare', icon: 'checkCircle', label: 'Evaluation' },
      { to: '/mcp', icon: 'shield', label: 'Guardrails' },
    ],
  },
  // Admin-only. These open the admin pages, which render inside this same shell with their own
  // sections as tabs.
  ...(isAdmin.value ? [{
    label: 'Admin',
    items: [
      { to: '/admin/users', icon: 'user', label: 'Users' },
      { icon: 'building', label: 'Tenants', soon: true, hint: 'Tenant management is not available yet' },
      { icon: 'key', label: 'API Keys', soon: true, hint: 'API keys are not available yet' },
      { to: '/admin/audit', icon: 'clipboardList', label: 'Audit Logs' },
      isSuperAdmin.value
        ? { to: '/admin/config', icon: 'settings', label: 'Settings' }
        : { icon: 'settings', label: 'Settings', hint: 'Platform administrators only' },
      { to: '/admin', icon: 'pulse', label: 'System Health', exact: true },
    ],
  }] : []),
])
</script>

<style scoped>
.rail-nav {
  display: flex;
  flex-direction: column;
  gap: 2px;
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 0 var(--space-2);
}

.rail-nav-label {
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.14em;
  text-transform: uppercase;
  color: var(--color-text-faint);
  padding: var(--space-5) var(--space-3) var(--space-2);
}

.rail-link {
  display: flex;
  align-items: center;
  gap: 12px;
  height: 42px;
  padding: 0 var(--space-3);
  border-radius: var(--radius-md);
  text-decoration: none;
  color: var(--color-text-muted);
  font-size: 14.5px;
  font-weight: 500;
  transition: background var(--transition-fast), color var(--transition-fast);
}
.rail-link-icon { display: grid; place-items: center; width: 20px; color: var(--color-text-muted); flex-shrink: 0; }
.rail-link-text { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

.rail-link:hover { background: var(--color-surface-sunken); color: var(--color-text); }
.rail-link:hover .rail-link-icon { color: var(--color-text); }

.rail-link-active { background: var(--color-accent-soft); color: var(--color-text); font-weight: 600; }
.rail-link-active .rail-link-icon { color: var(--color-accent); }
.rail-link-active:hover { background: var(--color-accent-soft); }

.rail-link-disabled { cursor: not-allowed; opacity: 0.55; }
.rail-link-disabled:hover { background: transparent; color: var(--color-text-muted); }
.rail-soon {
  margin-left: auto; font-size: 9.5px; font-weight: 700; letter-spacing: 0.06em; text-transform: uppercase;
  padding: 2px 7px; border-radius: var(--radius-full); background: var(--color-surface-sunken); color: var(--color-text-faint);
}
</style>
