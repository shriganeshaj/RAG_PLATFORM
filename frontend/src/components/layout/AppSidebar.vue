<template>
  <aside class="rail" :class="{ 'is-collapsed': collapsed }" aria-label="Application">
    <div class="rail-brand">
      <BrandMark class="rail-brand-mark" :size="42" />
      <div class="rail-brand-text">
        <div class="rail-brand-name">CONTROL PLANE</div>
        <div class="rail-brand-sub">RAG · MCP · EVAL</div>
      </div>
    </div>

    <TenantSwitcher :tenant-id="auth.user?.tenant_id || ''" :collapsed="collapsed" />

    <SidebarNav />

    <div class="rail-bottom">
      <UserCard
        :user="auth.user"
        :loading="auth.loading"
        :accent="accent"
        :backend-ok="backendOk"
        :collapsed="collapsed"
        @login="router.push('/login')"
        @register="router.push('/register')"
        @logout="handleLogout"
        @account="router.push('/account')"
        @set-accent="(key) => $emit('set-accent', key)"
      />

      <div class="rail-foot">
        <ThemeToggle :theme="theme" @toggle="$emit('toggle-theme')" />
        <button
          type="button" class="rail-collapse" data-test="collapse"
          :aria-label="collapsed ? 'Expand navigation' : 'Collapse navigation'"
          :title="collapsed ? 'Expand navigation' : 'Collapse navigation'" @click="toggleCollapsed"
        >
          <Icon :name="collapsed ? 'chevronsRight' : 'chevronsLeft'" :size="18" />
        </button>
      </div>
    </div>
  </aside>
</template>

<script setup>
import { useRouter } from 'vue-router'
import BrandMark from '@/components/BrandMark.vue'
import Icon from '@/components/Icon.vue'
import SidebarNav from '@/components/layout/SidebarNav.vue'
import TenantSwitcher from '@/components/layout/TenantSwitcher.vue'
import ThemeToggle from '@/components/layout/ThemeToggle.vue'
import UserCard from '@/components/layout/UserCard.vue'
import { useNavCollapsed } from '@/composables/useNavCollapsed'
import { signOutAndLeave } from '@/composables/useSignOut'
import { useAuthStore } from '@/stores/auth'

defineProps({
  theme: { type: String, required: true },
  accent: { type: String, required: true },
  backendOk: { type: Boolean, default: false },
})
defineEmits(['toggle-theme', 'set-accent'])

const router = useRouter()
const auth = useAuthStore()
const { collapsed, toggle: toggleCollapsed } = useNavCollapsed()

function handleLogout() {
  // Always leave: the router guard only runs on navigation, so without this a
  // signed-out visitor stays parked on whatever page they were on.
  return signOutAndLeave(router)
}
</script>

<style scoped>
.rail {
  background: var(--color-surface);
  border-right: 1px solid var(--color-border);
  display: flex;
  flex-direction: column;
  padding: var(--space-5) var(--space-3) var(--space-4);
  position: sticky;
  top: 0;
  z-index: 50;          /* above the canvas: its popovers (tenant, account) open over the page, not under it */
  height: 100vh;
  min-width: 0;
}

.rail-brand {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 0 var(--space-2) var(--space-4);
}
.rail-brand-name { font-size: 13.5px; font-weight: 800; letter-spacing: 0.03em; white-space: nowrap; color: var(--color-text); line-height: 1.2; }
.rail-brand-sub { font-size: 10px; font-weight: 500; letter-spacing: 0.18em; white-space: nowrap; color: var(--color-text-faint); margin-top: 3px; }

.rail-bottom { padding: var(--space-3) 0 0; display: flex; flex-direction: column; gap: var(--space-3); }
.rail-foot { display: flex; align-items: center; justify-content: space-between; padding: 0 var(--space-1); }
.rail-collapse {
  display: grid; place-items: center; width: 34px; height: 34px; border: 0; border-radius: var(--radius-sm);
  background: none; cursor: pointer; color: var(--color-text-muted);
}
.rail-collapse:hover { background: var(--color-surface-sunken); color: var(--color-text); }

/* ── Collapsed: icons only ─────────────────────────────────────────────────── */
.rail.is-collapsed { padding-left: var(--space-2); padding-right: var(--space-2); }
.rail.is-collapsed .rail-brand { justify-content: center; padding-left: 0; padding-right: 0; }
.rail.is-collapsed .rail-brand-text { display: none; }
.rail.is-collapsed :deep(.rail-nav) { padding: 0; }
.rail.is-collapsed :deep(.rail-link) { justify-content: center; padding: 0; }
.rail.is-collapsed :deep(.rail-link-text),
.rail.is-collapsed :deep(.rail-soon) { display: none; }
.rail.is-collapsed :deep(.rail-nav-label) { font-size: 0; padding: var(--space-3) 0 var(--space-1); border-top: 1px solid var(--color-border-subtle); margin-top: var(--space-2); }
.rail.is-collapsed .rail-bottom { padding-left: 0; padding-right: 0; }
.rail.is-collapsed .rail-foot { flex-direction: column; gap: var(--space-2); }
.rail.is-collapsed :deep(.theme-track) { display: none; }
</style>
