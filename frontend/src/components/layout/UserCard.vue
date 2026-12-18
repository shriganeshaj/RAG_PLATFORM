<template>
  <div ref="root" class="usercard" :class="{ 'is-collapsed': collapsed }">
    <!-- Signed out (or still resolving): the same slot, with the two obvious actions. -->
    <div v-if="loading" class="uc-loading" role="status"><span class="uc-spinner" aria-hidden="true"></span> Loading…</div>
    <div v-else-if="!user" class="uc-signed-out">
      <button type="button" class="uc-btn" @click="$emit('login')">Log in</button>
      <button type="button" class="uc-btn uc-btn-primary" @click="$emit('register')">Sign up</button>
    </div>

    <template v-else>
      <button
        type="button" class="uc-card" aria-haspopup="true" :aria-expanded="open" data-test="user-card"
        :title="name" @click="open = !open"
      >
        <span class="uc-avatar" aria-hidden="true">{{ initials }}<span class="uc-dot" :class="{ 'is-down': !backendOk }"></span></span>
        <span class="uc-text">
          <span class="uc-name">{{ name }}</span>
          <span class="uc-role">{{ roleLabel }}</span>
        </span>
        <Icon name="chevronDown" :size="16" class="uc-chev" :class="{ 'is-open': open }" />
      </button>

      <div v-if="open" class="uc-menu" role="menu" data-test="user-menu">
        <div class="uc-menu-head">
          <div class="uc-menu-name">{{ name }}</div>
          <div class="uc-menu-email mono">{{ user.email }}</div>
        </div>
        <button type="button" class="uc-item" role="menuitem" data-test="menu-account" @click="go('account')">
          <Icon name="user" :size="15" /> My account
        </button>
        <div class="uc-item uc-item-static" role="group" aria-label="Accent colour">
          <Icon name="sparkle" :size="15" /> <span>Accent</span>
          <AccentPicker class="uc-accent" :accent="accent" @select="(key) => $emit('set-accent', key)" />
        </div>
        <div class="uc-item uc-item-static" :class="backendOk ? 'is-up' : 'is-down'" data-test="menu-backend">
          <Icon name="pulse" :size="15" /> <span>Backend</span>
          <span class="uc-status">{{ backendOk ? 'Connected' : 'Unreachable' }}</span>
        </div>
        <button type="button" class="uc-item uc-item-danger" role="menuitem" data-test="menu-logout" @click="go('logout')">
          <Icon name="logOut" :size="15" /> Sign out
        </button>
      </div>
    </template>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import Icon from '@/components/Icon.vue'
import AccentPicker from '@/components/layout/AccentPicker.vue'
import { useDismiss } from '@/composables/useDismiss'
import { initialsOf } from '@/utils/tenant'

const props = defineProps({
  user: { type: Object, default: null },
  loading: { type: Boolean, default: false },
  accent: { type: String, required: true },
  backendOk: { type: Boolean, default: false },
  collapsed: { type: Boolean, default: false },
})
const emit = defineEmits(['login', 'register', 'logout', 'account', 'set-accent'])

const open = ref(false)
const root = ref(null)
useDismiss(root, open, () => { open.value = false })

const name = computed(() => props.user?.display_name || props.user?.email || 'Account')
const initials = computed(() => initialsOf(name.value))
const roleLabel = computed(() => {
  const u = props.user
  if (!u) return ''
  if (u.role === 'super_admin') return 'Platform admin'
  if (u.is_admin) return 'Administrator'
  return u.role ? u.role.charAt(0).toUpperCase() + u.role.slice(1) : ''
})

function go(action) {
  open.value = false
  emit(action)
}
</script>

<style scoped>
.usercard { position: relative; }

.uc-card {
  display: flex; align-items: center; gap: 10px; width: 100%; min-width: 0; padding: 8px 10px;
  background: var(--color-surface-sunken); border: 1px solid var(--color-border-subtle); border-radius: var(--radius-md);
  cursor: pointer; text-align: left; color: var(--color-text);
}
.uc-card:hover { border-color: var(--color-border-strong); }
.uc-avatar {
  position: relative; display: grid; place-items: center; width: 36px; height: 36px; flex-shrink: 0;
  border-radius: 50%; background: var(--gradient-accent); color: #fff; font-size: 13.5px; font-weight: 700; letter-spacing: 0.02em;
}
.uc-dot {
  position: absolute; right: -1px; bottom: -1px; width: 11px; height: 11px; border-radius: 50%;
  background: var(--dash-success); border: 2px solid var(--color-surface-sunken);
}
.uc-dot.is-down { background: var(--dash-danger); }
.uc-text { display: flex; flex-direction: column; min-width: 0; flex: 1; line-height: 1.25; }
.uc-name { font-size: 13px; font-weight: 700; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.uc-role { font-size: 12px; color: var(--color-text-faint); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.uc-chev { color: var(--color-text-muted); transition: transform var(--transition-fast); flex-shrink: 0; }
.uc-chev.is-open { transform: rotate(180deg); }

.uc-menu {
  position: absolute; z-index: 40; left: 0; right: 0; bottom: calc(100% + 8px); min-width: 230px;
  background: var(--color-surface); border: 1px solid var(--color-border); border-radius: var(--radius-md);
  box-shadow: var(--shadow-lg); padding: 6px;
}
.uc-menu-head { padding: 8px 10px 10px; border-bottom: 1px solid var(--color-border-subtle); margin-bottom: 4px; }
.uc-menu-name { font-size: 13.5px; font-weight: 700; }
.uc-menu-email { font-size: 11px; color: var(--color-text-faint); overflow: hidden; text-overflow: ellipsis; }
.uc-item {
  display: flex; align-items: center; gap: 10px; width: 100%; padding: 9px 10px; border: 0; background: none;
  border-radius: var(--radius-sm); cursor: pointer; font-size: 13.5px; font-weight: 500; color: var(--color-text); text-align: left;
}
.uc-item:hover:not(.uc-item-static) { background: var(--color-surface-sunken); }
.uc-item-static { cursor: default; color: var(--color-text-muted); }
.uc-item-static > span:not(.uc-status) { flex: 1; }
.uc-accent { margin-left: auto; }
.uc-status { margin-left: auto; font-size: 12px; font-weight: 600; color: var(--color-allow); }
.is-down .uc-status { color: var(--color-block); }
.uc-item-danger { color: var(--color-block); }

.uc-signed-out { display: flex; gap: var(--space-2); }
.uc-btn {
  flex: 1; padding: 9px 12px; border-radius: var(--radius-sm); border: 1px solid var(--color-border);
  background: var(--color-surface); color: var(--color-text); font-size: 13px; font-weight: 600; cursor: pointer;
}
.uc-btn-primary { background: var(--color-accent); border-color: var(--color-accent); color: var(--color-accent-contrast); }
.uc-loading { display: flex; align-items: center; gap: 8px; padding: 10px; font-size: 12.5px; color: var(--color-text-muted); }
.uc-spinner { width: 14px; height: 14px; border: 2px solid var(--color-border); border-top-color: var(--color-accent); border-radius: 50%; animation: uc-spin 0.7s linear infinite; }
@keyframes uc-spin { to { transform: rotate(360deg); } }

/* Collapsed rail: the avatar alone. */
.usercard.is-collapsed .uc-text,
.usercard.is-collapsed .uc-chev { display: none; }
.usercard.is-collapsed .uc-card { justify-content: center; padding: 8px 0; background: none; border-color: transparent; }
.usercard.is-collapsed .uc-menu { left: 100%; right: auto; bottom: 0; margin-left: 8px; width: 240px; }
</style>
