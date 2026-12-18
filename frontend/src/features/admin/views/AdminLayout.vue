<template>
  <!-- The admin pages live INSIDE the app: same rail, same canvas, same tokens. This only adds what they
       need on top: a one-line context (that this is administration, and for which scope) and the tabs
       between the admin sections. Sign-out, the account menu and the way back to the app are the rail's. -->
  <div class="adm-root">
    <div class="adm-context">
      <div class="adm-context-left">
        <span class="adm-badge mono" data-test="admin-badge">ADMIN</span>
        <span v-if="caps.loaded" class="adm-scope" :title="scopeTitle" data-test="scope">{{ scopeLabel }}</span>
      </div>
      <nav class="adm-tabs" aria-label="Admin sections">
        <RouterLink
          v-for="item in visibleItems" :key="item.to" :to="item.to"
          class="adm-nav-link" active-class="adm-nav-active" :exact-active-class="item.exact ? 'adm-nav-active' : ''"
          :class="{ 'adm-nav-active': !item.exact && isUnder(item.to) }"
        ><Icon :name="item.icon" :size="15" /><span>{{ item.label }}</span></RouterLink>
        <template v-if="platformLinks.length">
          <span class="adm-tabs-sep" aria-hidden="true"></span>
          <RouterLink v-for="item in platformLinks" :key="item.to" :to="item.to" class="adm-nav-link" active-class="adm-nav-active">
            <Icon :name="item.icon" :size="15" /><span>{{ item.label }}</span>
          </RouterLink>
        </template>
      </nav>
    </div>

    <main class="adm-main" id="admin-main">
      <StateBlock
        v-if="!caps.loaded"
        :loading="caps.loading" :error="caps.error" :has-data="false"
        loading-text="Checking your permissions…" @retry="caps.load(true)"
      />
      <RouterView v-else />
    </main>
  </div>
</template>

<script setup>
import { computed, onMounted } from 'vue'
import { RouterLink, RouterView, useRoute } from 'vue-router'
import { storeToRefs } from 'pinia'
import Icon from '@/components/Icon.vue'
import StateBlock from '@/features/admin/components/StateBlock.vue'
import { useAdminCapsStore } from '@/stores/adminCaps'
import '@/features/admin/admin.css'

const caps = useAdminCapsStore()
const { isPlatformScope } = storeToRefs(caps)
const { can } = caps
const route = useRoute()

// What each section needs. Only presentation: the endpoint behind each page
// enforces the same rule on its own.
const ITEMS = [
  { to: '/admin', label: 'Overview', icon: 'gauge', exact: true },
  { to: '/admin/users', label: 'Users', icon: 'user', needs: 'manage_users' },
  { to: '/admin/documents', label: 'Documents', icon: 'folder', needs: 'manage_documents' },
  { to: '/admin/rag', label: 'RAG quality & latency', icon: 'activity' },
  { to: '/admin/diagnostics', label: 'Diagnostics', icon: 'pulse' },
  { to: '/admin/audit', label: 'Audit log', icon: 'shield', needs: 'view_audit' },
  { to: '/admin/config', label: 'Configuration', icon: 'sliders', needs: 'view_config' },
]
const PLATFORM = [
  { to: '/admin/analytics', label: 'Product analytics', icon: 'chart' },
  { to: '/admin/usage', label: 'Token usage', icon: 'layers' },
]

const visibleItems = computed(() => ITEMS.filter((i) => !i.needs || can(i.needs)))
const platformLinks = computed(() => (can('view_platform_telemetry') ? PLATFORM : []))
const scopeLabel = computed(() => (isPlatformScope.value ? 'Platform · all tenants' : `Tenant · ${caps.tenantId}`))
const scopeTitle = computed(() =>
  isPlatformScope.value
    ? 'You can see and manage every tenant.'
    : 'Everything here is limited to your tenant.')

// The Overview link is `exact`; the others stay highlighted on their sub-routes.
function isUnder(path) {
  return route.path === path || route.path.startsWith(`${path}/`)
}

onMounted(() => caps.load())
</script>

<style>
/* Same canvas and tokens as every other page: nothing here sets its own palette. */
.adm-root { color: var(--color-text); min-height: 100%; background: var(--color-bg); }
.adm-context {
  position: sticky; top: 0; z-index: 20; display: flex; align-items: center; gap: var(--space-4); flex-wrap: wrap;
  padding: var(--space-3) var(--space-6); background: var(--color-bg); border-bottom: 1px solid var(--color-border);
}
.adm-context-left { display: flex; align-items: center; gap: var(--space-2); }
.adm-badge {
  padding: 3px 9px; border-radius: var(--radius-full); font-size: 10.5px; font-weight: 700; letter-spacing: 0.12em;
  color: var(--color-accent); background: var(--color-accent-soft);
}
.adm-tabs { display: flex; align-items: center; gap: 2px; flex-wrap: wrap; min-width: 0; }
.adm-tabs-sep { width: 1px; height: 18px; margin: 0 var(--space-2); background: var(--color-border); }
@media (max-width: 860px) {
  .adm-context { padding: var(--space-3) var(--space-4); }
}
</style>
