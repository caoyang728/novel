/**
 * 图谱相关 API
 */
import { api } from './request'

export const graphApi = {
  // 获取图谱数据
  // params 可带 `volume_version_id`：图谱带版本隔离，跨版本关系可能互相矛盾（见 plan-volume-version-tree.md）
  getData: (projectId, params) => api.get(`/api/projects/${projectId}/graph/`, { params }),

  // 获取子图
  getSubgraph: (projectId, params) => api.get(`/api/projects/${projectId}/graph/subgraph/`, { params }),

  // 重建图谱
  rebuild: (projectId) => api.post(`/api/projects/${projectId}/graph/rebuild/`),

  // 图谱统计
  getStats: (projectId, params) => api.get(`/api/projects/${projectId}/graph/stats/`, { params }),
}
