<template>
  <div class="panel create-panel">
    <input v-model="nameModel" class="text-input" placeholder="Collection name" @keyup.enter="emit('submit')" />
    <input v-model="descriptionModel" class="text-input" placeholder="Description (optional)" @keyup.enter="emit('submit')" />
    <label class="vis-field">
      <span class="vis-label">Who can see it</span>
      <select v-model="visibilityModel" class="text-input" aria-label="Who can see this collection">
        <option value="private">Only me (and administrators)</option>
        <option value="tenant">Everyone in my workspace</option>
      </select>
    </label>
    <div v-if="error" class="vis-error" role="alert">{{ error }}</div>
    <div class="create-actions">
      <button class="submit-btn" :disabled="!name.trim() || creating" @click="emit('submit')">
        {{ creating ? 'Creating…' : 'Create' }}
      </button>
      <button class="cancel-btn" @click="emit('cancel')">Cancel</button>
    </div>
  </div>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  name: { type: String, default: '' },
  description: { type: String, default: '' },
  visibility: { type: String, default: 'private' },
  error: { type: [String, Object, Array], default: '' }, // server detail, verbatim
  creating: { type: Boolean, default: false },
})
const emit = defineEmits(['update:name', 'update:description', 'update:visibility', 'submit', 'cancel'])

const nameModel = computed({ get: () => props.name, set: (v) => emit('update:name', v) })
const descriptionModel = computed({ get: () => props.description, set: (v) => emit('update:description', v) })
const visibilityModel = computed({ get: () => props.visibility, set: (v) => emit('update:visibility', v) })
</script>

<style scoped>
.create-panel {
  display: flex;
  flex-wrap: wrap;
  gap: var(--space-3);
  padding: var(--space-4);
  margin-bottom: var(--space-5);
}
.create-actions { display: flex; gap: var(--space-2); }

.text-input {
  flex: 1;
  min-width: 160px;
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  color: var(--color-text);
  padding: 9px var(--space-3);
  border-radius: var(--radius-sm);
  font-size: 13px;
  outline: none;
  transition: border-color 0.15s, box-shadow 0.15s;
}
.text-input:focus { border-color: var(--color-accent); box-shadow: 0 0 0 3px var(--color-accent-weak); }

.vis-field { display: flex; flex-direction: column; gap: 6px; }
.vis-label { font-size: 11.5px; font-weight: 600; color: var(--color-text-muted); }
.vis-error { font-size: 12.5px; color: var(--color-block); }

.submit-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  background: var(--gradient-accent);
  box-shadow: var(--shadow-accent);
  color: var(--color-accent-contrast);
  border: none;
  padding: 9px var(--space-4);
  border-radius: var(--radius-md);
  font-weight: 600;
  font-size: 13px;
  cursor: pointer;
  white-space: nowrap;
  transition: opacity var(--transition-fast);
}
.submit-btn:hover:not(:disabled) { opacity: 0.88; }
.submit-btn:disabled { opacity: 0.4; cursor: not-allowed; }

.cancel-btn {
  background: var(--color-surface);
  border: 1px solid var(--color-border);
  color: var(--color-text-muted);
  padding: 9px var(--space-4);
  border-radius: var(--radius-md);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition: border-color var(--transition-fast), color var(--transition-fast);
}
.cancel-btn:hover { border-color: var(--color-border-strong); color: var(--color-text); }
</style>
