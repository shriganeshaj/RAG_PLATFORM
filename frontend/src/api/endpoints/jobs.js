import { http } from '@/api/http'

// Long-running background jobs (ingestion, summarization).
export const jobsApi = {
  listProgress() {
    return http.get('/progress').then((r) => r.data)
  },
  cancelJob(jobId) {
    return http.post(`/progress/${jobId}/cancel`).then((r) => r.data)
  },
}
