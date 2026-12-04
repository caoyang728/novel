/**
 * 项目模块清单（导航轨道浮层 / 项目概览共用）
 *
 * 说明：模块定义原先硬编码在 ProjectHomeView.vue 的 modules 数组中，
 * 本文件抽出共享常量供新布局（导航轨道）使用，避免双真源。
 *
 * routeName 对应 router 中项目内路由组的 name（阶段三后已去 Rail 前缀，复用正式路由）。
 */
import {
  ChatLineRound, Document, User, Calendar,
  Notebook, Reading, Share, EditPen,
} from '@element-plus/icons-vue'

export const PROJECT_MODULES = [
  { key: 'worldview', routeName: 'Worldview', label: '世界观构建', icon: ChatLineRound },
  { key: 'outline', routeName: 'Outline', label: '大纲', icon: Document },
  { key: 'character', routeName: 'Character', label: '人物清单', icon: User },
  { key: 'timeline', routeName: 'Timeline', label: '故事时间线', icon: Calendar },
  { key: 'volume', routeName: 'Volume', label: '卷管理', icon: Notebook },
  { key: 'chapter', routeName: 'Chapter', label: '章节管理', icon: Reading },
  { key: 'graph', routeName: 'Graph', label: '关系图谱', icon: Share },
  { key: 'note', routeName: 'Note', label: '随手记', icon: EditPen },
]