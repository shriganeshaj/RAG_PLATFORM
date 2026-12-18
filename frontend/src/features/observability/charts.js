/** Chart data builders and options for the analytics dashboard. */
import { registerCharts } from '@/utils/chartTheme'

registerCharts()

// One palette, defined once, so a series means the same thing in every chart.
const C = {
  accent: '#4f7cff', accentFill: 'rgba(79,124,255,0.14)',
  good: '#22a06b', goodFill: 'rgba(34,160,107,0.14)',
  warn: '#d98b1f', bad: '#d64545', badFill: 'rgba(214,69,69,0.16)',
  neutral: '#8b93a7',
}

function lineSet(label, rows, key, color, fill) {
  return {
    labels: rows.map((r) => r.bucket),
    datasets: [{
      label, data: rows.map((r) => r[key] ?? 0),
      borderColor: color, backgroundColor: fill, borderWidth: 2,
      pointRadius: rows.length > 40 ? 0 : 2, tension: 0.3, fill: true,
    }],
  }
}

/** Every chart the dashboard shows, keyed by name; a chart is absent until its data is. */
export function buildCharts({ overview, rq, errors, feedback, features }) {
  const c = {}
  const ovc = overview?.charts
  if (ovc) {
    c.requests = lineSet('Requests', ovc.requests_over_time, 'requests', C.accent, C.accentFill)
    c.activeUsers = lineSet('Active users', ovc.active_users_over_time, 'active_users', C.good, C.goodFill)
    c.latency = lineSet('Avg latency (ms)', ovc.requests_over_time, 'avg_latency_ms', C.warn, 'rgba(217,139,31,0.14)')
    c.sessions = {
      labels: ovc.sessions_over_time.map((r) => r.bucket),
      datasets: [{ label: 'Sessions', data: ovc.sessions_over_time.map((r) => r.sessions), backgroundColor: C.accent }],
    }
    c.errors = {
      labels: ovc.errors_over_time.map((r) => r.bucket),
      datasets: [{ label: 'Errors', data: ovc.errors_over_time.map((r) => r.errors), backgroundColor: C.bad }],
    }
  }
  if (rq.by_endpoint) {
    c.byEndpoint = {
      labels: rq.by_endpoint.slice(0, 10).map((r) => r.key),
      datasets: [{ label: 'Requests', data: rq.by_endpoint.slice(0, 10).map((r) => r.count), backgroundColor: C.accent }],
    }
  }
  if (rq.by_status_code) {
    c.byStatus = {
      labels: rq.by_status_code.map((r) => r.key),
      datasets: [{
        label: 'Requests',
        data: rq.by_status_code.map((r) => r.count),
        // Colour by outcome, so a spike in 5xx is visible without reading labels.
        backgroundColor: rq.by_status_code.map((r) =>
          Number(r.key) >= 500 ? C.bad : Number(r.key) >= 400 ? C.warn : C.good),
      }],
    }
  }
  if (errors.totals?.by_type) {
    c.errorsByType = {
      labels: errors.totals.by_type.map((r) => r.key),
      datasets: [{ label: 'Errors', data: errors.totals.by_type.map((r) => r.count), backgroundColor: C.bad }],
    }
  }
  if (feedback.over_time) {
    c.feedback = {
      labels: feedback.over_time.map((r) => r.bucket),
      datasets: [
        { label: 'Positive', data: feedback.over_time.map((r) => r.positive), backgroundColor: C.good },
        { label: 'Negative', data: feedback.over_time.map((r) => r.negative), backgroundColor: C.bad },
      ],
    }
  }
  if (features.over_time?.length) {
    // Pivot the flat (bucket, feature, count) rows into one series per feature.
    const buckets = [...new Set(features.over_time.map((r) => r.bucket))].sort()
    const names = [...new Set(features.over_time.map((r) => r.feature))]
    const palette = [C.accent, C.good, C.warn, C.bad, C.neutral, '#7c5cff']
    c.features = {
      labels: buckets,
      datasets: names.map((name, i) => ({
        label: name,
        data: buckets.map((b) => features.over_time
          .find((r) => r.bucket === b && r.feature === name)?.count ?? 0),
        borderColor: palette[i % palette.length], backgroundColor: 'transparent',
        borderWidth: 2, tension: 0.3, pointRadius: buckets.length > 40 ? 0 : 2,
      })),
    }
  }
  return c
}

const baseOpts = {
  responsive: true,
  maintainAspectRatio: false,
  interaction: { intersect: false, mode: 'index' },
  plugins: { legend: { display: false }, tooltip: { padding: 8 } },
  scales: {
    x: { grid: { display: false }, ticks: { maxRotation: 0, autoSkipPadding: 16, font: { size: 10 } } },
    y: { beginAtZero: true, grid: { color: 'rgba(140,150,170,0.14)' }, ticks: { font: { size: 10 }, precision: 0 } },
  },
}
export const lineOpts = { ...baseOpts }
export const barOpts = { ...baseOpts }
export const hBarOpts = { ...baseOpts, indexAxis: 'y' }
export const stackedBarOpts = {
  ...baseOpts,
  plugins: { ...baseOpts.plugins, legend: { display: true, position: 'bottom', labels: { boxWidth: 10, font: { size: 10 } } } },
  scales: { x: { ...baseOpts.scales.x, stacked: true }, y: { ...baseOpts.scales.y, stacked: true } },
}
