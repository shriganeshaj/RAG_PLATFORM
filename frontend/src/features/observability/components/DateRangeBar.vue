<template>
  <div class="filter-bar">
    <!-- Time filters — every card and chart below respects this range. -->
    <div class="preset-group">
      <button
        v-for="p in presets" :key="p.key"
        class="preset" :class="{ 'preset-active': activePreset === p.key }"
        @click="emit('preset', p.key)"
      >{{ p.label }}</button>
    </div>
    <div class="custom-range">
      <input
        type="date" :value="startDate" class="date-input"
        @input="emit('update:startDate', $event.target.value)" @change="emit('custom')"
      />
      <span class="range-dash">→</span>
      <input
        type="date" :value="endDate" class="date-input"
        @input="emit('update:endDate', $event.target.value)" @change="emit('custom')"
      />
    </div>
  </div>
</template>

<script setup>
defineProps({
  presets: { type: Array, required: true },
  activePreset: { type: String, required: true },
  startDate: { type: String, default: '' },
  endDate: { type: String, default: '' },
})
const emit = defineEmits(['preset', 'custom', 'update:startDate', 'update:endDate'])
</script>

<style scoped>
.filter-bar {
  display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-3);
  padding: var(--space-2) var(--space-3); margin-bottom: var(--space-4);
  background: var(--color-surface-sunken); border: 1px solid var(--color-border-subtle);
  border-radius: var(--radius-md);
}
.preset-group { display: flex; gap: 2px; }
.preset {
  border: 1px solid transparent; background: transparent; cursor: pointer;
  padding: 5px 11px; border-radius: var(--radius-sm); font-size: 12px; font-weight: 600;
  color: var(--color-text-muted); transition: all var(--transition-base);
}
.preset:hover { color: var(--color-text); background: var(--color-surface); }
.preset-active { background: var(--color-surface); border-color: var(--color-accent); color: var(--color-accent); }
.custom-range { display: flex; align-items: center; gap: var(--space-2); margin-left: auto; }
.range-dash { color: var(--color-text-faint); font-size: 12px; }
.date-input {
  background: var(--color-surface); border: 1px solid var(--color-border);
  border-radius: var(--radius-sm); padding: 5px 8px; font-size: 12px;
  color: var(--color-text); font-family: var(--font-mono);
}
</style>
