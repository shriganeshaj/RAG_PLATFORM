import { http } from '@/api/http'

// MCP gate, metrics and evaluation.
export const qualityApi = {
  getThresholds() {
    return http.get('/mcp/thresholds').then((r) => r.data)
  },
  updateThresholds(payload) {
    return http.put('/mcp/thresholds', payload).then((r) => r.data)
  },
  getMcpStats() {
    return http.get('/mcp/stats').then((r) => r.data)
  },
  getMetricsSummary(params = {}) {
    return http.get('/metrics/summary', { params }).then((r) => r.data)
  },
  evaluateCompare(payload) {
    return http.post('/evaluate/compare', payload).then((r) => r.data)
  },
}
