/**
 * 章节相关 API
 *
 * URL 约定（RESTful）：
 * - 集合级：`/chapters/`、`/chapters/<动作>/`（volume_id 走 query string 或 body）
 * - 单章级：`/chapters/<cid>/...`（chapter_id 走 URL path）
 */
import { api } from './request'

/**
 * 章节接口 URL 构建器（配合 @/api/sse 的 streamRequestRaw / createSseController 使用）
 */
export const chapterUrls = {
  // ===== 集合级（多章 / 卷级批量） =====
  list: (pid) => `/api/projects/${pid}/chapters/`,
  create: (pid) => `/api/projects/${pid}/chapters/`,
  // 概述生成 / 多章正文生成：均返回 {task_id}，进度由 generationTaskUrls 轮询
  summaryGenerate: (pid) => `/api/projects/${pid}/chapters/summary/generate/`,
  contentGenerateMulti: (pid) => `/api/projects/${pid}/chapters/content/generate/`,
  batchVerify: (pid) => `/api/projects/${pid}/chapters/batch-verify/`,
  batchFix: (pid) => `/api/projects/${pid}/chapters/batch-fix/`,
  readerReview: (pid) => `/api/projects/${pid}/chapters/reader-review/`,
  reorder: (pid) => `/api/projects/${pid}/chapters/reorder/`,

  // ===== 单章级（chapter_id 走 URL path） =====
  detail: (pid, cid) => `/api/projects/${pid}/chapters/${cid}/`,
  contentGenerate: (pid, cid) => `/api/projects/${pid}/chapters/${cid}/content/generate/`,
  verify: (pid, cid) => `/api/projects/${pid}/chapters/${cid}/verify/`,
  verifyFix: (pid, cid) => `/api/projects/${pid}/chapters/${cid}/verify-fix/`,
  split: (pid, cid) => `/api/projects/${pid}/chapters/${cid}/split/`,
  chat: (pid, cid) => `/api/projects/${pid}/chapters/${cid}/chat/`,
  status: (pid, cid) => `/api/projects/${pid}/chapters/${cid}/status/`,
}

export const chapterApi = {
  // 按卷加载章节列表（volume_id 走 query string）
  list: (projectId, volumeId) => api.get(chapterUrls.list(projectId), { params: { volume_id: volumeId } }),

  // 新建章节
  create: (projectId, data) => api.post(chapterUrls.create(projectId), data),

  // 章节详情（含正文）
  getDetail: (projectId, chapterId) => api.get(chapterUrls.detail(projectId, chapterId)),

  // 更新章节（标题 / 概述 / 正文）
  updateDetail: (projectId, chapterId, data) => api.patch(chapterUrls.detail(projectId, chapterId), data),

  // 永久删除章节（confirm_title 走 query string）
  deleteChapter: (projectId, chapterId, confirmTitle) => api.del(`${chapterUrls.detail(projectId, chapterId)}?confirm_title=${encodeURIComponent(confirmTitle)}`),

  // 章节状态操作（publish / archive / lock / unlock / soft_delete / restore）
  status: (projectId, chapterId, data) => api.post(chapterUrls.status(projectId, chapterId), data),

  // 卷内章节重排
  reorder: (projectId, data) => api.post(chapterUrls.reorder(projectId), data),

  // 整卷章节概述生成（异步任务）：body {volume_id, outline_version_id?} → {task_id}
  summaryGenerate: (projectId, data) => api.post(chapterUrls.summaryGenerate(projectId), data),

  // 多章正文生成（异步任务）：body {volume_id, start_chapter, end_chapter} → {task_id}
  contentGenerateMulti: (projectId, data) => api.post(chapterUrls.contentGenerateMulti(projectId), data),
}

/**
 * 生成任务接口 URL 构建器
 *
 * 章节侧概述 / 多章正文生成统一走「异步任务 + REST 轮询」（见 plan-chapter.md 12.5），
 * 轮询接口不挂 `ai_gen` scope，沿用默认 60/min。
 */
export const generationTaskUrls = {
  list: (pid) => `/api/projects/${pid}/generation-tasks/`,
  status: (pid, tid) => `/api/projects/${pid}/generation-tasks/${tid}/`,
  stop: (pid, tid) => `/api/projects/${pid}/generation-tasks/${tid}/stop/`,
  restart: (pid, tid) => `/api/projects/${pid}/generation-tasks/${tid}/restart/`,
}

export const generationTaskApi = {
  // 任务列表（默认只回 running；供「进入页面检测进行中任务」使用）
  list: (projectId, params, options) => api.get(generationTaskUrls.list(projectId), { params, ...(options || {}) }),

  // 任务状态快照（前端轮询接口）
  getStatus: (projectId, taskId, options) => api.get(generationTaskUrls.status(projectId, taskId), options || {}),

  // 停止运行中的任务（E5：只有显式停止才真中断）
  stop: (projectId, taskId, options) => api.post(generationTaskUrls.stop(projectId, taskId), {}, options || {}),

  // 重新发起（R-b：僵死任务自救；仅清场，新任务由前端按缺口重新提交）
  restart: (projectId, taskId, options) => api.post(generationTaskUrls.restart(projectId, taskId), {}, options || {}),
}
