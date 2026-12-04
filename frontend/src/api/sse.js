/**
 * SSE 流式请求封装
 *
 * 后端所有流式端点均为统一后的 SSE 帧格式（data: {json}）：
 *   data: {"type": "task_id", "data": {...}}\n\n
 *   data: {"type": "chunk", "content": "文本"}\n\n
 *   data: {"type": "status", "message": "..."}\n\n
 *   data: {"type": "complete", ...业务字段（扁平）}\n\n
 *   data: {"type": "error", "message": "..."}\n\n
 *
 * - streamRequest: 聚合返回完整文本
 * - streamRequestRaw: 实时回调，onChunk 收到纯文本增量；
 *   options 可传 onEvent(完整事件对象) / onComplete(complete 事件) / onTaskId(taskId)
 * - 支持 AbortController 中断
 * - 401 自动刷新 token 重放（沿用同一 trace_id）
 * - 超时检测与中断（响应头前用 timeout，响应头后改用空闲看门狗 idleTimeout）
 * - 注入 `X-Trace-Id` / `X-Project-Id`：一次流式请求对应一条请求日志
 */
import { newTraceId, traceHeaders } from '@/utils/trace'

// 刷新 token 的共享 Promise
let refreshPromise = null

//: 响应头到达后的默认空闲上限（毫秒）：后端 `llm_sse` 在上游静默时每 15s 推一帧
//: `{"type": "ping"}` 心跳，因此「长时间无任何帧」即代表后端已挂起
const DEFAULT_IDLE_TIMEOUT = 60000

function getToken() {
  return localStorage.getItem('access_token') || ''
}

async function doRefreshToken() {
  const refreshToken = localStorage.getItem('refresh_token')
  if (!refreshToken) throw new Error('No refresh token')

  const res = await fetch('/api/auth/refresh/', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ refresh: refreshToken }),
  })

  if (!res.ok) throw new Error('Refresh failed')

  const data = await res.json()
  localStorage.setItem('access_token', data.access)
  if (data.refresh) localStorage.setItem('refresh_token', data.refresh)
  return data.access
}

/**
 * 创建 SSE 帧解析器
 * @param {object} handlers - { onChunk(text), onEvent(evt), onComplete(evt), onTaskId(id), onError(message) }
 */
function createSseParser(handlers = {}) {
  const { onChunk, onEvent, onComplete, onTaskId, onError } = handlers
  let buffer = ''
  let fullText = ''

  function processFrame(frame) {
    const data = frame.replace(/^data:\s?/, '').trim()
    if (!data || data === '[DONE]') {
      if (data === '[DONE]') onComplete?.({ type: 'done' })
      return
    }
    let parsed
    try {
      parsed = JSON.parse(data)
    } catch {
      // 非 JSON 帧，按纯文本处理
      return
    }

    onEvent?.(parsed)

    switch (parsed.type) {
      case 'chunk': {
        // 统一协议：chunk 载荷固定为 content 字段
        const text = parsed.content ?? ''
        if (text) {
          fullText += text
          onChunk?.(text)
        }
        break
      }
      case 'complete':
        onComplete?.(parsed)
        break
      case 'task_id':
        onTaskId?.(parsed.data)
        break
      case 'error':
        onError?.(parsed.message || '生成失败')
        throw new Error(parsed.message || '生成失败')
      default:
        break
    }
  }

  function feed(text) {
    buffer += text
    const lines = buffer.split('\n')
    buffer = lines.pop() || ''
    for (const line of lines) {
      if (line.trim().startsWith('data:')) processFrame(line)
    }
  }

  function flush() {
    // 处理流结束时残留在 buffer 中的最后一帧
    if (buffer.trim().startsWith('data:')) processFrame(buffer)
    buffer = ''
  }

  return { feed, flush, getFullText: () => fullText }
}

/**
 * 内部：发起流式请求并逐帧读取
 *
 * 超时分两段：
 * - 响应头到达前：`timeout`（默认 600s）兜底「连不上 / 不出头」
 * - 响应头到达后：改用**空闲看门狗** `idleTimeout`（默认 60s），每收到一帧就续期。
 *   后端静默时会推 `ping` 心跳，故「长时间无任何帧」即代表后端已挂起（例如上游
 *   LLM 卡住不返回），此时主动中断并给出明确提示，避免界面永久卡住
 */
