import { http } from '@/api/http'

// Guardrails: the policy in force, what the guardrails have been doing, and (for administrators)
// tightening a tenant's policy and reviewing decisions. The server decides who may do which.
export const guardrailsApi = {
  guardrailPolicy() {
    return http.get('/guardrails/policy').then((r) => r.data)
  },
  guardrailSummary(params) {
    return http.get('/guardrails/summary', { params }).then((r) => r.data)
  },
  guardrailEvents(params) {
    return http.get('/guardrails/events', { params }).then((r) => r.data)
  },
  reviewGuardrailEvent(id, verdict) {
    return http.post(`/guardrails/events/${id}/review`, { verdict }).then((r) => r.data)
  },
  updateTenantGuardrailPolicy(tenantId, overrides) {
    return http.put(`/guardrails/policy/tenants/${encodeURIComponent(tenantId)}`, { overrides }).then((r) => r.data)
  },
}
