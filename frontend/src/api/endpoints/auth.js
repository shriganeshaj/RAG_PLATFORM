import { http } from '@/api/http'

// Auth: login/register/refresh respond {user, expires_in_seconds}; the tokens themselves arrive only as HttpOnly cookies.
export const authApi = {
  register(payload) {
    return http.post('/auth/register', payload).then((r) => r.data)
  },
  login(payload) {
    return http.post('/auth/login', payload).then((r) => r.data)
  },
  refresh() {
    return http.post('/auth/refresh', null, { _skipRefresh: true }).then((r) => r.data)
  },
  me() {
    return http.get('/auth/me').then((r) => r.data)
  },
  logout() {
    return http.post('/auth/logout')
  },
  adminListUsers(params) {
    return http.get('/auth/admin/users', { params }).then((r) => r.data)
  },
  adminUpdateUser(userId, payload) {
    return http.patch(`/auth/admin/users/${userId}`, payload).then((r) => r.data)
  },
}
