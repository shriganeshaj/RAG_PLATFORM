<template>
  <Teleport to="body">
    <div v-if="open" class="adm-overlay" @mousedown.self="cancel">
      <div
        ref="dialog" class="adm-dialog" role="dialog" aria-modal="true"
        :aria-labelledby="titleId" :aria-describedby="bodyId" @keydown.esc.stop.prevent="cancel"
        @keydown.tab="trapTab"
      >
        <h2 :id="titleId" class="adm-dialog-title">{{ title }}</h2>
        <div :id="bodyId" class="adm-dialog-body">
          <p v-if="message">{{ message }}</p>
          <slot />
        </div>
        <p v-if="error" class="adm-dialog-error" role="alert">{{ error }}</p>
        <div class="adm-dialog-actions">
          <button ref="cancelBtn" type="button" class="adm-btn" :disabled="busy" data-test="cancel" @click="cancel">
            Cancel
          </button>
          <button
            type="button" class="adm-btn" :class="danger ? 'adm-btn-danger' : 'adm-btn-primary'"
            :disabled="busy || confirmDisabled" data-test="confirm" @click="$emit('confirm')"
          >
            <span v-if="busy" class="adm-spinner" aria-hidden="true"></span>{{ busy ? busyLabel : confirmLabel }}
          </button>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<script setup>
import { nextTick, ref, watch } from 'vue'

/**
 * Confirmation for sensitive actions. The parent owns the work: it listens for
 * `confirm`, sets `busy` while the request runs, shows a failure through `error`
 * (the dialog stays open so nothing is lost), and closes it on success.
 *
 * Focus moves to Cancel on open (the safe default for a destructive prompt), is
 * kept inside the dialog, and returns to whatever opened it on close.
 */
const props = defineProps({
  open: { type: Boolean, default: false },
  title: { type: String, required: true },
  message: { type: String, default: '' },
  confirmLabel: { type: String, default: 'Confirm' },
  busyLabel: { type: String, default: 'Working…' },
  danger: { type: Boolean, default: false },
  busy: { type: Boolean, default: false },
  error: { type: String, default: '' },
  confirmDisabled: { type: Boolean, default: false },
})
const emit = defineEmits(['confirm', 'cancel'])

const uid = Math.random().toString(36).slice(2, 8)
const titleId = `adm-dlg-title-${uid}`
const bodyId = `adm-dlg-body-${uid}`
const dialog = ref(null)
const cancelBtn = ref(null)
let opener = null

function cancel() {
  if (!props.busy) emit('cancel')
}

function trapTab(event) {
  const focusable = dialog.value?.querySelectorAll('button:not([disabled]), input, select, textarea, [href]')
  if (!focusable || !focusable.length) return
  const first = focusable[0]
  const last = focusable[focusable.length - 1]
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault()
    last.focus()
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault()
    first.focus()
  }
}

watch(() => props.open, async (isOpen) => {
  if (isOpen) {
    opener = document.activeElement
    await nextTick()
    cancelBtn.value?.focus()
  } else if (opener && typeof opener.focus === 'function') {
    opener.focus()
    opener = null
  }
})
</script>
