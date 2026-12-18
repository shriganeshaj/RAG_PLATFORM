<template>
  <AuthLayout>
    <template #top-link>
      Already have an account?
      <RouterLink to="/login">Log in <Icon name="arrowUpRight" :size="14" /></RouterLink>
    </template>

    <div class="au-tile"><Icon name="user" :size="24" /></div>
    <h1 class="au-title">Start your next chapter.</h1>
    <p class="au-subtitle">Create a home for your knowledge.</p>

    <AuthTabs active="signup" />

    <form class="au-form" novalidate @submit.prevent="submit">
      <div v-if="error" class="au-alert" role="alert" data-test="form-error">
        <Icon name="alert" :size="17" /> <span>{{ error }}</span>
      </div>

      <div class="au-field">
        <label class="au-label" for="reg-name">Full name</label>
        <div class="au-input-wrap">
          <Icon name="user" :size="18" class="au-input-icon" />
          <input
            id="reg-name" ref="nameEl" v-model.trim="displayName" type="text" class="au-input" placeholder="Enter your full name"
            autocomplete="name" maxlength="120" :disabled="loading"
          />
        </div>
      </div>

      <div class="au-field">
        <label class="au-label" for="reg-email">Email address</label>
        <div class="au-input-wrap">
          <Icon name="mail" :size="18" class="au-input-icon" />
          <input
            id="reg-email" ref="emailEl" v-model.trim="email" type="email" class="au-input"
            :class="{ 'au-invalid': fieldErrors.email }" placeholder="you@company.com" autocomplete="username"
            inputmode="email" autocapitalize="none" spellcheck="false" :disabled="loading"
            :aria-invalid="!!fieldErrors.email" :aria-describedby="fieldErrors.email ? 'reg-email-err' : undefined"
            @input="fieldErrors.email = ''"
          />
        </div>
        <span v-if="fieldErrors.email" id="reg-email-err" class="au-error" data-test="email-error">{{ fieldErrors.email }}</span>
      </div>

      <div class="au-field">
        <label class="au-label" for="reg-password">Password</label>
        <div class="au-input-wrap">
          <Icon name="lock" :size="18" class="au-input-icon" />
          <input
            id="reg-password" ref="passwordEl" v-model="password" :type="showPassword ? 'text' : 'password'"
            class="au-input au-input-pw" :class="{ 'au-invalid': fieldErrors.password }" placeholder="Enter your password"
            autocomplete="new-password" :disabled="loading" :aria-invalid="!!fieldErrors.password"
            aria-describedby="reg-password-hint" @input="fieldErrors.password = ''"
          />
          <button
            type="button" class="au-eye" :aria-pressed="showPassword" data-test="toggle-password"
            :aria-label="showPassword ? 'Hide password' : 'Show password'" @click="showPassword = !showPassword"
          ><Icon :name="showPassword ? 'eyeOff' : 'eye'" :size="18" /></button>
        </div>
        <span v-if="fieldErrors.password" class="au-error" data-test="password-error">{{ fieldErrors.password }}</span>
        <span id="reg-password-hint" class="au-hint">At least 8 characters. Make it uniquely yours.</span>
      </div>

      <button type="submit" class="au-submit" :disabled="loading" data-test="submit">
        <span v-if="loading" class="au-spinner" aria-hidden="true"></span>
        {{ loading ? 'Creating your workspace…' : 'Create your workspace' }}
        <Icon v-if="!loading" name="arrowRight" :size="17" :stroke-width="2" />
      </button>
    </form>
  </AuthLayout>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { RouterLink, useRouter } from 'vue-router'
import Icon from '@/components/Icon.vue'
import AuthLayout from '@/features/auth/components/AuthLayout.vue'
import AuthTabs from '@/features/auth/components/AuthTabs.vue'
import { useAuthStore } from '@/stores/auth'
import { isCsrfFailure, rateLimitMessage } from '@/api/session'

const auth = useAuthStore()

const displayName = ref('')
const email = ref('')
const password = ref('')
const showPassword = ref(false)
const error = ref('')
const fieldErrors = reactive({ email: '', password: '' })
const loading = ref(false)
const nameEl = ref(null)
const emailEl = ref(null)
const passwordEl = ref(null)

const router = useRouter()

onMounted(() => nameEl.value?.focus())

function validate() {
  fieldErrors.email = ''
  fieldErrors.password = ''
  if (!email.value) fieldErrors.email = 'Enter your email address.'
  else if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.value)) fieldErrors.email = 'Enter a valid email address, like name@company.com.'
  if (password.value.length < 8) fieldErrors.password = 'Use at least 8 characters.'
  if (fieldErrors.email) emailEl.value?.focus()
  else if (fieldErrors.password) passwordEl.value?.focus()
  return !fieldErrors.email && !fieldErrors.password
}

function messageFor(e) {
  const status = e?.response?.status
  const detail = e?.response?.data?.detail
  if (!e?.response) return "Can't reach the server. Check your connection and try again."
  if (isCsrfFailure(e)) return 'Your session check failed. Reload the page and try again.'
  if (status === 403) return 'Registration is disabled. Ask an administrator to create an account for you.'
  if (status === 429) return rateLimitMessage(e)
  if (status >= 500) return 'The server had a problem. Try again shortly.'
  return typeof detail === 'string' ? detail : 'Could not create the account.'
}

async function submit() {
  if (loading.value) return
  error.value = ''
  if (!validate()) return
  loading.value = true
  try {
    await auth.register(email.value, password.value, displayName.value)
    router.replace('/')
  } catch (e) {
    error.value = messageFor(e)
  } finally {
    loading.value = false
  }
}
</script>
