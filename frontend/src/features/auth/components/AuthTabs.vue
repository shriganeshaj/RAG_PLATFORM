<template>
  <nav class="au-tabs" aria-label="Account">
    <RouterLink to="/login" class="au-tab" :aria-current="active === 'login' ? 'page' : undefined" data-test="tab-login">Log in</RouterLink>
    <RouterLink to="/register" class="au-tab" :aria-current="active === 'signup' ? 'page' : undefined" data-test="tab-signup">Sign up</RouterLink>
  </nav>
</template>

<script setup>
import { RouterLink } from 'vue-router'

// The two tabs are real links (/login, /register): each page is its own URL, so
// the back button, bookmarks and the router guard all behave normally.
defineProps({ active: { type: String, required: true } })
</script>
