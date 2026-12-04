/**
 * 大纲相关 API
 */
import { api } from './request'

export const outlineApi = {
  // 版本列表（每项含 worldview_id / worldview_version / is_locked）
  getVersions: (projectId) => api.get(`/api/projects/${projectId}/outline/versions/`),

  // 版本详情
  getVersion: (projectId, versionId) => api.get(`/api/projects/${projectId}/outline/versions/${versionId}/`),

  // 加载版本
  loadVersion: (projectId, versionId) => api.get(`/api/projects/${projectId}/outline/versions/${versionId}/load/`),

  // 保存版本
  saveVersion: (projectId, data) => api.post(`/api/projects/${projectId}/outline/versions/save/`, data),

  // 指定世界观的槽位行（worldview_id 必填）
  getLatest: (projectId, worldviewId) => api.get(`/api/projects/${projectId}/outline/latest/`, { params: { worldview_id: worldviewId } }),

  // 复制来源列表（项目内全部正式版本，含「未绑定（历史）」）
  copySources: (projectId) => api.get(`/api/projects/${projectId}/outline/copy-sources/`),

  // 读取复制源正文（复制不落库）
  copyContent: (projectId, versionId) => api.get(`/api/projects/${projectId}/outline/copy-sources/${versionId}/`),

  // 删除大纲（级联软删，单版本）
  deleteOutline: (projectId, versionId) => api.post(`/api/projects/${projectId}/outline/delete/`, { version_id: versionId }),

  // 恢复大纲（级联恢复到顶 + 向下其卷版本）
  restoreOutline: (projectId, versionId) => api.post(`/api/projects/${projectId}/outline/restore/`, { version_id: versionId }),

  // 清理影响预览（返回将被物理删除的其它大纲版本及其下游数据量，供警示弹窗展示）
  previewCleanup: (projectId, keepOutlineId) =>
    api.get(`/api/projects/${projectId}/outline/cleanup/`, {
      params: { keep_outline_id: keepOutlineId },
    }),

  // 清理非主线版本（物理删除项目内其它全部大纲版本及其下游数据，不可恢复）
  cleanupVersions: (projectId, keepOutlineId) =>
    api.post(`/api/projects/${projectId}/outline/cleanup/`, { keep_outline_id: keepOutlineId }),

  // 锁定大纲
  lock: (projectId, versionId) => api.post(`/api/projects/${projectId}/outline/lock/`, { version_id: versionId }),

  // 解锁大纲
  unlock: (projectId, versionId) => api.post(`/api/projects/${projectId}/outline/unlock/`, { version_id: versionId }),

  // 聊天
  chat: (projectId, data) => api.post(`/api/projects/${projectId}/outline/chat/`, data),

  // 删除聊天历史
  deleteChatHistory: (projectId) => api.post(`/api/projects/${projectId}/outline/chat-history/delete/`),
}

/**
 * 流式端点 URL 构建器（配合 @/api/sse 使用）
 */
export const outlineUrls = {
  // 冲突检查（SSE，结果不落库）
  conflictCheck: (pid) => `/api/projects/${pid}/outline/conflict-check/`,
}
