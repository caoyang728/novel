<!--
  RoundScoreChart — 优化运行「各轮评分」折线图

  横轴为轮次（R1/R2/...），纵轴为分数（0~10）。综合评分实线 + 面积渐变，
  最高分轮次用「最佳」标记点高亮。

  Props:
    rounds  Array  轮次列表，元素形如
                   { round_number, score_total, variant_strategy }
-->
<template>
  <div
    ref="chartRef"
    class="round-score-chart"
  />
</template>

<script setup>
import { nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useChartTheme } from '@/composables/useChartTheme'

const props = defineProps({
  rounds: { type: Array, default: () => [] },
})

const chartRef = ref(null)
let chart = null
let resizeObserver = null
let echarts = null
let disposed = false

const SCORE_COLOR = '#818cf8'

// 坐标轴 / 分隔线 / 提示框随主题切换（评分色为语义色，两套主题通用）
const { palette } = useChartTheme()

function buildOption() {
  const rounds = props.rounds || []
  if (!rounds.length) return null

  const sorted = [...rounds].sort((a, b) => a.round_number - b.round_number)
  const scoreData = sorted.map((r) =>
    r.score_total == null ? null : Number(Number(r.score_total).toFixed(2))
  )

  const validScores = scoreData.filter((v) => v != null)
  const bestScore = validScores.length ? Math.max(...validScores) : null
  const bestIndex = bestScore == null ? -1 : scoreData.indexOf(bestScore)

  // 纵轴以 2 为步进（0/2/4/6/8/10），最低刻度不强行从 0 起：
  // 取不高于实际最低分的偶数档位，最高保留 2 档余量以免折线贴顶。
  const axisMin = validScores.length
    ? Math.max(0, Math.min(8, Math.floor(Math.min(...validScores) / 2) * 2))
    : 0

  const series = [
    {
      name: '综合评分',
      type: 'line',
      smooth: true,
      data: scoreData,
      symbol: 'circle',
      symbolSize: 7,
      connectNulls: true,
      itemStyle: { color: SCORE_COLOR, borderColor: palette.value.pointBorder, borderWidth: 2 },
      lineStyle: {
        color: SCORE_COLOR,
        width: 2,
        shadowColor: 'rgba(129, 140, 248, 0.5)',
        shadowBlur: 10,
      },
      areaStyle: {
        color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
          { offset: 0, color: 'rgba(129, 140, 248, 0.35)' },
          { offset: 1, color: 'rgba(129, 140, 248, 0)' },
        ]),
      },
      label: {
        show: true,
        position: 'top',
        color: palette.value.axisLabelStrong,
        fontSize: 11,
        formatter: ({ value }) => (value == null ? '' : value),
      },
      markPoint: bestIndex < 0 ? undefined : {
        symbol: 'pin',
        symbolSize: 34,
        itemStyle: { color: 'rgba(99, 102, 241, 0.85)' },
        label: { color: '#f9fafb', fontSize: 10, formatter: '最佳' },
        data: [{ coord: [bestIndex, scoreData[bestIndex]] }],
      },
    },
  ]

  return {
    backgroundColor: 'transparent',
    grid: { left: 4, right: 12, top: 26, bottom: 2, containLabel: true },
    tooltip: {
      trigger: 'axis',
      backgroundColor: palette.value.tooltipBg,
      borderColor: palette.value.tooltipBorder,
      borderWidth: 1,
      textStyle: { color: palette.value.tooltipText, fontSize: 12 },
      formatter: (params) => {
        const round = sorted[params[0]?.dataIndex ?? 0]
        if (!round) return ''
        const lines = [`第 ${round.round_number} 轮`]
        if (round.variant_strategy) lines.push(`策略：${round.variant_strategy}`)
        params.forEach((p) => {
          if (p.value == null) return
          lines.push(`${p.seriesName}：${p.value} 分`)
        })
        return lines.join('<br/>')
      },
    },
    legend: undefined,
    xAxis: {
      type: 'category',
      boundaryGap: false,
      data: sorted.map((r) => `R${r.round_number}`),
      axisLine: { lineStyle: { color: palette.value.axis } },
      axisTick: { show: false },
      axisLabel: { color: palette.value.axisLabel, fontSize: 11 },
    },
    yAxis: {
      type: 'value',
      min: axisMin,
      max: 10,
      interval: 2,
      splitLine: { lineStyle: { color: palette.value.splitLine, type: 'dashed' } },
      axisLine: { show: false },
      axisLabel: { color: palette.value.axisLabel, fontSize: 11 },
    },
    series,
  }
}

function initChart() {
  if (!chartRef.value || disposed) return
  // echarts 体积较大（约 1MB），按需加载，避免拖慢提示词工作台首屏
  import('echarts').then((mod) => {
    if (disposed || !chartRef.value) return
    echarts = mod
    chart = echarts.init(chartRef.value)
    updateChart()
    if (window.ResizeObserver) {
      resizeObserver = new ResizeObserver(() => handleResize())
      resizeObserver.observe(chartRef.value)
    }
  })
}

function updateChart() {
  if (!chart) return
  const option = buildOption()
  if (!option) {
    chart.clear()
    return
  }
  chart.setOption(option, true)
  chart.resize()
}

function handleResize() {
  chart?.resize()
}

onMounted(() => {
  nextTick(() => initChart())
  window.addEventListener('resize', handleResize)
})

onUnmounted(() => {
  disposed = true
  window.removeEventListener('resize', handleResize)
  resizeObserver?.disconnect()
  resizeObserver = null
  chart?.dispose()
  chart = null
  echarts = null
})

watch(() => props.rounds, () => nextTick(() => updateChart()), { deep: true })

// 主题切换：重建 option（canvas 内联色不随 CSS 变量变化）
watch(palette, () => nextTick(() => updateChart()))
</script>

<style lang="scss" scoped>
.round-score-chart {
  width: 100%;
  height: 180px;
}
</style>
