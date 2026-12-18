import { computed, ref } from 'vue'
import api from '@/api/client'
import { buildCharts } from '@/features/observability/charts'

/**
 * Every dataset the dashboard shows, loaded together for one date range.
 * `params` is a ref of { start_date, end_date }.
 */
export function useAnalyticsData(params) {
  const loading = ref(false)
  const error = ref('')
  const forbidden = ref(false)
  const selectedUser = ref(null)

  const overview = ref(null)
  const users = ref({})
  const rq = ref({ totals: {} })
  const sessions = ref({ totals: {} })
  const features = ref({})
  const errors = ref({ totals: {} })
  const feedback = ref({ totals: {} })
  const endpoints = ref({})
  const activity = ref({})
  const rag = ref({})
  const health = ref({})

  // Safe accessor so the template never has to guard every nested field.
  const ov = computed(() => overview.value || { users: {}, requests: {}, sessions: {}, errors: {} })

  const charts = computed(() => buildCharts({
    overview: overview.value, rq: rq.value, errors: errors.value,
    feedback: feedback.value, features: features.value,
  }))

  async function loadAll() {
    loading.value = true
    error.value = ''
    forbidden.value = false
    try {
      const p = params.value
      // Fetched together so every section reflects the same date range; the
      // dashboard is admin-only and low-traffic, so parallel reads are fine.
      const [ovr, usr, req, ses, fea, err, fbk, end, act, ragd, hlt] = await Promise.all([
        api.analyticsOverview(p), api.analyticsUsers(p), api.analyticsRequests(p),
        api.analyticsSessions(p), api.analyticsFeatures(p), api.analyticsErrors(p),
        api.analyticsFeedback(p), api.analyticsEndpoints(p), api.analyticsActivity(p),
        api.analyticsRag(p), api.analyticsHealth(),
      ])
      overview.value = ovr; users.value = usr; rq.value = req; sessions.value = ses
      features.value = fea; errors.value = err; feedback.value = fbk
      endpoints.value = end; activity.value = act; rag.value = ragd; health.value = hlt
    } catch (e) {
      if (e?.response?.status === 403) forbidden.value = true
      else error.value = e?.response?.data?.detail || e.message || 'Failed to load analytics.'
    } finally {
      loading.value = false
    }
  }

  async function openUser(row) {
    try {
      selectedUser.value = await api.analyticsUser(row.user_id, params.value)
    } catch (e) {
      error.value = e?.response?.data?.detail || 'Could not load that user.'
    }
  }

  function closeUser() {
    selectedUser.value = null
  }

  return {
    loading, error, forbidden, selectedUser,
    overview, users, rq, sessions, features, errors, feedback, endpoints, activity, rag, health,
    ov, charts, loadAll, openUser, closeUser,
  }
}
