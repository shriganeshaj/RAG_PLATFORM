<template>
  <!-- /login and /register are public and deliberately chromeless: a sidebar
       full of links you can't use yet before signing in is clutter, not
       navigation. Every other route requires a session (router.js), so the
       full shell only ever renders for someone already signed in. -->
  <div class="shell" :class="{ 'shell-bare': isPublicRoute, 'shell-collapsed': collapsed && !isPublicRoute }">
    <AppSidebar
      v-if="!isPublicRoute"
      :theme="theme"
      :accent="accent"
      :backend-ok="backendOk"
      @toggle-theme="toggleTheme"
      @set-accent="setAccent"
    />

    <main class="canvas">
      <RouterView />
    </main>

    <!-- Global, so a long ingestion or summarization stays visible while you
         navigate away from the page that started it. Nothing can be running
         before a session exists, so this is skipped on the public routes too. -->
    <ProgressPanel v-if="!isPublicRoute" />
  </div>
</template>

<script setup>
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import AppSidebar from '@/components/layout/AppSidebar.vue'
import { useAccent } from '@/composables/useAccent'
import { useBackendHealth } from '@/composables/useBackendHealth'
import { useNavCollapsed } from '@/composables/useNavCollapsed'
import { useTheme } from '@/composables/useTheme'
import ProgressPanel from '@/features/collections/components/ProgressPanel.vue'
import { useChatSessionStore } from '@/stores/chatSession'

const route = useRoute()
// Instantiate the chat session up front: its autosave and "different account" watchers must
// run whichever page is open, not only while the Chat screen is mounted.
useChatSessionStore()

// Appearance and health are app-wide, so they run here even where the sidebar is not shown.
const { theme, toggleTheme } = useTheme()
const { accent, setAccent } = useAccent()
const { backendOk } = useBackendHealth()
const { collapsed } = useNavCollapsed()

// Routes that render WITHOUT the app's sidebar: the sign-in pages only. The admin pages are part of the
// app (same rail, same theme); their own sections are tabs inside the page.
const isPublicRoute = computed(() => Boolean(route.meta?.public))
</script>

<style scoped>
.shell {
  display: grid;
  grid-template-columns: 236px minmax(0, 1fr);
  min-height: 100vh;
  transition: grid-template-columns var(--transition-base);
}
.shell-collapsed { grid-template-columns: 76px minmax(0, 1fr); }
/* Public routes (login/register) render without the rail — a single
   column, since there's no sidebar to make room for. */
.shell-bare { grid-template-columns: 1fr; }

/* ── Canvas ───────────────────────────────────────────────────────────────── */
.canvas {
  overflow-y: auto;
  height: 100vh;
  min-width: 0;
  background: var(--color-bg);
}
</style>
