<!--
  Reusable auth control: login/signup when signed out, an identity pill +
  logout when signed in, a spinner while session state is still resolving.

  Deliberately presentational — no store import, no routing decision. It
  takes `user`/`isLoading` as props and emits `login`/`register`/`logout`;
  the parent decides what those mean (navigate, call a store action, etc.).
  That's what makes it reusable across more than one header layout.
-->
<template>
  <div class="auth-nav" role="group" aria-label="Account">
    <!-- Loading: session state not resolved yet — never show logged-out
         actions that would flash and then be replaced once it settles. -->
    <div v-if="isLoading" class="auth-nav-loading" role="status" aria-live="polite">
      <span class="auth-nav-spinner" aria-hidden="true"></span>
      <span class="auth-nav-loading-text">Loading…</span>
    </div>

    <!-- Logged in -->
    <div v-else-if="user" class="auth-nav-identity">
      <button
        type="button" class="auth-nav-pill"
        :aria-label="`Account: ${displayLabel}`"
        @click="$emit('account')"
      >
        <span v-if="avatarUrl" class="auth-nav-avatar auth-nav-avatar-img">
          <img :src="avatarUrl" :alt="''" />
        </span>
        <span v-else class="auth-nav-avatar" aria-hidden="true">{{ initials }}</span>
        <span class="auth-nav-pill-text">
          <span class="auth-nav-name">{{ displayLabel }}</span>
          <span v-if="roleLabel" class="auth-nav-role">{{ roleLabel }}</span>
        </span>
      </button>
      <button
        type="button" class="auth-nav-btn auth-nav-btn-ghost"
        aria-label="Log out" @click="$emit('logout')"
      >
        <svg class="auth-nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor"
             stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M18 6 6 18" /><path d="m6 6 12 12" />
        </svg>
        <span class="auth-nav-btn-label">Log out</span>
      </button>
    </div>

    <!-- Logged out -->
    <div v-else class="auth-nav-actions">
      <button
        type="button" class="auth-nav-btn auth-nav-btn-ghost"
        @click="$emit('login')"
      >Log in</button>
      <button
        type="button" class="auth-nav-btn auth-nav-btn-primary"
        @click="$emit('register')"
      >Sign up</button>
    </div>
  </div>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  // { display_name?, email?, role?, is_admin?, avatar_url? } or null when
  // signed out. Only display_name/email/role/is_admin/avatar_url are read;
  // extra fields on a real user object are ignored, so this stays decoupled
  // from whatever shape a given backend's user record actually has.
  user: { type: Object, default: null },
  isLoading: { type: Boolean, default: false },
})

defineEmits(['login', 'register', 'logout', 'account'])

const displayLabel = computed(() => props.user?.display_name || props.user?.email || 'Account')

const roleLabel = computed(() => {
  if (!props.user) return ''
  if (props.user.role === 'super_admin') return 'Super admin'
  if (props.user.is_admin) return 'Admin'
  return props.user.role ? props.user.role.charAt(0).toUpperCase() + props.user.role.slice(1) : ''
})

const avatarUrl = computed(() => props.user?.avatar_url || '')

const initials = computed(() => displayLabel.value.trim().slice(0, 1).toUpperCase() || '?')
</script>

<style scoped>
.auth-nav {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  min-width: 0;
  /* Lets the responsive rule below respond to THIS component's own width
     (sidebar vs. header bar) rather than the viewport's. */
  container-type: inline-size;
}

/* ── Loading ─────────────────────────────────────────────────────────────── */
.auth-nav-loading {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  padding: var(--space-2);
  color: var(--color-text-muted);
  font-size: 12px;
}
.auth-nav-spinner {
  width: 14px;
  height: 14px;
  border: 2px solid var(--color-border);
  border-top-color: var(--color-accent);
  border-radius: 50%;
  animation: auth-nav-spin 0.7s linear infinite;
  flex-shrink: 0;
}
@keyframes auth-nav-spin {
  to { transform: rotate(360deg); }
}

