/**
 * 提示词工作台 API（注册表 + 优化）
 *
 * 合并自 api/prompts.js 和 api/promptOptimization.js。
 * 后端 app：apps/prompt（合并自 prompt_registry + prompt_optimization）。
 *
 * 提示词的运行时唯一真源是各 app 的 prompts.py 常量，
 * 采纳优化结果的方式是「人工复制 → 改代码 → 重启」。
 */
import { api } from './request'

// ==================== 注册表 ====================

export const promptRegistryApi = {
  /** 提示词列表（不返回正文），支持 app / group / keyword / editable 过滤 */
  listPrompts: (params) => api.get('/api/prompt/', { params }),

  /** 提示词详情（代码版本正文 + 存档版本历史摘要） */
  getPrompt: (key) => api.get(`/api/prompt/${encodeURIComponent(key)}/`),

  /** 单版本详情（存档版本，含正文） */
  getRevision: (revisionId) => api.get(`/api/prompt/revisions/${revisionId}/`),

  /** 软删除存档版本 */
  deleteRevision: (revisionId) => api.del(`/api/prompt/revisions/${revisionId}/`),

  /** 试渲染（与运行时同一套渲染逻辑） */
  renderPreview: (key, data) =>
    api.post(`/api/prompt/${encodeURIComponent(key)}/render/`, data),
}

// ==================== 优化 ====================

export const promptOptimizationApi = {
  /** 可优化场景列表（含历史优化次数） */
  listScenes: () => api.get('/api/prompt/optimization/scenes/'),

  /** 场景当前生产提示词与存档历史 */
  getScene: (sceneKey) => api.get(`/api/prompt/optimization/scenes/${sceneKey}/`),

  /** 优化任务列表（可按 scene 过滤） */
  listRuns: (params, options) => api.get('/api/prompt/optimization/runs/', { params, ...options }),

  /** 启动优化任务 */
  start: (data) => api.post('/api/prompt/optimization/start/', data),

  /** 状态（轮次进度、评分趋势、Token 消耗与预估费用） */
  getStatus: (runId, options) => api.get(`/api/prompt/optimization/${runId}/status/`, options),

  /** 进度订阅（SSE 流地址，配合 api/sse.js 的 createSseController 使用） */
  streamUrl: (runId) => `/api/prompt/optimization/${runId}/stream/`,

  /** 结果（最优提示词 + 各轮详情） */
  getResult: (runId, options) => api.get(`/api/prompt/optimization/${runId}/result/`, options),

  /** 把某轮结果存档为优化版本（供人工复制采纳，不参与运行时取词） */
  apply: (runId, data) => api.post(`/api/prompt/optimization/${runId}/apply/`, data || {}),

  /** 停止运行中的任务 */
  stop: (runId) => api.post(`/api/prompt/optimization/${runId}/stop/`),
}

// ==================== 工作台聚合 ====================

export const promptWorkspaceApi = {
  /** 工作台聚合数据（列表 + 优化统计） */
  getWorkspace: () => api.get('/api/prompt/workspace/'),
}

// ==================== 测试集管理 ====================

export const promptTestSampleApi = {
  /** 获取指定 key 的测试样例列表 */
  list: (key) => api.get(`/api/prompt/${encodeURIComponent(key)}/test-samples/`),

  /** 新增测试样例 */
  create: (key, data) => api.post(`/api/prompt/${encodeURIComponent(key)}/test-samples/`, data),

  /** 更新测试样例 */
  update: (sampleId, data) => api.put(`/api/prompt/test-samples/${sampleId}/`, data),

  /** 删除测试样例 */
  delete: (sampleId) => api.del(`/api/prompt/test-samples/${sampleId}/`),

  /** 启用/禁用测试样例 */
  toggle: (sampleId, isActive) =>
    api.patch(`/api/prompt/test-samples/${sampleId}/`, { is_active: isActive }),
}

export default {
  ...promptRegistryApi,
  ...promptOptimizationApi,
  ...promptWorkspaceApi,
  ...promptTestSampleApi,
}
