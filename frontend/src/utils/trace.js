/**
 * trace_id 工具
 *
 * 一次前端请求生成一个 trace_id，随 `X-Trace-Id` 请求头回传：
 * - 后端把它固化到该请求内所有 LLM 调用（含 repair / regen / 重试）的
 *   `TokenUsageLog.trace_id`，并在响应头回传同值，便于在 Network 面板对照
 * - 「Token 统计」页的「按任务」tab 按它聚合，避免一个前端请求裂成几十行
 *
 * 401 重放时必须**沿用同一个 trace_id**（见 `api/request.js` / `api/sse.js`），
 * 否则一次用户操作会被拆成两条请求日志。
 */

/** 当前书籍 id 的本地存储键（与 `stores/project.js` 保持一致；此处直读避免循环依赖） */
const CURRENT_PROJECT_STORAGE_KEY = 'novel-agent-current-project'

/**
 * 生成一个新的 trace_id（32 位十六进制，与后端 `uuid.uuid4().hex` 同形）
 * @returns {string}
 */
export function newTraceId() {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID().replace(/-/g, '')
  }
  // 非安全上下文（如局域网 http 访问）下无 randomUUID，退化为随机串
  let out = ''
  while (out.length < 32) {
    out += Math.floor(Math.random() * 16).toString(16)
  }
  return out
}

/**
 * 读取当前书籍 id（用于 `X-Project-Id` 请求头，供后端给请求日志归属项目）
 * @returns {string} 无当前书籍时返回空串
 */
export function currentProjectId() {
  try {
    return localStorage.getItem(CURRENT_PROJECT_STORAGE_KEY) || ''
  } catch {
    return ''
  }
}

/**
 * 构造 trace 相关请求头
 * @param {string} [traceId] 已生成的 trace_id（401 重放时沿用）
 * @returns {object}
 */
export function traceHeaders(traceId) {
  const headers = { 'X-Trace-Id': traceId || newTraceId() }
  const pid = currentProjectId()
  if (pid) headers['X-Project-Id'] = pid
  return headers
}

/**
 * 从响应头读回后端实际使用的 trace_id（后端兜底生成时与前端生成的不同）
 * @param {Response} res
 * @returns {string}
 */
export function readTraceId(res) {
  try {
    return res?.headers?.get('X-Trace-Id') || ''
  } catch {
    return ''
  }
}
