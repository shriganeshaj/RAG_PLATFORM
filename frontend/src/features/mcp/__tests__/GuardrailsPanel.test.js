import { beforeEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'

vi.mock('@/api/client', () => ({
  default: {
    guardrailPolicy: vi.fn(), guardrailSummary: vi.fn(), guardrailEvents: vi.fn(),
    reviewGuardrailEvent: vi.fn(), updateTenantGuardrailPolicy: vi.fn(),
  },
  http: {}, sessionState: {}, onSessionExpired: vi.fn(),
}))

import api from '@/api/client'
import GuardrailsPanel from '@/features/mcp/components/GuardrailsPanel.vue'
import { useAuthStore } from '@/stores/auth'
import { settle } from '@/__tests__/helpers'

const POLICY = {
  version: '1.0-abc12345', master_switch: true, tenant_id: 'tenant_a',
  policy: {
    enabled: true, redact_secrets: true, max_query_chars: 8000, max_query_tokens: 2000, injection_action: 'flag',
    chunk_injection_action: 'quarantine', stream_policy: 'provisional', redact_pii: true, block_external_images: true,
    guard_timeout_seconds: 2,
  },
  locked: ['enabled', 'redact_secrets'],
  tenant_tunable: { max_query_chars: 'stricter-lower', max_query_tokens: 'stricter-lower', injection_action: ['flag', 'reject'],
    chunk_injection_action: ['flag', 'quarantine'], stream_policy: ['provisional', 'buffered'], redact_pii: 'stricter-on', block_external_images: 'stricter-on' },
  overrides: { platform: {}, tenant: {} },
}
const SUMMARY = {
  window_days: 7, by_action: { REJECT: 3, ABSTAIN: 1, ALLOW_WITH_REDACTION: 5 }, by_reason: { secret_redacted: 4, query_too_long: 3, context_empty: 1 },
  reviewed: { true_positive: 1, false_positive: 1 }, false_positive_rate_reviewed: 0.5, guard_errors: 2,
}
const EVENTS = [
  { id: 7, ts: '2026-10-20T09:00:00', stage: 'output', action: 'ALLOW_WITH_REDACTION', effective: 'ALLOW_WITH_REDACTION', reason: 'secret_redacted', policy_version: '1.0-abc12345', review: '' },
  { id: 8, ts: '2026-10-20T08:00:00', stage: 'input', action: 'ERROR', effective: 'ALLOW', reason: 'classifier_unavailable', policy_version: '1.0-abc12345', review: 'false_positive' },
]

let auth
beforeEach(() => {
  vi.clearAllMocks()
  auth = useAuthStore()
  auth.user = { user_id: 'u1', is_admin: true, role: 'admin' }
  api.guardrailPolicy.mockResolvedValue(structuredClone(POLICY))
  api.guardrailSummary.mockResolvedValue(structuredClone(SUMMARY))
  api.guardrailEvents.mockResolvedValue(structuredClone(EVENTS))
})

async function mountPanel() {
  const w = mount(GuardrailsPanel)
  await settle()
  return w
}

describe('GuardrailsPanel', () => {
  it('shows nothing to someone the server does not let read guardrail operations', async () => {
    api.guardrailPolicy.mockRejectedValue({ response: { status: 403 } })
    const w = await mountPanel()
    expect(w.find('[data-test=guardrails-panel]').exists()).toBe(false)
  })

  it('shows the policy version, status and what the guardrails did', async () => {
    const w = await mountPanel()
    expect(w.get('[data-test=gr-version]').text()).toBe('1.0-abc12345')
    expect(w.get('[data-test=gr-master]').text()).toBe('Enabled')
    expect(w.get('[data-test=gr-tile-refused]').text()).toContain('3')
    expect(w.get('[data-test=gr-tile-redacted]').text()).toContain('5')
    expect(w.get('[data-test=gr-tile-errors]').text()).toContain('2')
    expect(w.get('[data-test=gr-tile-fp]').text()).toContain('50%')
    expect(w.get('[data-test=gr-reasons]').text()).toContain('Secret removed from an answer')
  })

  it('marks which settings are locked, tenant-tunable or platform-only', async () => {
    const w = await mountPanel()
    const rows = Object.fromEntries(w.findAll('[data-test=gr-policy] tr').map((r) => [r.find('td').text(), r.text()]))
    expect(rows.redact_secrets).toContain('locked')
    expect(rows.max_query_chars).toContain('tenant')
    expect(rows.guard_timeout_seconds).toContain('platform')
  })

  it('lists recent decisions with reasons and does not show content', async () => {
    const w = await mountPanel()
    const first = w.get('[data-test=gr-event-7]').text()
    expect(first).toContain('Secret removed from an answer')
    expect(first).toContain('1.0-abc12345')
    expect(w.get('[data-test=gr-event-8]').text()).toContain('Error')
  })

  it('lets an administrator mark a decision a false positive and refreshes the counts', async () => {
    api.reviewGuardrailEvent.mockResolvedValue({ id: 7, review: 'false_positive' })
    const w = await mountPanel()
    await w.get('[data-test=gr-fp-7]').trigger('click')
    await settle()
    expect(api.reviewGuardrailEvent).toHaveBeenCalledWith(7, 'false_positive')
    expect(w.find('[data-test=gr-reviewed-7]').exists()).toBe(true)
    expect(api.guardrailSummary).toHaveBeenCalledTimes(2)
  })

  it('offers no review or editing to a manager', async () => {
    auth.user = { user_id: 'u2', is_admin: false, role: 'manager' }
    const w = await mountPanel()
    expect(w.find('[data-test=gr-tighten]').exists()).toBe(false)
    expect(w.find('[data-test=gr-fp-7]').exists()).toBe(false)
  })

  it('offers only the settings a tenant may change, never a locked control', async () => {
    const w = await mountPanel()
    expect(w.find('[data-test=gr-field-max_query_chars]').exists()).toBe(true)
    expect(w.find('[data-test=gr-field-redact_pii]').exists()).toBe(true)
    expect(w.find('[data-test=gr-field-redact_secrets]').exists()).toBe(false)
    expect(w.find('[data-test=gr-field-enabled]').exists()).toBe(false)
    expect(w.find('[data-test=gr-field-guard_timeout_seconds]').exists()).toBe(false)
  })

  it('sends only what was changed, merged with what was already set', async () => {
    api.updateTenantGuardrailPolicy.mockResolvedValue({})
    const policy = structuredClone(POLICY)
    policy.overrides.tenant = { max_query_tokens: 1500 }
    api.guardrailPolicy.mockResolvedValue(policy)
    const w = await mountPanel()
    await w.get('[data-test=gr-field-max_query_chars]').setValue(1000)
    await w.get('[data-test=gr-field-injection_action]').setValue('reject')
    await w.get('[data-test=gr-tighten]').trigger('submit')
    await settle()
    expect(api.updateTenantGuardrailPolicy).toHaveBeenCalledWith('tenant_a', { max_query_tokens: 1500, max_query_chars: 1000, injection_action: 'reject' })
    expect(w.find('[data-test=gr-saved]').exists()).toBe(true)
  })

  it("shows the server's reason when a change would loosen the policy", async () => {
    api.updateTenantGuardrailPolicy.mockRejectedValue({ response: { data: { detail: "'max_query_chars' would loosen the platform setting (2000); a tenant may only tighten it." } } })
    const w = await mountPanel()
    await w.get('[data-test=gr-field-max_query_chars]').setValue(6000)
    await w.get('[data-test=gr-tighten]').trigger('submit')
    await settle()
    expect(w.get('[data-test=gr-error]').text()).toContain('would loosen')
  })

  it('says so when the operator has switched the guardrails off', async () => {
    const policy = structuredClone(POLICY)
    policy.master_switch = false
    api.guardrailPolicy.mockResolvedValue(policy)
    const w = await mountPanel()
    expect(w.get('[data-test=gr-master]').text()).toContain('Disabled')
  })
})
