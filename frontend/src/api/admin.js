/**
 * Admin dashboard API. Thin on purpose: every call maps to one backend endpoint,
 * and every permission decision is the server's. The UI hides what a role cannot
 * do (see stores/adminCaps.js) but never relies on that to protect anything.
 */
import { http } from './client'

const get = (url, params) => http.get(url, { params }).then((r) => r.data)

export const adminApi = {
  capabilities: () => get('/admin/capabilities'),
  overview: (days = 7) => get('/admin/overview', { days }),
  observability: (params) => get('/admin/observability', params),

  // Documents (inventory + actions)
  documents: (params) => get('/admin/documents', params),
  reindexDocument: (id) => http.post(`/admin/documents/${encodeURIComponent(id)}/reindex`).then((r) => r.data),
  deleteDocument: (id) => http.delete(`/documents/${encodeURIComponent(id)}`),
  jobs: () => get('/progress'),

  // Evaluation reports (platform)
  evaluations: () => get('/admin/evaluations'),
  evaluation: (name) => get(`/admin/evaluations/${encodeURIComponent(name)}`),

  // Users
  users: (params) => get('/auth/admin/users', params),
  createUser: (payload) => http.post('/auth/admin/users', payload).then((r) => r.data),
  updateUser: (id, payload) => http.patch(`/auth/admin/users/${encodeURIComponent(id)}`, payload).then((r) => r.data),
  revokeSessions: (id) => http.post(`/auth/admin/users/${encodeURIComponent(id)}/revoke-sessions`),

  // Pipeline diagnostics (stage telemetry, findings, model-call ledger, caches, benchmark comparison)
  diagCapabilities: () => get('/admin/diagnostics/capabilities'),
  diagHealth: (params) => get('/admin/diagnostics/health', params),
  diagStages: (params) => get('/admin/diagnostics/stages', params),
  diagFindings: (params) => get('/admin/diagnostics/findings', params),
  diagAlerts: (params) => get('/admin/diagnostics/alerts', params),
  diagEvaluateAlerts: (hours) => http.post('/admin/diagnostics/alerts/evaluate', null, { params: { hours } }).then((r) => r.data),
  diagBaseline: () => get('/admin/diagnostics/baseline'),
  diagPinBaseline: (payload) => http.post('/admin/diagnostics/baseline', payload).then((r) => r.data),
  diagTraces: (params) => get('/admin/diagnostics/traces', params),
  diagTrace: (id) => get(`/admin/diagnostics/traces/${encodeURIComponent(id)}`),
  diagModelCalls: (params) => get('/admin/diagnostics/model-calls', params),
  diagCaches: (params) => get('/admin/diagnostics/caches', params),
  diagQuality: (params) => get('/admin/diagnostics/quality', params),
  diagCoverage: (params) => get('/admin/diagnostics/coverage', params),
  diagThresholds: () => get('/admin/diagnostics/thresholds'),
  diagBenchmarks: () => get('/admin/diagnostics/benchmarks'),
  diagDiagnoseBenchmark: (name) => get('/admin/diagnostics/benchmarks/diagnose', { name }),
  diagCompareBenchmarks: (current, baseline) => get('/admin/diagnostics/benchmarks/compare', { current, baseline }),
  diagStrategies: (k) => get('/admin/diagnostics/benchmarks/strategies', { k }),

  // Audit + configuration
  audit: (params) => get('/audit', params),
  verifyAudit: () => get('/audit/verify'),
  config: () => get('/admin/config'),
  mcpThresholds: () => get('/mcp/thresholds'),
  setMcpThresholds: (payload) => http.put('/mcp/thresholds', payload).then((r) => r.data),
}

export default adminApi
