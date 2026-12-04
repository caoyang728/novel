import { defineStore } from 'pinia'
import { ref, shallowRef } from 'vue'

/** 主题持久化键（值：'dark' | 'light'） */
const THEME_STORAGE_KEY = 'novel-agent-theme'

export const useUiStore = defineStore('ui', () => {
  // 全局加载状态
  const globalLoading = ref(false)
  const globalLoadingText = ref('')

  // 侧边栏折叠状态
  const sidebarCollapsed = ref(false)

  // 聊天面板折叠状态（项目工作区）
  const chatPanelCollapsed = ref(false)

  // 主题模式：'dark'（默认） | 'light'
  const theme = ref(localStorage.getItem(THEME_STORAGE_KEY) === 'light' ? 'light' : 'dark')

  // 顶栏右侧操作按钮组件（由子页面设置）
  const headerActions = shallowRef(null)

  function showGlobalLoading(text = '加载中...') {
    globalLoading.value = true
    globalLoadingText.value = text
  }

  function hideGlobalLoading() {
    globalLoading.value = false
    globalLoadingText.value = ''
  }

  function toggleSidebar() {
    sidebarCollapsed.value = !sidebarCollapsed.value
  }

  function toggleChatPanel() {
    chatPanelCollapsed.value = !chatPanelCollapsed.value
  }

  /**
   * 应用主题到 <html>：`class="dark"` 是全站主题开关
   * - Element Plus 暗色变量（main.js 引入的 dark/css-vars.css）以 `html.dark` 为作用域
   * - variables.scss（暗色默认）/ theme-light.scss（html:not(.dark) 覆盖）同理
   */
  function applyTheme(mode) {
    document.documentElement.classList.toggle('dark', mode === 'dark')
  }

  function setTheme(mode) {
    theme.value = mode === 'light' ? 'light' : 'dark'
    localStorage.setItem(THEME_STORAGE_KEY, theme.value)
    applyTheme(theme.value)
  }

  function toggleTheme() {
    setTheme(theme.value === 'dark' ? 'light' : 'dark')
  }

  /** 启动时把已保存的主题同步到 <html>（index.html 默认写死 class="dark"） */
  function initTheme() {
    applyTheme(theme.value)
  }

  function setHeaderActions(component) {
    headerActions.value = component
  }

  function clearHeaderActions() {
    headerActions.value = null
  }

  return {
    globalLoading,
    globalLoadingText,
    sidebarCollapsed,
    chatPanelCollapsed,
    theme,
    headerActions,
    showGlobalLoading,
    hideGlobalLoading,
    toggleSidebar,
    toggleChatPanel,
    setTheme,
    toggleTheme,
    initTheme,
    setHeaderActions,
    clearHeaderActions,
  }
})
