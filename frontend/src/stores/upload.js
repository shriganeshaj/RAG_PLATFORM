/**
 * The upload-progress dialog's state, kept outside any one page so that
 * minimizing it, or navigating away, does not lose the upload being followed.
 *
 *   items  one entry per file: { key, name, id|null, uploading, error }
 *   open   whether the dialog is showing (false = minimized to the corner)
 *
 * The dialog is rendered by CollectionsView; the corner ProgressPanel and the
 * "view progress" pill reopen it through these actions.
 */
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

export const useUploadStore = defineStore('upload', () => {
  const open = ref(false)
  const items = ref([])

  const hasSession = computed(() => items.value.length > 0)

  /** Bring a minimized upload dialog back. No-op when there is nothing to show. */
  function reopen() {
    if (items.value.length) open.value = true
  }

  function minimize() {
    open.value = false
  }

  /** Finished with it (Done): forget the session. */
  function clear() {
    open.value = false
    items.value = []
  }

  return { open, items, hasSession, reopen, minimize, clear }
})
