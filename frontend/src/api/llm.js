/**
 * LLM 域 API（对应后端 `apps/llm`）
 *
 * 两个入口：
 * - 失败分析：`GET /api/llm/failures/`（TokenUsageView 的失败分析区块）
 * - 服务商预设 CRUD：`/api/llm/provider-presets/`（LlmConfigView 的预设编辑弹窗）
 *
 * 注意：Token 用量统计仍走 `tokenUsage.js`（其接口本期未迁移，路径不变）。
 */
import { api } from './request'

export const llmApi = {
  /**
   * 失败分析聚合（模块 · 提示词 · 失败原因 三元组 + 分面筛选 + 分页）
   * @param {Object} params
   * @param {string} [params.start] YYYY-MM-DD
   * @param {string} [params.end] YYYY-MM-DD
   * @param {number|string} [params.project_id]
   * @param {string} [params.module] 业务模块 key（世界观 / 大纲 / 卷 / 章节 / 提示词优化 …）
   * @param {string} [params.scene] 基准场景 key（后端自动带上 _repair / _retry）
   * @param {string} [params.error_type] 失败原因分类（unknown 同时匹配历史空值）
   * @param {'wasted_cost'|'failed_attempts'|'failed_requests'} [params.order_by]
   * @param {boolean} [params.exclude_legacy] 是否排除 legacy-* 历史记录
   * @param {number} [params.page] 页码（默认 1）
   * @param {number} [params.page_size] 每页条数（默认 20，上限 100）
   * @returns {Promise<{order_by, summary, rows, filters, pagination, notes}>}
   */
  getFailures: (params) => api.get('/api/llm/failures/', { params }),

  /**
   * 失败趋势 + 排行（折线图 + 柱状图）
   * @param {Object} params
   * @param {string} [params.start] YYYY-MM-DD
   * @param {string} [params.end] YYYY-MM-DD
   * @param {number|string} [params.project_id]
   * @param {boolean} [params.exclude_legacy]
   * @returns {Promise<{daily, by_dimension, top}>}
   */
  getTrends: (params) => api.get('/api/llm/trends/', { params }),

  // 获取服务商预设（含 can_edit 权限标记）
  getProviderPresets: () => api.get('/api/llm/provider-presets/'),

  // 新增服务商预设（models 数组整体提交）
  createProviderPreset: (data) => api.post('/api/llm/provider-presets/', data),

  // 更新服务商预设（models 数组整体替换）
  updateProviderPreset: (code, data) => api.put(`/api/llm/provider-presets/${code}/`, data),

  // 删除服务商预设（级联删除其模型）
  deleteProviderPreset: (code) => api.del(`/api/llm/provider-presets/${code}/`),
}

export default llmApi
