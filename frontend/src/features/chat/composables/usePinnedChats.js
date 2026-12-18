import { ref, watch } from 'vue'
import { useAuthStore } from '@/stores/auth'

// Which saved chats the person has pinned. The server has no "pinned" field, so this is a
// per-browser, per-account convenience (like the theme): it is not shared across devices.
function storageKey(userId) {
  return `rag_pinned_chats:${userId || 'anon'}`
}

function read(key) {
  try {
    const parsed = JSON.parse(localStorage.getItem(key) || '[]')
    return Array.isArray(parsed) ? parsed.filter((x) => typeof x === 'string') : []
  } catch {
    return []
  }
}

export function usePinnedChats() {
  const auth = useAuthStore()
  const pinned = ref(read(storageKey(auth.user?.user_id)))

  // Another account on the same browser must not inherit this one's pins.
  watch(() => auth.user?.user_id, (id) => { pinned.value = read(storageKey(id)) })

  function persist() {
    try {
      localStorage.setItem(storageKey(auth.user?.user_id), JSON.stringify(pinned.value))
    } catch {
      /* storage unavailable: pins last for this page view */
    }
  }

  const isPinned = (id) => pinned.value.includes(id)

  function togglePin(id) {
    pinned.value = isPinned(id) ? pinned.value.filter((x) => x !== id) : [id, ...pinned.value]
    persist()
  }

  /** Drop pins for chats that no longer exist (deleted, or never loaded). */
  function prune(existingIds) {
    const keep = pinned.value.filter((id) => existingIds.includes(id))
    if (keep.length !== pinned.value.length) {
      pinned.value = keep
      persist()
    }
  }

  return { pinned, isPinned, togglePin, prune }
}