/* ── Shared buttons ──────────────────────────────────────────────────────── */
.auth-nav-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  border-radius: var(--radius-sm);
  padding: 7px 14px;
  font-size: 12.5px;
  font-weight: 600;
  font-family: inherit;
  cursor: pointer;
  border: 1px solid transparent;
  transition: filter var(--transition-fast, 150ms ease-out),
              background var(--transition-fast, 150ms ease-out),
              border-color var(--transition-fast, 150ms ease-out),
              color var(--transition-fast, 150ms ease-out);
  white-space: nowrap;
}
.auth-nav-btn:focus-visible {
  outline: 2px solid var(--color-accent);
  outline-offset: 2px;
}

.auth-nav-btn-primary {
  background: var(--gradient-accent);
  color: var(--color-accent-contrast);
  box-shadow: var(--shadow-accent);
}
.auth-nav-btn-primary:hover { filter: brightness(1.08); }

.auth-nav-btn-ghost {
  background: var(--color-surface);
  border-color: var(--color-border);
  color: var(--color-text-muted);
}
.auth-nav-btn-ghost:hover {
  color: var(--color-text);
  border-color: var(--color-accent);
}
/* The logout ghost button reads as a quiet destructive action on hover,
   not a neutral one — distinct from "Log in"'s hover state. */
.auth-nav-identity .auth-nav-btn-ghost:hover {
  color: var(--color-block);
  background: var(--color-block-dim);
  border-color: var(--color-block-line);
}

.auth-nav-icon { width: 13px; height: 13px; flex-shrink: 0; }

/* ── Logged-out actions ──────────────────────────────────────────────────── */
.auth-nav-actions {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  flex-wrap: wrap;
}

/* ── Logged-in identity ──────────────────────────────────────────────────── */
.auth-nav-identity {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  min-width: 0;
  flex-wrap: wrap;
}

.auth-nav-pill {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  min-width: 0;
  background: none;
  border: 1px solid transparent;
  border-radius: var(--radius-sm);
  padding: 4px 6px 4px 4px;
  cursor: pointer;
  font-family: inherit;
  text-align: left;
}
.auth-nav-pill:hover { background: var(--color-surface-raised); }
.auth-nav-pill:focus-visible {
  outline: 2px solid var(--color-accent);
  outline-offset: 2px;
}

.auth-nav-avatar {
  display: grid;
  place-items: center;
  width: 28px;
  height: 28px;
  flex-shrink: 0;
  border-radius: var(--radius-full);
  background: var(--gradient-accent);
  color: #ffffff;
  font-size: 11px;
  font-weight: 700;
  overflow: hidden;
}
.auth-nav-avatar-img img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
}

.auth-nav-pill-text {
  display: flex;
  flex-direction: column;
  min-width: 0;
  line-height: 1.25;
}
.auth-nav-name {
  font-size: 12px;
  font-weight: 600;
  color: var(--color-text);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 140px;
}
.auth-nav-role {
  font-size: 9.5px;
  font-weight: 700;
  letter-spacing: 0.06em;
  text-transform: uppercase;
  color: var(--color-text-faint);
}

/* ── Responsive: genuinely narrow containers (an icon-only toolbar strip)
   keep the avatar/icons and drop the text labels rather than wrapping or
   overflowing. Triggered by the component's OWN width via a container
   query, so it behaves the same regardless of what it sits inside — the
   thing a fixed viewport breakpoint can't do. 140px, not e.g. 220px: this
   app's own sidebar (its primary placement) is ~212px wide after padding,
   and collapsing the "Log out" label there is the opposite of what a
   "proper, clearly labeled" logout control needs — verified live, the
   wider threshold silently did exactly that. */
@container (max-width: 140px) {
  .auth-nav-pill-text { display: none; }
  .auth-nav-btn-label { display: none; }
  .auth-nav-btn { padding: 7px; }
}
</style>
