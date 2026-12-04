/**
 * 项目相关 API
 */
import { api } from './request'

export const projectApi = {
  list: () => api.get('/api/projects/'),
  listDeleted: () => api.get('/api/projects/?deleted=1'),
  get: (id) => api.get(`/api/projects/${id}/`),
  create: (data) => api.post('/api/projects/create/', data),
  update: (id, data) => api.put(`/api/projects/${id}/`, data),
  delete: (id) => api.del(`/api/projects/${id}/`),
  restore: (id) => api.post(`/api/projects/${id}/restore/`, {}),
  purge: (id) => api.del(`/api/projects/${id}/purge/`),
  titleCandidates: (id, data) => api.post(`/api/projects/${id}/title/candidates/`, data),
  optimizeDescription: (id, data) => api.post(`/api/projects/${id}/description-optimization/`, data),
  getStats: (id) => api.get(`/api/projects/${id}/stats/`),
}
