<template>
  <div class="al-page">
    <main class="al-card" aria-labelledby="al-title">
      <div class="al-badge"><Icon name="shield" :size="14" :stroke-width="2" /> ADMIN CONSOLE</div>
      <div class="al-mark"><Icon name="shield" :size="28" :stroke-width="1.6" /></div>
      <h1 id="al-title" class="al-title">Administrator sign-in</h1>
      <p class="al-sub">This entrance is for workspace administrators. Everyone else signs in to the app.</p>

      <p v-if="route.query.reason === 'expired'" class="al-note" role="status" data-test="expired-note">
        Your session expired. Please sign in again to continue.
      </p>
      <p v-if="notAdminNote" class="al-note" role="status" data-test="signed-in-note">{{ notAdminNote }}</p>

      <form novalidate @submit.prevent="submit">
        <div v-if="formError" class="al-alert" role="alert" data-test="form-error">
          <Icon name="alert" :size="16" /> <span>{{ formError }}</span>
        </div>

        <div class="al-field">
          <label for="al-email">Admin email</label>
          <div class="al-input-wrap">
            <Icon name="mail" :size="17" class="al-icon" />
            <input
              id="al-email" ref="emailEl" v-model.trim="email" type="email" class="al-input" :class="{ 'al-invalid': fieldErrors.email }"
              placeholder="admin@company.com" autocomplete="username" inputmode="email" autocapitalize="none" spellcheck="false"
              :disabled="loading" :aria-invalid="!!fieldErrors.email" :aria-describedby="fieldErrors.email ? 'al-email-err' : undefined"
              @input="fieldErrors.email = ''"
            />
          </div>
          <span v-if="fieldErrors.email" id="al-email-err" class="al-error" data-test="email-error">{{ fieldErrors.email }}</span>
        </div>

        <div class="al-field">
          <label for="al-password">Password</label>
          <div class="al-input-wrap">
            <Icon name="lock" :size="17" class="al-icon" />
            <input
              id="al-password" ref="passwordEl" v-model="password" :type="showPassword ? 'text' : 'password'" class="al-input al-input-pw"
              :class="{ 'al-invalid': fieldErrors.password }" placeholder="Enter your password" autocomplete="current-password"
              :disabled="loading" :aria-invalid="!!fieldErrors.password" :aria-describedby="fieldErrors.password ? 'al-password-err' : undefined"
              @input="fieldErrors.password = ''"
            />
            <button
              type="button" class="al-eye" :aria-pressed="showPassword" data-test="toggle-password"
              :aria-label="showPassword ? 'Hide password' : 'Show password'" @click="showPassword = !showPassword"
            ><Icon :name="showPassword ? 'eyeOff' : 'eye'" :size="17" /></button>
          </div>
          <span v-if="fieldErrors.password" id="al-password-err" class="al-error" data-test="password-error">{{ fieldErrors.password }}</span>
        </div>

        <button type="submit" class="al-submit" :disabled="loading" data-test="submit">
          <span v-if="loading" class="al-spinner" aria-hidden="true"></span>
          {{ loading ? 'Signing in…' : 'Sign in to the console' }}
        </button>
      </form>

      <p class="al-foot">
        <Icon name="lock" :size="13" /> Authorized personnel only. Sign-ins and admin actions are recorded in the audit log.
      </p>
      <RouterLink to="/login" class="al-back" data-test="to-user-login">Not an administrator? Go to the regular sign-in</RouterLink>
    </main>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import Icon from '@/components/Icon.vue'
import { useAuthStore } from '@/stores/auth'
import { isCsrfFailure, rateLimitMessage, safeRedirectPath } from '@/api/session'
import { adminLandingPath } from '@/utils/routeAccess'

const auth = useAuthStore()

const email = ref('')
const password = ref('')
const showPassword = ref(false)
const formError = ref('')
const fieldErrors = reactive({ email: '', password: '' })
const loading = ref(false)
const emailEl = ref(null)
const passwordEl = ref(null)

const router = useRouter()
const route = useRoute()

const landing = computed(() => adminLandingPath(safeRedirectPath(route.query.redirect, '/admin')))

// Signed in already, but not as an administrator: say so rather than silently showing a
// form, and let them sign in as an admin instead (that replaces the session).
const notAdminNote = computed(() => (
  auth.user && !auth.user.is_admin
    ? `You're signed in as ${auth.user.email}, which isn't an administrator. Sign in with an admin account to continue.`
    : ''))

onMounted(() => emailEl.value?.focus())

function validate() {
  fieldErrors.email = ''
  fieldErrors.password = ''
  if (!email.value) fieldErrors.email = 'Enter your admin email address.'
  else if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.value)) fieldErrors.email = 'Enter a valid email address.'
  if (!password.value) fieldErrors.password = 'Enter your password.'
  if (fieldErrors.email) emailEl.value?.focus()
  else if (fieldErrors.password) passwordEl.value?.focus()
  return !fieldErrors.email && !fieldErrors.password
}

function messageFor(e) {
  const status = e?.response?.status
  const detail = e?.response?.data?.detail
  if (!e?.response) return "Can't reach the server. Check your connection and try again."
  if (status === 401) return 'Incorrect email or password.'
  if (isCsrfFailure(e)) return 'Your session check failed. Reload the page and try again.'
  if (status === 403) return typeof detail === 'string' ? detail : 'This account is deactivated.'
  if (status === 429) return rateLimitMessage(e)
  if (status >= 500) return 'The server had a problem. Try again shortly.'
  return typeof detail === 'string' ? detail : 'Could not sign in.'
}