async function doStream(url, options = {}, parser) {
  const {
    method = 'POST', body, headers: customHeaders = {}, signal,
    timeout = 600000, idleTimeout = DEFAULT_IDLE_TIMEOUT, _isRetry = false, _traceId = '',
  } = options

  // 一次流式请求一个 trace_id：401 重放时由上方 `_traceId` 透传回来
  const traceId = _traceId || newTraceId()

  const headers = {
    'Content-Type': 'application/json',
    ...traceHeaders(traceId),
    ...customHeaders,
  }

  const token = getToken()
  if (token) {
    headers['Authorization'] = `Bearer ${token}`
  }

  // 超时控制：响应头前用总超时，响应头后换成空闲看门狗
  const controller = new AbortController()
  let idleTimedOut = false
  let externalAborted = false
  let timeoutId = null
  let idleId = null

  const clearTimers = () => {
    clearTimeout(timeoutId)
    clearTimeout(idleId)
  }
  const armIdleWatchdog = () => {
    clearTimeout(idleId)
    idleId = setTimeout(() => {
      idleTimedOut = true
      controller.abort()
    }, idleTimeout)
  }

  timeoutId = setTimeout(() => controller.abort(), timeout)

  // 合并外部 signal
  if (signal) {
    signal.addEventListener('abort', () => {
      externalAborted = true
      controller.abort()
    })
  }

  try {
    const res = await fetch(url, {
      method,
      headers,
      body: body ? (typeof body === 'string' ? body : JSON.stringify(body)) : undefined,
      signal: controller.signal,
    })

    clearTimeout(timeoutId)

    // 401 处理（仅重试一次）
    if (res.status === 401 && !_isRetry) {
      clearTimers()
      try {
        if (!refreshPromise) {
          refreshPromise = doRefreshToken()
        }
        const newToken = await refreshPromise
        refreshPromise = null
        return doStream(
          url,
          {
            ...options,
            headers: { ...customHeaders, Authorization: `Bearer ${newToken}` },
            _isRetry: true,
            _traceId: traceId,
          },
          parser,
        )
      } catch (err) {
        refreshPromise = null
        localStorage.removeItem('access_token')
        localStorage.removeItem('refresh_token')
        localStorage.removeItem('user')
        window.location.href = '/login'
        throw new Error('认证已过期，请重新登录')
      }
    }

    if (!res.ok) {
      const text = await res.text()
      let msg = text
      try {
        const j = JSON.parse(text)
        msg = j.message || j.error || msg
      } catch {
        // 非 JSON 错误体
      }
      throw new Error(msg || `请求失败 (${res.status})`)
    }

    // 读取 SSE 流
    const reader = res.body.getReader()
    const decoder = new TextDecoder()

    armIdleWatchdog()
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      // 收到任何一帧（含心跳）都续期空闲看门狗
      armIdleWatchdog()
      parser.feed(decoder.decode(value, { stream: true }))
    }
    parser.flush()
    clearTimers()

    return parser.getFullText()
  } catch (err) {
    clearTimers()
    if (err.name === 'AbortError') {
      if (idleTimedOut && !externalAborted) {
        // 空闲看门狗：后端长时间一帧都不推（连心跳都没有），判定为已挂起
        throw new Error('模型长时间无响应，已中断，请重试')
      }
      throw new Error('请求已取消或超时')
    }
    throw err
  }
}

/**
 * 流式请求 — 聚合返回完整文本
 * @param {string} url
 * @param {object} options - { method, body, headers, signal, timeout, onEvent, onComplete, onTaskId }
 * @returns {Promise<string>} 完整的 chunk 文本
 */
export function streamRequest(url, options = {}) {
  const { onChunk, onEvent, onComplete, onTaskId } = options
  const parser = createSseParser({ onChunk, onEvent, onComplete, onTaskId })
  return doStream(url, options, parser)
}

/**
 * 流式请求 — 实时逐块回调
 * @param {string} url
 * @param {object} options - { method, body, headers, signal, timeout, onEvent, onComplete, onTaskId }
 * @param {function} [onChunk] - 每收到 chunk 文本时回调 (text: string) => void
 * @returns {Promise<string>} 完整的 chunk 文本
 */
export function streamRequestRaw(url, options = {}, onChunk) {
  const { onEvent, onComplete, onTaskId } = options
  const parser = createSseParser({ onChunk, onEvent, onComplete, onTaskId })
  return doStream(url, options, parser)
}

/**
 * 创建可复用的 SSE 请求控制器
 * @returns {{ stream: Function, abort: Function }}
 */
export function createSseController() {
  let abortController = null

  function stream(url, options = {}, onChunk) {
    abort()
    abortController = new AbortController()
    return streamRequestRaw(url, { ...options, signal: abortController.signal }, onChunk)
  }

  function abort() {
    if (abortController) {
      abortController.abort()
      abortController = null
    }
  }

  return { stream, abort }
}
