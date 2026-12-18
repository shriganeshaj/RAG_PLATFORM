import { onMounted, ref } from 'vue'

// Light is the product's face, so it is the default. The OS setting is deliberately NOT
// consulted: the interface is designed light-first, and an unset installation should show
// that design rather than whatever the machine happens to prefer. A user who picks dark
// gets dark, and it sticks.
const THEME_KEY = 'rag_theme'
const DEFAULT_THEME = 'light'

/** Light/dark theme state, written to <html data-theme> and persisted once chosen. */
export function useTheme() {
  const theme = ref(DEFAULT_THEME)

  function applyTheme(next, persist) {
    theme.value = next
    document.documentElement.setAttribute('data-theme', next)
    if (persist) localStorage.setItem(THEME_KEY, next)
  }

  function toggleTheme() {
    applyTheme(theme.value === 'dark' ? 'light' : 'dark', true)
  }

  onMounted(() => {
    const saved = localStorage.getItem(THEME_KEY)
    applyTheme(saved === 'dark' || saved === 'light' ? saved : DEFAULT_THEME, false)
  })

  return { theme, toggleTheme }
}
