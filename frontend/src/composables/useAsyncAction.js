import { ref } from 'vue'
import { showError, showSuccess } from '@/utils/notify'

/**
 * 异步操作样板：统一管理 loading、成功/失败提示
 *
 * 用法：
 *   const { loading, run } = useAsyncAction({ errorMsg: '加载失败', successMsg: '保存成功' })
 *   await run(fn, { successMsg: '自定义成功提示', errorMsg: (err) => `自定义错误：${err.message}` })
 *
 * - loading 防重入：正在执行时再次 run 直接返回 undefined
 * - catch 不重新抛出，返回 undefined；业务方按需判断结果
 */
export function useAsyncAction(defaults = {}) {
  const loading = ref(false)
  const baseError = defaults.errorMsg ?? '操作失败'
  const baseSuccess = defaults.successMsg ?? ''

  async function run(fn, opts = {}) {
    if (loading.value) return undefined
    loading.value = true
    try {
      const result = await fn()
      const successMsg = opts.successMsg ?? baseSuccess
      if (successMsg) showSuccess(successMsg)
      return result
    } catch (err) {
      const errorMsg = opts.errorMsg ?? baseError
      const msg = typeof errorMsg === 'function' ? errorMsg(err) : errorMsg
      showError(msg || err.message || '操作失败')
      return undefined
    } finally {
      loading.value = false
    }
  }

  return { loading, run }
}
