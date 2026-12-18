<template>
  <AuthLayout>
    <template #top-link>
      New here?
      <RouterLink to="/register">Sign up <Icon name="arrowUpRight" :size="14" /></RouterLink>
    </template>

    <div class="au-tile"><Icon name="logIn" :size="24" /></div>
    <h1 class="au-title">Welcome back.</h1>
    <p class="au-subtitle">Your knowledge is right where you left it.</p>

    <AuthTabs active="login" />

    <form class="au-form" novalidate @submit.prevent="submit">
      <p v-if="route.query.reason === 'expired'" class="au-note" role="status" data-test="expired-note">
        Your session expired. Please sign in again to continue.
      </p>
      <div v-if="formError" class="au-alert" role="alert" data-test="form-error">
        <Icon name="alert" :size="17" /> <span>{{ formError }}</span>
      </div>

      <div class="au-field">
        <label class="au-label" for="login-email">Email address</label>
        <div class="au-input-wrap">
          <Icon name="mail" :size="18" class="au-input-icon" />
          <input
            id="login-email" ref="emailEl" v-model.trim="email" type="email" class="au-input"
            :class="{ 'au-invalid': fieldErrors.email }" placeholder="you@company.com" autocomplete="username"
            inputmode="email" autocapitalize="none" spellcheck="false" :disabled="loading"
            :aria-invalid="!!fieldErrors.email" :aria-describedby="fieldErrors.email ? 'login-email-err' : undefined"
            @input="fieldErrors.email = ''"
          />
        </div>
        <span v-if="fieldErrors.email" id="login-email-err" class="au-error" data-test="email-error">{{ fieldErrors.email }}</span>
      </div>

      <div class="au-field">
        <label class="au-label" for="login-password">Password</label>
        <div class="au-input-wrap">
          <Icon name="lock" :size="18" class="au-input-icon" />
          <input
            id="login-password" ref="passwordEl" v-model="password" :type="showPassword ? 'text' : 'password'"
            class="au-input au-input-pw" :class="{ 'au-invalid': fieldErrors.password }" placeholder="Enter your password"
            autocomplete="current-password" :disabled="loading" :aria-invalid="!!fieldErrors.password"
            :aria-describedby="fieldErrors.password ? 'login-password-err' : undefined"
            @input="fieldErrors.password = ''" @keyup="trackCaps" @keydown="trackCaps" @blur="capsOn = false"
          />
          <button
            type="button" class="au-eye" :aria-pressed="showPassword" data-test="toggle-password"
            :aria-label="showPassword ? 'Hide password' : 'Show password'" @click="showPassword = !showPassword"
          ><Icon :name="showPassword ? 'eyeOff' : 'eye'" :size="18" /></button>
        </div>
        <span v-if="fieldErrors.password" id="login-password-err" class="au-error" data-test="password-error">{{ fieldErrors.password }}</span>
        <span v-else-if="capsOn" class="au-hint" data-test="caps">Caps Lock is on.</span>
      </div>

      <div class="au-row">
        <span class="au-secure"><Icon name="lock" :size="14" /> Secure sign-in</span>
        <a v-if="forgotUrl" :href="forgotUrl" class="au-link">Forgot password?</a>
        <button
          v-else type="button" class="au-link" :aria-expanded="showHelp" aria-controls="login-help"
          data-test="forgot" @click="showHelp = !showHelp"
        >Forgot password?</button>
      </div>
      <p v-if="showHelp && !forgotUrl" id="login-help" class="au-note" data-test="forgot-note">
        Self-service password reset isn't enabled yet. Contact your platform administrator to recover your account.
      </p>

      <button type="submit" class="au-submit" :disabled="loading" data-test="submit">
        <span v-if="loading" class="au-spinner" aria-hidden="true"></span>
        {{ loading ? 'Logging in…' : 'Log in to your workspace' }}
        <Icon v-if="!loading" name="arrowRight" :size="17" :stroke-width="2" />
      </button>
    </form>

    <p class="au-admin-link">
      Administrator? <RouterLink to="/admin/login" data-test="admin-link">Admin sign-in <Icon name="arrowUpRight" :size="13" /></RouterLink>
    </p>

    <template v-if="ssoUrl">
      <div class="au-divider"><span>or continue with</span></div>
      <a :href="ssoHref" class="au-sso" data-test="sso">Continue with {{ ssoLabel }}</a>
    </template>
  </AuthLayout>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'
import Icon from '@/components/Icon.vue'
import AuthLayout from '@/features/auth/components/AuthLayout.vue'
import AuthTabs from '@/features/auth/components/AuthTabs.vue'
import { useAuthStore } from '@/stores/auth'
import { isCsrfFailure, rateLimitMessage, safeRedirectPath } from '@/api/session'

const auth = useAuthStore()

// Optional integrations, hidden unless the deployment configures them: the backend
// has no password-reset or SSO endpoint to point at yet, and a button that goes
// nowhere is worse than no button.
const forgotUrl = import.meta.env.VITE_FORGOT_PASSWORD_URL || ''
const ssoUrl = import.meta.env.VITE_SSO_URL || ''
const ssoLabel = import.meta.env.VITE_SSO_LABEL || 'SSO'

const email = ref('')
const password = ref('')
const showPassword = ref(false)
const showHelp = ref(false)
const capsOn = ref(false)
const formError = ref('')
const fieldErrors = reactive({ email: '', password: '' })
const loading = ref(false)
const emailEl = ref(null)
const passwordEl = ref(null)

const router = useRouter()
const route = useRoute()

// Only same-app paths (single leading '/'); "//evil.example" would otherwise be external.
const redirectTo = computed(() => safeRedirectPath(route.query.redirect, '/'))
const ssoHref = computed(() => {
  if (!ssoUrl) return ''
  const sep = ssoUrl.includes('?') ? '&' : '?'
  return `${ssoUrl}${sep}redirect=${encodeURIComponent(redirectTo.value)}`
})

onMounted(() => emailEl.value?.focus())

function trackCaps(e) {
  if (typeof e.getModifierState === 'function') capsOn.value = e.getModifierState('CapsLock')
}

function validate() {
  fieldErrors.email = ''
  fieldErrors.password = ''
  if (!email.value) fieldErrors.email = 'Enter your email address.'
  else if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.value)) fieldErrors.email = 'Enter a valid email address, like name@company.com.'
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
  if (status === 403) return typeof detail === 'string' ? detail : 'This account is deactivated. Contact your administrator.'
  if (status === 429) return rateLimitMessage(e)
  if (status >= 500) return 'The server had a problem. Try again shortly.'
  return typeof detail === 'string' ? detail : 'Could not sign in. Check your email and password.'
}

async function submit() {
  if (loading.value) return
  formError.value = ''
  if (!validate()) return
  loading.value = true
  try {
    await auth.login(email.value, password.value)
    router.replace(redirectTo.value)
  } catch (e) {
    formError.value = messageFor(e)
    password.value = ''
    passwordEl.value?.focus()
  } finally {
    loading.value = false
  }
}
</script>
