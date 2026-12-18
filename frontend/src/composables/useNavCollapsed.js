import { ref } from 'vue'

// Whether the navigation rail is collapsed to icons. A per-browser convenience, kept
// at module level so the rail and the page grid read the same value.
const KEY = 'rag_nav_collapsed'

function read() {
  try {
    return localStorage.getItem(KEY) === '1'
  } catch {
    return false
  }
}

const collapsed = ref(read())

export function useNavCollapsed() {
  function toggle() {
    collapsed.value = !collapsed.value
    try {
      localStorage.setItem(KEY, collapsed.value ? '1' : '0')
    } catch {
      /* storage unavailable: the choice just lasts for this page view */
    }
  }
  return { collapsed, toggle }
}
