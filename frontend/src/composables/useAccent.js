import { onMounted, ref } from 'vue'

// The brand accent is customisable. Indigo is the default and comes straight from
// the stylesheet; the others are applied as inline custom properties on <html>,
// which outrank both theme blocks, so the choice holds in light and dark alike.
const ACCENT_KEY = 'rag_accent'
const ACCENT_VARS = [
  '--dash-primary', '--dash-secondary', '--color-accent', '--color-accent-2',
  '--color-accent-weak', '--color-accent-soft', '--color-accent-border',
  '--gradient-accent', '--gradient-accent-soft', '--shadow-accent',
]
export const ACCENTS = [
  { key: 'indigo', label: 'Indigo', swatch: '#5b3fe0', primary: '#5b3fe0', secondary: '#4a2fc7', start: '#7a5cf0', rgb: '91, 63, 224' },
  { key: 'blue', label: 'Blue', swatch: '#1f6fd6', primary: '#1f6fd6', secondary: '#1556ad', start: '#3b8cf0', rgb: '31, 111, 214' },
  { key: 'emerald', label: 'Emerald', swatch: '#0f8a6a', primary: '#0f8a6a', secondary: '#065f46', start: '#10b981', rgb: '15, 138, 106' },
  { key: 'rose', label: 'Rose', swatch: '#c2185b', primary: '#c2185b', secondary: '#9d174d', start: '#e11d48', rgb: '194, 24, 91' },
  { key: 'amber', label: 'Amber', swatch: '#c2410c', primary: '#c2410c', secondary: '#9a3412', start: '#f59e0b', rgb: '194, 65, 12' },
]
const DEFAULT_ACCENT = ACCENTS[0].key

/** Write an accent's custom properties onto <html>; the default clears them so the stylesheet wins. */
export function applyAccent(key) {
  const style = document.documentElement.style
  const a = ACCENTS.find((x) => x.key === key) || ACCENTS[0]
  if (a.key === DEFAULT_ACCENT) {
    ACCENT_VARS.forEach((v) => style.removeProperty(v))
  } else {
    style.setProperty('--dash-primary', a.primary)
    style.setProperty('--dash-secondary', a.secondary)
    style.setProperty('--color-accent', a.primary)
    style.setProperty('--color-accent-2', a.secondary)
    style.setProperty('--color-accent-weak', `rgba(${a.rgb}, 0.08)`)
    style.setProperty('--color-accent-soft', `rgba(${a.rgb}, 0.15)`)
    style.setProperty('--color-accent-border', `rgba(${a.rgb}, 0.38)`)
    style.setProperty('--gradient-accent', `linear-gradient(135deg, ${a.start} 0%, ${a.primary} 55%, ${a.secondary} 100%)`)
    style.setProperty('--gradient-accent-soft', `linear-gradient(135deg, rgba(${a.rgb}, 0.12), rgba(${a.rgb}, 0.04))`)
    style.setProperty('--shadow-accent', `0 4px 16px rgba(${a.rgb}, 0.28)`)
  }
  return a.key
}

/** The selected accent colour: restored on mount, persisted when changed. */
export function useAccent() {
  const accent = ref(DEFAULT_ACCENT)

  function setAccent(key) {
    accent.value = applyAccent(key)
    localStorage.setItem(ACCENT_KEY, key)
  }

  onMounted(() => {
    accent.value = applyAccent(localStorage.getItem(ACCENT_KEY) || DEFAULT_ACCENT)
  })

  return { accent, setAccent }
}
