/**
 * 卷相关 API
 */
import { api } from './request'

export const volumeApi = {
  // 版本列表
  getVersions: (projectId) => api.get(`/api/projects/${projectId}/volume-versions/`),

  // 新建空白卷版本（绑定指定大纲版本，不含任何卷）
  createVersion: (projectId, data) => api.post(`/api/projects/${projectId}/volume-versions/new/`, data),

  // 版本详情
  getVersion: (projectId, versionId) => api.get(`/api/projects/${projectId}/volume-versions/${versionId}/`),

  // 保存版本（覆盖当前版本的卷数据，PUT）
  updateVersion: (projectId, versionId, data) => api.put(`/api/projects/${projectId}/volume-versions/${versionId}/`, data),

  // 删除版本
  deleteVersion: (projectId, versionId) => api.del(`/api/projects/${projectId}/volume-versions/${versionId}/`),

  // 另存为新版本
  saveVersion: (projectId, versionId, data) => api.post(`/api/projects/${projectId}/volume-versions/${versionId}/save/`, data),

  // 恢复被软删的卷版本
  restoreVersion: (projectId, versionId) => api.post(`/api/projects/${projectId}/volume-versions/${versionId}/restore/`, {}),

  // 彻底删除卷版本（物理删除，不可恢复；需版本已删除且犹豫期已满）
  purgeVersion: (projectId, versionId) => api.del(`/api/projects/${projectId}/volume-versions/${versionId}/purge/`),

  // 从指定卷版本继承下游数据（角色 / 时间线）
  inheritVersion: (projectId, versionId, sourceVersion) =>
    api.post(`/api/projects/${projectId}/volume-versions/${versionId}/inherit/`, { source_version: sourceVersion }),

  // 定稿/锁定版本（切换锁定状态）
  finalizeVersion: (projectId, versionId) => api.post(`/api/projects/${projectId}/volume-versions/${versionId}/finalize/`),

  // 结构校验 + 质量评分（Phase 3）
  evaluateVersion: (projectId, versionId) => api.post(`/api/projects/${projectId}/volume-versions/${versionId}/evaluate/`),

  // 聊天（流式）
  chat: (projectId, versionId, data) => api.post(`/api/projects/${projectId}/volume-versions/${versionId}/chat/`, data),

  // 单卷锁定/解锁（PUT）
  lockVolume: (projectId, volumeId, isLocked) => api.put(`/api/projects/${projectId}/volumes/${volumeId}/lock/`, { is_locked: isLocked }),

  // 删除单个卷（永久删除；卷版本保留，删光即 0 卷空版本）
  deleteVolume: (projectId, volumeId) => api.del(`/api/projects/${projectId}/volumes/${volumeId}/`),

  // 清空单卷大纲（plan / content 归零；chapter_action: keep / hard_delete，
  // hard_delete 需 confirm_text 与卷名精确匹配）
  clearOutline: (projectId, volumeId, data) => api.post(`/api/projects/${projectId}/volumes/${volumeId}/outline/clear/`, data),

  // 生成单卷大纲（流式）
  generateVolume: (projectId, volumeId) => api.post(`/api/projects/${projectId}/volumes/${volumeId}/generate/`, {}),

  // AI 优化单卷（流式）
  optimize: (projectId, data) => api.post(`/api/projects/${projectId}/volumes/optimize/`, data),

  // ---- SSE 流式端点（供 api/sse.js 的 streamRequest 使用）----

  // 单卷 AI 优化（流式）
  optimizeStreamUrl: (projectId) => `/api/projects/${projectId}/volumes/optimize/`,

  // 卷对话（流式，字段级 patch）
  chatStreamUrl: (projectId, versionId) => `/api/projects/${projectId}/volume-versions/${versionId}/chat/`,
}
