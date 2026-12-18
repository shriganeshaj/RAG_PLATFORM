/**
 * Chart.js setup shared by the admin charts. Colours are read from the app's CSS
 * tokens at render time, so charts follow the light/dark theme and the accent
 * picker instead of carrying their own palette.
 */
import {
  BarElement, CategoryScale, Chart as ChartJS, Filler, Legend, LinearScale,
  LineElement, PointElement, Tooltip,
} from 'chart.js'

let registered = false
export function registerCharts() {
  if (registered) return
  ChartJS.register(BarElement, LineElement, PointElement, CategoryScale, LinearScale, Tooltip, Legend, Filler)
  registered = true
}

function token(name, fallback) {
  if (typeof document === 'undefined') return fallback
  // The admin console restates the tokens on its own root (it has its own dark
  // surface), so read them from there when it is mounted.
  const root = document.querySelector('.adm-root') || document.documentElement
  const value = getComputedStyle(root).getPropertyValue(name).trim()
  return value || fallback
}

export function chartColors() {
  return {
    accent: token('--color-accent', '#0c5cab'),
    good: token('--color-allow', '#10b981'),
    warn: token('--color-warn', '#f59e0b'),
    bad: token('--color-block', '#ef4444'),
    text: token('--color-text-muted', '#9aa3b2'),
    grid: token('--color-border', '#d9dde4'),
  }
}

export function baseOptions({ legend = false, yMax, yTitle } = {}) {
  const c = chartColors()
  return {
    responsive: true,
    maintainAspectRatio: false,
    animation: { duration: 250 },
    plugins: { legend: { display: legend, labels: { color: c.text, boxWidth: 10 } } },
    scales: {
      x: { ticks: { color: c.text, maxRotation: 0, autoSkip: true }, grid: { display: false } },
      y: {
        beginAtZero: true, suggestedMax: yMax,
        ticks: { color: c.text, precision: 0 }, grid: { color: c.grid },
        title: yTitle ? { display: true, text: yTitle, color: c.text } : undefined,
      },
    },
  }
}

/** "2026-10-13" -> "13 Oct": compact day labels for the x axis. */
export function dayLabel(iso) {
  const d = new Date(`${iso}T00:00:00Z`)
  return Number.isNaN(d.getTime())
    ? iso
    : d.toLocaleDateString(undefined, { day: 'numeric', month: 'short', timeZone: 'UTC' })
}
