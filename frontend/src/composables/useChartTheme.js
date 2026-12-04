import { computed } from 'vue'
import { useUiStore } from '@/stores/ui'

/**
 * 图表主题调色板（echarts / cytoscape 等 canvas 内联色）
 *
 * CSS 变量进不了 canvas 与图表配置，故这里用 JS 提供随主题切换的调色板：
 * 组件在 `watch(palette, ...)` 中重新 `setOption` / `cy.style()` 即可。
 *
 * 只收敛「图表骨架色」——坐标轴、分隔线、提示框、缩放条、画布底色与文字；
 * 数据本身的语义色（节点类型、边类型、事件类型、系列配色）两套主题通用，不在此列。
 *
 * 暗色为基线（与改造前完全一致），亮色为覆盖层，与 `theme-light.scss` 同一套取值口径。
 */

const DARK = {
  // 坐标轴
  axis: 'rgba(255, 255, 255, 0.12)',
  axisStrong: '#4b5563',
  axisLabel: '#9ca3af',
  axisLabelStrong: '#d1d5db',
  splitLine: 'rgba(255, 255, 255, 0.06)',
  splitLineSoft: 'rgba(75, 85, 99, 0.3)',
  // 提示框
  tooltipBg: 'rgba(15, 23, 42, 0.95)',
  tooltipBorder: '#4b5563',
  tooltipText: '#f9fafb',
  tooltipMuted: '#9ca3af',
  tooltipBody: '#d1d5db',
  // 数据点描边（与画布底色同色，形成「挖空」观感）
  pointBorder: '#0f172a',
  // 缩放条
  zoomBg: 'rgba(30, 41, 59, 0.5)',
  zoomBorder: '#4b5563',
  zoomFiller: 'rgba(99, 102, 241, 0.2)',
  zoomArea: 'rgba(99, 102, 241, 0.1)',
  // 关系图谱画布
  graphBg: 'rgba(0, 0, 0, 0.25)',
  graphEdge: '#475569',
  graphEdgeLabel: '#94a3b8',
  graphLabelOutline: '#0f172a',
  graphNodeLabels: {
    character: '#e0e7ff',
    faction: '#fecaca',
    location: '#bbf7d0',
    event: '#fef3c7',
  },
}

const LIGHT = {
  axis: 'rgba(15, 23, 42, 0.14)',
  axisStrong: 'rgba(15, 23, 42, 0.20)',
  axisLabel: '#64748b',
  axisLabelStrong: '#475569',
  splitLine: 'rgba(15, 23, 42, 0.08)',
  splitLineSoft: 'rgba(15, 23, 42, 0.08)',
  tooltipBg: 'rgba(255, 255, 255, 0.98)',
  tooltipBorder: 'rgba(15, 23, 42, 0.12)',
  tooltipText: '#0f172a',
  tooltipMuted: '#64748b',
  tooltipBody: '#334155',
  pointBorder: '#ffffff',
  zoomBg: 'rgba(15, 23, 42, 0.04)',
  zoomBorder: 'rgba(15, 23, 42, 0.12)',
  zoomFiller: 'rgba(99, 102, 241, 0.18)',
  zoomArea: 'rgba(99, 102, 241, 0.12)',
  graphBg: 'rgba(15, 23, 42, 0.03)',
  graphEdge: '#94a3b8',
  graphEdgeLabel: '#64748b',
  graphLabelOutline: '#ffffff',
  graphNodeLabels: {
    character: '#4338ca',
    faction: '#b91c1c',
    location: '#166534',
    event: '#92400e',
  },
}

export function useChartTheme() {
  const uiStore = useUiStore()
  const palette = computed(() => (uiStore.theme === 'light' ? LIGHT : DARK))
  return { palette }
}
