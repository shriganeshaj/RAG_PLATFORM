<template>
  <button
    class="theme-toggle" type="button" role="switch" :aria-checked="theme === 'dark'"
    :title="`Switch to ${theme === 'dark' ? 'light' : 'dark'} theme`"
    :aria-label="`Switch to ${theme === 'dark' ? 'light' : 'dark'} theme`"
    @click="$emit('toggle')"
  >
    <Icon :name="theme === 'dark' ? 'moon' : 'sun'" :size="17" :stroke-width="1.6" class="theme-icon" />
    <span class="theme-track" :class="{ 'is-dark': theme === 'dark' }" aria-hidden="true">
      <span class="theme-knob"></span>
    </span>
  </button>
</template>

<script setup>
import Icon from '@/components/Icon.vue'

defineProps({
  theme: { type: String, required: true }, // 'dark' | 'light'
})
defineEmits(['toggle'])
</script>

<style scoped>
/* A sun and a pill switch: the knob sits left in light, right in dark. */
.theme-toggle {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  background: none;
  border: none;
  padding: 4px;
  cursor: pointer;
  font-family: inherit;
  color: var(--color-text-muted);
}
.theme-toggle:hover { color: var(--color-text); }
.theme-track {
  position: relative;
  width: 40px;
  height: 22px;
  border-radius: var(--radius-full);
  background: var(--color-border);
  transition: background var(--transition-base);
  flex-shrink: 0;
}
.theme-track.is-dark { background: var(--color-accent); }
.theme-knob {
  position: absolute;
  top: 3px;
  left: 3px;
  width: 16px;
  height: 16px;
  border-radius: var(--radius-full);
  background: #fff;
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.25);
  transition: transform var(--transition-base);
}
.theme-track.is-dark .theme-knob { transform: translateX(18px); }
</style>
