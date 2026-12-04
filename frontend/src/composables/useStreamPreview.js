/**
 * 生成中原始流预览 — 状态 + 截尾 + 取最新 N 行
 *
 * 用途：AI 流式生成时，在 loading 遮罩内实时打印 LLM 原始流（最新几行），
 * 让用户感知「正在工作」。配合公共组件 `StreamPreview` 使用。
 *
 * 核心设计：
 *   - `append(text)`：把 SSE `chunk` 事件的内容追加进缓冲，并按 `maxChars` 截尾，
 *     避免上百 KB 的原始流逐块全量重渲染
 *   - `previewTail`：只取最后 `lines` 行**非空**文本（超出部分直接裁掉，不滚动）
 *   - `reset()`：生成开始 / 结束时清空，遮罩收起后预览同步消失
 *
 * 用法：
 *   const { previewTail, append, reset } = useStreamPreview()
 *   // SSE：if (evt.type === 'chunk') append(evt.content)
 *   // 模板：<StreamPreview :text="previewTail" />
 */
import { computed, ref } from 'vue'

export function useStreamPreview({ maxChars = 4000, lines = 3 } = {}) {
  const raw = ref('')

  /** 只保留最新的 `lines` 行非空文本（生成遮罩内的预览内容） */
  const previewTail = computed(() => {
    const list = raw.value.split('\n').filter((line) => line.trim())
    return list.slice(-lines).join('\n')
  })

  /** 追加原始流增量（空入参直接忽略，缓冲只保留尾部 `maxChars` 字符） */
  function append(text) {
    if (!text) return
    raw.value = (raw.value + text).slice(-maxChars)
  }

  /** 清空缓冲（生成开始 / 结束时调用） */
  function reset() {
    raw.value = ''
  }

  return { previewTail, append, reset }
}