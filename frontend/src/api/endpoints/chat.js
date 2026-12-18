import { http } from '@/api/http'

// Chat, saved conversations, traces and feedback.
export const chatApi = {
  sendChat(payload) {
    return http.post('/chat', payload).then((r) => r.data)
  },
  summarizeDocument(payload) {
    return http.post('/summarize', payload).then((r) => r.data)
  },
  listConversations(params) {
    return http.get('/conversations', { params }).then((r) => r.data)
  },
  createConversation(payload) {
    return http.post('/conversations', payload).then((r) => r.data)
  },
  getConversation(id) {
    return http.get(`/conversations/${id}`).then((r) => r.data)
  },
  updateConversation(id, payload) {
    return http.put(`/conversations/${id}`, payload).then((r) => r.data)
  },
  deleteConversation(id) {
    return http.delete(`/conversations/${id}`)
  },
  listTraces(params = {}) {
    return http.get('/traces', { params }).then((r) => r.data)
  },
  getTrace(traceId) {
    return http.get(`/traces/${traceId}`).then((r) => r.data)
  },
  submitFeedback(payload) {
    return http.post('/feedback', payload).then((r) => r.data)
  },
  cancelChat(traceId) {
    return http.post(`/chat/${traceId}/cancel`).then((r) => r.data)
  },
  // Suggested follow-ups, produced after the answer: {status, followups}.
  getFollowups(traceId) {
    return http.get(`/chat/${traceId}/followups`).then((r) => r.data)
  },
}
