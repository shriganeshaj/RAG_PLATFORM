import { http } from '@/api/http'

// Analytics: every endpoint takes the same start_date/end_date filter, so the dashboard applies one date range across every card and chart.
export const analyticsApi = {
  analyticsOverview(params) {
    return http.get('/analytics/overview', { params }).then((r) => r.data)
  },
  analyticsUsers(params) {
    return http.get('/analytics/users', { params }).then((r) => r.data)
  },
  analyticsUser(userId, params) {
    return http.get(`/analytics/users/${userId}`, { params }).then((r) => r.data)
  },
  analyticsRequests(params) {
    return http.get('/analytics/requests', { params }).then((r) => r.data)
  },
  analyticsSessions(params) {
    return http.get('/analytics/sessions', { params }).then((r) => r.data)
  },
  analyticsFeatures(params) {
    return http.get('/analytics/features', { params }).then((r) => r.data)
  },
  analyticsErrors(params) {
    return http.get('/analytics/errors', { params }).then((r) => r.data)
  },
  analyticsFeedback(params) {
    return http.get('/analytics/feedback', { params }).then((r) => r.data)
  },
  analyticsEndpoints(params) {
    return http.get('/analytics/endpoints', { params }).then((r) => r.data)
  },
  analyticsActivity(params) {
    return http.get('/analytics/activity', { params }).then((r) => r.data)
  },
  analyticsRag(params) {
    return http.get('/analytics/rag', { params }).then((r) => r.data)
  },
  analyticsHealth() {
    return http.get('/analytics/health').then((r) => r.data)
  },
  usageOverview(params) {
    return http.get('/analytics/usage/overview', { params }).then((r) => r.data)
  },
}
