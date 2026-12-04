/**
 * Token 用量相关 API
 */
import { api } from './request'

export const tokenUsageApi = {
  getToday: () => api.get('/api/token-usage/today/'),
  getStats: (params) => api.get('/api/token-usage/stats/', { params }),
  /** 按任务（trace_id）聚合：一次前端请求 = 一行 */
  getTraceSummary: (params) => api.get('/api/llm/trace-summary/', { params }),
  /** 全量 API 请求日志明细 */
  getApiRequestLogs: (params) => api.get('/api/llm/api-requests/', { params }),
}
