<template>
  <ol class="adm-pipe" data-test="pipeline">
    <li v-for="(stage, i) in stages" :key="stage.key" class="adm-pipe-step">
      <div class="adm-pipe-node" :class="`adm-tone-${stage.tone}`">
        <Icon :name="stage.icon" :size="18" />
      </div>
      <div class="adm-pipe-name">{{ stage.label }}</div>
      <div class="adm-pipe-status" :class="`adm-tone-${stage.tone}`">{{ stage.status }}</div>
      <div class="adm-pipe-detail">{{ stage.detail || '\u00a0' }}</div>
      <span v-if="i < stages.length - 1" class="adm-pipe-link" aria-hidden="true" />
    </li>
  </ol>
</template>

<script setup>
import Icon from '@/components/Icon.vue'

// stages: [{ key, label, icon, status, tone: 'good' | 'warn' | 'bad' | 'muted', detail }]
defineProps({ stages: { type: Array, required: true } })
</script>
