<template>
  <main class="status-page" :aria-labelledby="'status-title'">
    <div class="status-card">
      <p class="status-code mono" aria-hidden="true">{{ code }}</p>
      <h1 id="status-title" class="status-title">{{ title }}</h1>
      <p class="status-text">{{ text }}</p>
      <div class="status-actions">
        <RouterLink :to="home" class="status-btn">Back to the app</RouterLink>
        <RouterLink v-if="kind === 'unauthorized'" :to="signInLink" class="status-btn status-btn-primary">Sign in</RouterLink>
      </div>
    </div>
  </main>
</template>

<script setup>
import { computed } from 'vue'
import { RouterLink, useRoute } from 'vue-router'

// One page for the three dead ends. Forbidden means "signed in, not allowed" —
// distinct from unauthorized ("not signed in") and not-found — so people are told
// what to do next instead of being bounced to an unrelated screen.
const props = defineProps({ kind: { type: String, default: 'not-found' } })
const route = useRoute()

const COPY = {
  forbidden: {
    code: '403', title: 'You don\'t have access to this page',
    text: 'Your role does not include this area. If you think it should, ask an administrator of your workspace.',
  },
  unauthorized: {
    code: '401', title: 'Please sign in',
    text: 'You need to sign in to see this page.',
  },
  'not-found': {
    code: '404', title: 'Page not found',
    text: 'The page you asked for does not exist or has moved.',
  },
}
const copy = computed(() => COPY[props.kind] || COPY['not-found'])
const code = computed(() => copy.value.code)
const title = computed(() => copy.value.title)
const text = computed(() => copy.value.text)
const home = '/chat'
const signInLink = computed(() => ({ path: '/login', query: { redirect: String(route.query.from || '/') } }))
</script>

<style scoped>
.status-page { display: grid; place-items: center; min-height: 70vh; padding: var(--space-5); }
.status-card { max-width: 440px; text-align: center; }
.status-code { font-size: 56px; font-weight: 800; color: var(--color-text-faint); margin: 0 0 var(--space-2); }
.status-title { font-size: 20px; margin: 0 0 var(--space-3); }
.status-text { color: var(--color-text-muted); font-size: 14px; line-height: 1.55; margin: 0 0 var(--space-5); }
.status-actions { display: flex; gap: var(--space-3); justify-content: center; flex-wrap: wrap; }
.status-btn {
  padding: 8px 16px; border-radius: var(--radius-sm); font-size: 13px; font-weight: 600; text-decoration: none;
  border: 1px solid var(--color-border); color: var(--color-text); background: var(--color-surface);
}
.status-btn-primary { background: var(--gradient-accent); color: var(--color-accent-contrast); border-color: transparent; }
</style>