async function submit() {
  if (loading.value) return
  formError.value = ''
  if (!validate()) return
  loading.value = true
  try {
    const user = await auth.login(email.value, password.value)
    // A correct password is not enough for this entrance: the account must be an admin.
    // Anyone else is signed straight back out so they are not left half-signed-in here
    // (the server enforces admin rights on every admin call regardless; this is about
    // not misleading the person).
    if (!user?.is_admin) {
      await auth.logout()
      formError.value = 'That account is not an administrator. Use the regular sign-in instead.'
      password.value = ''
      passwordEl.value?.focus()
      return
    }
    router.replace(landing.value)
  } catch (e) {
    formError.value = messageFor(e)
    password.value = ''
    passwordEl.value?.focus()
  } finally {
    loading.value = false
  }
}
</script>

<style scoped>
/* The same palette as the rest of the app (light by default, dark with the theme switch); only the
   ADMIN CONSOLE badge says which door this is. */
.al-page {
  --al-danger: var(--color-block);
  min-height: 100vh; min-height: 100dvh; display: grid; place-items: center; padding: 24px 16px;
  background: var(--color-bg); color: var(--color-text);
}
.al-card {
  width: min(420px, 100%); padding: 32px 30px 26px; border-radius: var(--radius-lg); background: var(--color-surface);
  border: 1px solid var(--color-border); box-shadow: var(--shadow-md);
}
.al-badge {
  display: inline-flex; align-items: center; gap: 6px; padding: 4px 10px; border-radius: 999px; font-size: 10.5px;
  font-weight: 700; letter-spacing: 0.1em; color: var(--color-accent); background: var(--color-accent-soft);
}
.al-mark {
  display: grid; place-items: center; width: 56px; height: 56px; margin: 22px 0 18px; border-radius: 14px;
  color: var(--color-accent); background: var(--color-accent-soft);
}
.al-title { margin: 0; font-size: 26px; font-weight: 700; letter-spacing: -0.015em; }
.al-sub { margin: 10px 0 24px; font-size: 13.5px; line-height: 1.55; color: var(--color-text-muted); }
.al-note {
  margin: 0 0 18px; padding: 11px 14px; font-size: 13px; line-height: 1.5; color: var(--color-warn);
  background: var(--color-warn-dim); border: 1px solid var(--color-warn-line); border-radius: var(--radius-md);
}
.al-alert {
  display: flex; gap: 9px; align-items: flex-start; margin: 0 0 18px; padding: 11px 14px; font-size: 13px; line-height: 1.5;
  color: var(--color-block); background: var(--color-block-dim); border: 1px solid var(--color-block-line); border-radius: var(--radius-md);
}
.al-alert svg { flex-shrink: 0; margin-top: 2px; }
.al-field { display: flex; flex-direction: column; margin-bottom: 18px; }
.al-field label { font-size: 13px; font-weight: 600; margin-bottom: 8px; }
.al-input-wrap { position: relative; }
.al-icon { position: absolute; left: 14px; top: 50%; transform: translateY(-50%); color: var(--color-text-faint); pointer-events: none; }
.al-input {
  width: 100%; box-sizing: border-box; height: 48px; padding: 0 14px 0 42px; font: inherit; font-size: 16px; color: var(--color-text);
  background: var(--color-surface); border: 1px solid var(--color-border); border-radius: var(--radius-md); outline: none;
  transition: border-color 0.15s, box-shadow 0.15s;
}
.al-input::placeholder { color: var(--color-text-faint); }
.al-input:focus, .al-input:focus-visible { border-color: var(--color-accent); box-shadow: 0 0 0 3px var(--color-accent-weak); outline: none; }
.al-input.al-invalid { border-color: var(--al-danger); }
.al-input:disabled { opacity: 0.7; }
.al-input-pw { padding-right: 48px; }
.al-eye {
  position: absolute; right: 6px; top: 50%; transform: translateY(-50%); display: grid; place-items: center; width: 36px; height: 36px;
  border: none; border-radius: 8px; background: none; color: var(--color-text-muted); cursor: pointer;
}
.al-eye:hover { color: var(--color-text); background: var(--color-surface-sunken); }
.al-error { margin-top: 7px; font-size: 12.5px; color: var(--al-danger); }
.al-submit {
  display: flex; align-items: center; justify-content: center; gap: 10px; width: 100%; height: 48px; margin-top: 6px; border: none;
  border-radius: var(--radius-md); font: inherit; font-size: 14.5px; font-weight: 600; color: var(--color-accent-contrast);
  background: var(--color-accent); cursor: pointer; transition: filter 0.15s;
}
.al-submit:hover:not(:disabled) { filter: brightness(1.08); }
.al-submit:disabled { opacity: 0.7; cursor: default; }
.al-spinner { width: 15px; height: 15px; border: 2px solid rgba(255, 255, 255, 0.4); border-top-color: #fff; border-radius: 50%; animation: al-spin 0.7s linear infinite; }
@keyframes al-spin { to { transform: rotate(360deg); } }
.al-foot { display: flex; gap: 8px; align-items: flex-start; margin: 22px 0 14px; font-size: 12px; line-height: 1.5; color: var(--color-text-muted); }
.al-foot svg { flex-shrink: 0; margin-top: 2px; }
.al-back { font-size: 13px; font-weight: 600; color: var(--color-accent); text-decoration: none; }
.al-back:hover { text-decoration: underline; }
.al-page a:focus-visible, .al-page button:focus-visible { outline: 2px solid var(--color-accent); outline-offset: 2px; border-radius: 6px; }
@media (prefers-reduced-motion: reduce) { .al-spinner { animation-duration: 2s; } }
</style>
