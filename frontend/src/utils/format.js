/**
 * 格式化工具函数
 */

/**
 * 格式化日期
 * @param {string|Date} date
 * @param {string} format - 'datetime' | 'date' | 'time'
 * @returns {string}
 */
export function formatDate(date, format = 'datetime') {
  if (!date) return ''
  const d = new Date(date)
  if (isNaN(d.getTime())) return ''

  const year = d.getFullYear()
  const month = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  const hours = String(d.getHours()).padStart(2, '0')
  const minutes = String(d.getMinutes()).padStart(2, '0')
  const seconds = String(d.getSeconds()).padStart(2, '0')

  switch (format) {
    case 'date':
      return `${year}-${month}-${day}`
    case 'time':
      return `${hours}:${minutes}:${seconds}`
    case 'datetime':
    default:
      return `${year}-${month}-${day} ${hours}:${minutes}:${seconds}`
  }
}

/**
 * 格式化 Token 数量
 * @param {number} count
 * @returns {string}
 */
export function formatTokenCount(count) {
  if (count == null) return '0'
  if (count >= 1000000) return `${(count / 1000000).toFixed(1)}M`
  if (count >= 1000) return `${(count / 1000).toFixed(1)}K`
  return String(count)
}

/**
 * 格式化耗时（秒）
 * @param {number} seconds
 * @returns {string} 如 45秒 / 3分20秒 / 1小时5分
 */
export function formatDuration(seconds) {
  if (seconds == null) return '-'
  const total = Math.max(0, Math.floor(Number(seconds) || 0))
  if (total < 60) return `${total}秒`
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const secs = total % 60
  if (hours > 0) return `${hours}小时${minutes}分`
  return `${minutes}分${secs}秒`
}

/**
 * 格式化预估费用（元）
 * @param {number} cost
 * @returns {string} 如 ¥1.2345 / ¥0
 */
export function formatCost(cost) {
  if (cost == null) return '-'
  const value = Number(cost) || 0
  if (value === 0) return '¥0'
  if (value < 0.0001) return '<¥0.0001'
  return `¥${value.toFixed(4)}`
}

/**
 * HTML 转义
 * @param {string} str
 * @returns {string}
 */
export function escapeHtml(str) {
  if (!str) return ''
  const map = {
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#039;',
  }
  return str.replace(/[&<>"']/g, (c) => map[c])
}

/**
 * 截断文本
 * @param {string} text
 * @param {number} maxLen
 * @returns {string}
 */
export function truncate(text, maxLen = 100) {
  if (!text || text.length <= maxLen) return text || ''
  return text.slice(0, maxLen) + '...'
}
