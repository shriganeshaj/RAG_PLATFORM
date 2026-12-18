import axios from 'axios'

/**
 * Backend liveness probe: a plain GET /api/health, deliberately outside the
 * authenticated client (no cookies, CSRF header or refresh handling needed).
 * Resolves true when the backend answers, false on any failure.
 */
export async function checkBackendHealth() {
  try {
    await axios.get('/api/health')
    return true
  } catch {
    return false
  }
}
