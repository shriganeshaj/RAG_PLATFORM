<template>
  <section class="cw" data-test="welcome">
    <WelcomeArt class="cw-art" />
    <h2 class="cw-title">Ask anything about {{ collectionName || 'your sources' }}</h2>
    <p class="cw-sub">Retrieve, reason and generate grounded answers from your sources.</p>

    <ul class="cw-grid">
      <li v-for="f in FEATURES" :key="f.key" class="cw-card" :class="`is-${f.tone}`">
        <span class="cw-icon"><Icon :name="f.icon" :size="22" :stroke-width="1.6" /></span>
        <span class="cw-name">{{ f.title }}</span>
        <span class="cw-text">{{ f.text }}</span>
      </li>
    </ul>
  </section>
</template>

<script setup>
import Icon from '@/components/Icon.vue'
import WelcomeArt from './WelcomeArt.vue'

// What the platform does to every answer. These describe real behaviour: evidence-cited
// answers, the evaluation judges, the MCP quality gate, and tenant/RBAC isolation.
defineProps({
  collectionName: { type: String, default: '' },
})

const FEATURES = [
  { key: 'grounded', tone: 'green', icon: 'shield', title: 'Grounded', text: 'Answers are supported by cited sources.' },
  { key: 'evaluated', tone: 'violet', icon: 'checkCircle', title: 'Evaluated', text: 'Ragas-style metrics ensure quality.' },
  { key: 'gated', tone: 'orange', icon: 'lock', title: 'Gated', text: 'Fail-closed evaluation and policy checks.' },
  { key: 'secure', tone: 'blue', icon: 'shield', title: 'Secure', text: 'RBAC, tenant isolation and audit logging.' },
]
</script>

<style scoped>
.cw {
  display: flex; flex-direction: column; align-items: center; text-align: center; padding: var(--space-4) var(--space-5) var(--space-5);
  background: var(--color-surface); border: 1px solid var(--color-border); border-radius: var(--radius-lg);
}
.cw-art { margin-bottom: var(--space-2); width: 180px; height: auto; }
.cw-title { margin: 0; font-size: 24px; font-weight: 700; letter-spacing: -0.02em; }
.cw-sub { margin: 10px 0 0; font-size: 15px; color: var(--color-text-muted); max-width: 520px; }

.cw-grid {
  list-style: none; margin: var(--space-4) 0 0; padding: 0; width: 100%;
  display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: var(--space-3);
}
.cw-card {
  display: flex; flex-direction: column; align-items: flex-start; gap: 8px; padding: 12px 14px; text-align: left;
  background: var(--color-surface); border: 1px solid var(--color-border); border-radius: var(--radius-md);
}
.cw-icon { display: grid; place-items: center; width: 38px; height: 38px; border-radius: 10px; }
.cw-name { font-size: 14.5px; font-weight: 700; margin-top: 4px; }
.cw-text { font-size: 12.5px; line-height: 1.5; color: var(--color-text-muted); }

.is-green .cw-icon { background: var(--color-allow-dim); color: var(--color-allow); }
.is-violet .cw-icon { background: var(--color-accent-soft); color: var(--color-accent); }
.is-orange .cw-icon { background: var(--color-warn-dim); color: var(--color-warn); }
.is-blue .cw-icon { background: var(--color-info-dim); color: var(--color-info); }

@media (max-width: 760px) { .cw-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
</style>
