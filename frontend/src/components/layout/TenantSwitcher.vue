<template>
  <div ref="root" class="tenant" :class="{ 'is-collapsed': collapsed }">
    <span class="tenant-caption">Tenant</span>
    <button
      type="button" class="tenant-btn" aria-haspopup="true" :aria-expanded="open" data-test="tenant-btn"
      :title="label" @click="open = !open"
    >
      <span class="tenant-icon"><Icon name="building" :size="16" :stroke-width="1.6" /></span>
      <span class="tenant-name">{{ label }}</span>
      <Icon name="chevronDown" :size="15" class="tenant-chev" :class="{ 'is-open': open }" />
    </button>

    <div v-if="open" class="tenant-pop" role="dialog" aria-label="Tenant" data-test="tenant-pop">
      <div class="tenant-pop-title">{{ label }}</div>
      <div class="tenant-pop-id mono">{{ tenantId || 'default' }}</div>
      <p class="tenant-pop-note">
        Everything you see here (collections, documents, traces, users) belongs to this tenant.
        Your administrator assigns it; it can't be switched from the app.
      </p>
    </div>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import Icon from '@/components/Icon.vue'
import { useDismiss } from '@/composables/useDismiss'
import { tenantLabel } from '@/utils/tenant'

// The tenant the signed-in account belongs to. There is no tenant list the app may offer:
// the server pins every request to the caller's own tenant, so a switcher would be a lie.
// The control still opens, to say plainly what the tenant is and why it is fixed.
const props = defineProps({
  tenantId: { type: String, default: '' },
  collapsed: { type: Boolean, default: false },
})

const open = ref(false)
const root = ref(null)
const label = computed(() => tenantLabel(props.tenantId))
useDismiss(root, open, () => { open.value = false })
</script>

<style scoped>
.tenant { position: relative; padding: 0 var(--space-2); margin-bottom: var(--space-4); }
.tenant-caption { display: block; font-size: 11.5px; color: var(--color-text-faint); padding: 0 var(--space-2); margin-bottom: 2px; }
.tenant-btn {
  display: flex; align-items: center; gap: 10px; width: 100%; min-width: 0;
  padding: 6px var(--space-2); border: 0; border-radius: var(--radius-sm); background: none; cursor: pointer;
  color: var(--color-text); font-size: 14px; font-weight: 600; text-align: left;
}
.tenant-btn:hover { background: var(--color-surface-sunken); }
.tenant-icon { display: grid; place-items: center; color: var(--color-text-muted); flex-shrink: 0; }
.tenant-name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.tenant-chev { color: var(--color-text-faint); transition: transform var(--transition-fast); }
.tenant-chev.is-open { transform: rotate(180deg); }

.tenant-pop {
  position: absolute; z-index: 30; left: var(--space-2); right: var(--space-2); top: calc(100% - 4px);
  padding: var(--space-3); background: var(--color-surface); border: 1px solid var(--color-border);
  border-radius: var(--radius-md); box-shadow: var(--shadow-lg);
}
.tenant-pop-title { font-size: 13.5px; font-weight: 700; }
.tenant-pop-id { font-size: 11px; color: var(--color-text-faint); margin-top: 2px; }
.tenant-pop-note { margin: var(--space-2) 0 0; font-size: 12px; line-height: 1.5; color: var(--color-text-muted); }

/* Collapsed rail: just the icon. */
.tenant.is-collapsed { padding: 0; }
.tenant.is-collapsed .tenant-caption,
.tenant.is-collapsed .tenant-name,
.tenant.is-collapsed .tenant-chev { display: none; }
.tenant.is-collapsed .tenant-btn { justify-content: center; padding: 8px 0; }
.tenant.is-collapsed .tenant-pop { left: 100%; right: auto; top: 0; width: 240px; margin-left: 8px; }
</style>
