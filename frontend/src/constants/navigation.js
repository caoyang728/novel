/**
 * 全站导航轨道数据源（AppSideRail 内部自算使用）
 *
 * 三组导航项，统一字段：{ key, label, icon, to, routeName, disabled? }
 * - routeName 用于 activeKey 匹配（主页匹配 Index）
 * - 模块项从 PROJECT_MODULES 派生（不复制文本，避免双真源），to 由 currentProjectId 动态决定
 */
import {
  HomeFilled, DataLine, WarningFilled, Setting, DocumentCopy,
} from '@element-plus/icons-vue'
import { PROJECT_MODULES } from './projectModules'

/** 主页项（IndexView：继续创作 / 新建书籍 / 书籍列表 / 功能导航） */
export const HOME_ITEM = {
  key: 'home',
  label: '主页',
  icon: HomeFilled,
  to: '/',
  routeName: 'Index',
}

/** 全局功能项（与书籍无关，始终可用） */
export const GLOBAL_ITEMS = [
  { key: 'token-usage', label: 'Token 统计', icon: DataLine, to: '/token-usage', routeName: 'TokenUsage' },
  { key: 'failure-analysis', label: '失败分析', icon: WarningFilled, to: '/failure-analysis', routeName: 'FailureAnalysis' },
  { key: 'llm-config', label: 'LLM 配置', icon: Setting, to: '/llm-config', routeName: 'LlmConfig' },
  { key: 'prompts', label: '提示词工作台', icon: DocumentCopy, to: '/prompts', routeName: 'PromptWorkspace' },
]

/** 全屏工作区页面：进入时轨道临时收起（不改持久值） */
export const FULLSCREEN_ROUTE_NAMES = [
  'Outline', 'Volume', 'Chapter', 'Worldview', 'Timeline', 'Note', 'Graph',
]

/**
 * 由书籍模块清单派生轨道项
 * @param {string|number|null} projectId 当前书籍 id，为空时项置灰并指向主页
 */
export function buildModuleItems(projectId) {
  const hasProject = projectId !== null && projectId !== undefined && projectId !== ''
  return PROJECT_MODULES.map((item) => ({
    key: item.key,
    label: item.label,
    icon: item.icon,
    routeName: item.routeName,
    to: hasProject
      ? { name: item.routeName, params: { projectId } }
      : '/',
    disabled: !hasProject,
  }))
}
