<template>
  <div class="failure-analysis-view">
    <div class="usage-content">
      <!-- 时间范围筛选 -->
      <div class="range-filter">
        <AppButton
          v-for="r in ranges"
          :key="r.value"
          :variant="activeRange === r.value ? 'accent' : 'default'"
          size="small"
          @click="switchRange(r.value)"
        >
          {{ r.label }}
        </AppButton>
      </div>

      <!-- 指标卡：浪费消耗放首位（最直观、最不需解释） -->
      <div class="metric-cards">
        <div class="metric-card glass-panel-hover metric-card--waste">
          <div class="metric-value">
            {{ formatTokenCount(failSummary.wasted_tokens) }}
          </div>
          <div class="metric-label">
            浪费 Token
          </div>
        </div>
        <div class="metric-card glass-panel-hover metric-card--waste">
          <div class="metric-value">
            {{ formatCost(failSummary.wasted_cost) }}
          </div>
          <div class="metric-label">
            浪费费用（下界）
          </div>
        </div>
        <div class="metric-card glass-panel-hover metric-card--danger">
          <div class="metric-value">
            {{ failSummary.failed_requests || 0 }}
          </div>
          <div class="metric-label">
            失败请求 · {{ formatPercent(failSummary.request_failure_rate) }}
          </div>
        </div>
        <div class="metric-card glass-panel-hover">
          <div class="metric-value">
            {{ failSummary.failed_attempts || 0 }}
          </div>
          <div class="metric-label">
            失败尝试
          </div>
        </div>
        <div class="metric-card glass-panel-hover">
          <div class="metric-value">
            {{ formatDecimal(failSummary.avg_attempts_per_failed_request) }}
          </div>
          <div class="metric-label">
            重试深度
          </div>
        </div>
        <div class="metric-card glass-panel-hover metric-card--ok">
          <div class="metric-value">
            {{ formatPercent(failSummary.retry_rescued_rate) }}
          </div>
          <div class="metric-label">
            重试挽回率
          </div>
        </div>
        <div class="metric-card glass-panel-hover">
          <div class="metric-value">
            {{ failSummary.interrupted_requests || 0 }}
          </div>
          <div class="metric-label">
            中断（不计失败率）
          </div>
        </div>
      </div>

      <!-- Tab 面板 -->
      <el-tabs
        v-model="activeTab"
        class="failure-tabs"
      >
        <!-- ==================== Tab 1: 明细 ==================== -->
        <el-tab-pane
          label="明细"
          name="details"
        >
          <div class="tab-details">
            <!-- 筛选栏 + 三元组明细表 -->
            <div class="table-panel glass-panel">
              <div class="filter-bar">
                <el-select
                  v-model="failModule"
                  placeholder="全部模块"
                  clearable
                  size="small"
                  style="width: 170px"
                >
                  <el-option
                    v-for="m in moduleOptions"
                    :key="m.value"
                    :label="optionLabel(m)"
                    :value="m.value"
                  />
                </el-select>
                <el-select
                  v-model="failScene"
                  placeholder="全部提示词"
                  clearable
                  filterable
                  size="small"
                  style="width: 230px"
                >
                  <el-option
                    v-for="s in sceneOptions"
                    :key="s.value"
                    :label="optionLabel(s)"
                    :value="s.value"
                  />
                </el-select>
                <el-select
                  v-model="failErrorType"
                  placeholder="全部失败原因"
                  clearable
                  size="small"
                  style="width: 180px"
                >
                  <el-option
                    v-for="t in errorTypeOptions"
                    :key="t.value"
                    :label="optionLabel(t)"
                    :value="t.value"
                  />
                </el-select>
                <el-select
                  v-model="failProjectId"
                  placeholder="全部项目"
                  clearable
                  filterable
                  size="small"
                  style="width: 160px"
                >
                  <el-option
                    v-for="p in projectOptions"
                    :key="p.id"
                    :label="p.title"
                    :value="p.id"
                  />
                </el-select>
                <el-select
                  v-model="failOrderBy"
                  size="small"
                  style="width: 140px"
                >
                  <el-option
                    v-for="o in orderOptions"
                    :key="o.value"
                    :label="o.label"
                    :value="o.value"
                  />
                </el-select>
                <span class="filter-count">共 {{ pagination.total || 0 }} 条组合</span>
              </div>

              <div class="table-wrapper">
                <el-table
                  v-loading="failLoading"
                  :data="failData.rows"
                  :row-key="rowKey"
                  :max-height="tableMaxHeight"
                  stripe
                  style="width: 100%"
                  :header-cell-style="{ background: 'transparent', color: 'var(--text-secondary)', fontWeight: 600, borderBottom: '2px solid var(--glass-border)' }"
                >
                  <el-table-column type="expand">
                    <template #default="{ row }">
                      <div class="type-detail">
                        <div class="type-cause">
                          归因：{{ row.cause }}
                        </div>
                        <div
                          v-if="row.action"
                          class="type-action"
                        >
                          建议：{{ row.action }}
                        </div>
                        <div
                          v-if="row.error_type === 'truncated'"
                          class="type-meta"
                        >
                          生效 max_tokens：{{ row.max_tokens_in_effect || '未知' }} ·
                          模型上限：{{ row.model_cap || '未知' }} ·
                          未截断成功样本 p95：{{ row.p95_success_output_tokens || '-' }} ·
                          建议 max_tokens：{{ row.suggested_max_tokens || '暂不给出' }}
                        </div>
                        <div
                          v-else
                          class="type-meta"
                        >
                          模型：{{ row.model_name || '未知' }} ·
                          最近失败：{{ formatDate(row.last_failed_at) || '-' }}
                        </div>
                        <div class="type-tools">
                          <AppButton
                            v-if="isPromptType(row.error_type)"
                            variant="ai"
                            size="small"
                            @click="goPromptWorkspace"
                          >
                            到提示词工作台
                          </AppButton>
                        </div>
                        <pre
                          v-if="row.error_message"
                          class="type-message"
                        >{{ row.error_message }}</pre>
                      </div>
                    </template>
                  </el-table-column>
                  <el-table-column
                    label="模块"
                    width="110"
                  >
                    <template #default="{ row }">
                      <span class="module-badge">{{ row.module_name }}</span>
                    </template>
                  </el-table-column>
                  <el-table-column
                    label="提示词"
                    min-width="210"
                  >
                    <template #default="{ row }">
                      <div class="scene-name">
                        {{ row.scene_name }}
                      </div>
                      <div class="scene-key">
                        {{ row.scene }}
                      </div>
                    </template>
                  </el-table-column>
                  <el-table-column
                    label="失败原因"
                    width="160"
                  >
                    <template #default="{ row }">
                      <span
                        class="type-badge"
                        :class="errorTypeClass(row.error_type)"
                      >
                        {{ row.error_type_name }}
                      </span>
                      <div class="scene-key">
                        {{ row.error_type }}
                      </div>
                    </template>
                  </el-table-column>
                  <el-table-column
                    label="失败请求"
                    width="90"
                    align="right"
                  >
                    <template #default="{ row }">
                      {{ row.failed_requests }}
                    </template>
                  </el-table-column>
                  <el-table-column
                    label="失败尝试"
                    width="90"
                    align="right"
                  >
                    <template #default="{ row }">
                      <span :class="{ 'cell-warn': row.failed_attempts > 1 }">{{ row.failed_attempts }}</span>
                    </template>
                  </el-table-column>
                  <el-table-column
                    label="占比"
                    width="80"
                    align="right"
                  >
                    <template #default="{ row }">
                      {{ formatPercent(row.share) }}
                    </template>
                  </el-table-column>
                  <el-table-column
                    label="浪费 Token"
                    width="110"
                    align="right"
                  >
                    <template #default="{ row }">
                      {{ formatTokenCount(row.wasted_tokens) }}
                    </template>
                  </el-table-column>
                  <el-table-column
                    label="浪费费用"
                    width="105"
                    align="right"
                  >
                    <template #default="{ row }">
                      {{ formatCost(row.wasted_cost) }}
                    </template>
                  </el-table-column>
                  <el-table-column
                    label="生效 max_tokens"
                    width="125"
                    align="right"
                  >
                    <template #default="{ row }">
                      {{ row.error_type === 'truncated' ? (row.max_tokens_in_effect || '未知') : '-' }}
                    </template>
                  </el-table-column>
                  <el-table-column
                    label="最近失败"
                    width="160"
                  >
                    <template #default="{ row }">
                      {{ formatDate(row.last_failed_at) || '-' }}
                    </template>
                  </el-table-column>
                  <template #empty>
                    <span>{{ hasFilter ? '暂无匹配的失败组合' : '当前时间范围内暂无失败数据' }}</span>
                  </template>
                </el-table>
              </div>

              <div class="table-footer">
                <div class="failure-notes">
                  <p v-if="failData.notes.wasted">
                    · {{ failData.notes.wasted }}
                  </p>
                  <p v-if="failData.notes.request_failure_rate">
                    · {{ failData.notes.request_failure_rate }}
                  </p>
                </div>

                <div class="pager">
                  <el-pagination
                    v-model:current-page="page"
                    v-model:page-size="pageSize"
                    :page-sizes="pageSizes"
                    :total="pagination.total || 0"
                    layout="total, sizes, prev, pager, next"
                    size="small"
                    background
                  />
                </div>
              </div>
            </div>
          </div>
        </el-tab-pane>

        <!-- ==================== Tab 2: 趋势 ==================== -->
        <el-tab-pane
          label="趋势"
          name="trends"
        >
          <div
            v-loading="trendsLoading"
            class="tab-trends"
          >
            <div class="chart-section glass-panel">
              <div class="trend-toolbar">
                <el-select
                  v-model="trendDimension"
                  size="small"
                  style="width: 160px"
                >
                  <el-option
                    v-for="o in trendDimOptions"
                    :key="o.value"
                    :label="o.label"
                    :value="o.value"
                  />
                </el-select>
              </div>
              <div
                ref="overallChartRef"
                class="chart-container"
              />
              <div
                v-if="!trendsLoading && !hasCurrentDimData"
                class="chart-empty"
              >
                暂无数据
              </div>
            </div>
          </div>
        </el-tab-pane>

        <!-- ==================== Tab 3: 排行 ==================== -->
        <el-tab-pane
          label="排行"
          name="ranking"
        >
          <div
            v-loading="trendsLoading"
            class="tab-ranking"
          >
            <div class="ranking-grid">
              <div
                v-for="dim in rankingConfigs"
                :key="dim.key"
                class="chart-section glass-panel"
              >
                <div class="chart-title">
                  {{ dim.label }}
                </div>
                <div
                  :ref="(el) => setRankChartRef(dim.key, el)"
                  class="chart-container"
                />
                <div
                  v-if="!trendsLoading && !hasRankData(dim.key)"
                  class="chart-empty"
                >
                  暂无数据
                </div>
              </div>
            </div>
          </div>
        </el-tab-pane>
      </el-tabs>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, watch, onMounted, onBeforeUnmount, nextTick } from 'vue'
import { useRouter } from 'vue-router'
import { llmApi } from '@/api/llm'
import { useProjectStore } from '@/stores/project'
import { formatTokenCount, formatDate } from '@/utils/format'
import { useChartTheme } from '@/composables/useChartTheme'
import { useAsyncAction } from '@/composables/useAsyncAction'
import AppButton from '@/components/common/AppButton.vue'

// ==================== 常量 ====================

const ranges = [
  { value: 'today', label: '今日' },
  { value: 'week', label: '本周' },
  { value: 'month', label: '本月' },
  { value: 'all', label: '全部' },
]

const orderOptions = [
  { value: 'wasted_cost', label: '按浪费费用' },
  { value: 'failed_attempts', label: '按失败尝试数' },
  { value: 'failed_requests', label: '按失败请求数' },
]

const pageSizes = [20, 50, 100]

const EMPTY_FILTERS = { modules: [], scenes: [], error_types: [] }

const PALETTE = ['#818cf8', '#f87171', '#34d399', '#fbbf24', '#60a5fa', '#a78bfa', '#f472b6', '#818cf8']

// 坐标轴 / 分隔线 / 提示框随主题切换（系列配色 PALETTE 为语义色，两套主题通用）
const { palette } = useChartTheme()

const rankingConfigs = [
  { key: 'module', label: '按模块' },
  { key: 'scene', label: '按提示词' },
  { key: 'project', label: '按项目' },
]

// ==================== 路由 & Store ====================

const router = useRouter()
const projectStore = useProjectStore()

// ==================== 状态 ====================

const activeRange = ref('week')
const activeTab = ref('details')

// 明细相关
const { loading: failLoading, run: runFailures } = useAsyncAction({
  errorMsg: (err) => err.message || '加载失败分析数据失败',
})
const failSummary = ref({})
const failModule = ref('')
const failScene = ref('')
const failErrorType = ref('')
const failProjectId = ref('')
const failOrderBy = ref('wasted_cost')
const page = ref(1)
const pageSize = ref(20)
const tableMaxHeight = ref(400)
const failData = ref({ rows: [], filters: { ...EMPTY_FILTERS }, pagination: {}, notes: {} })

// 趋势相关
const { loading: trendsLoading, run: runTrends } = useAsyncAction({
  errorMsg: (err) => err.message || '加载趋势数据失败',
})
const trendsData = ref(null)
const trendDimension = ref('overall')

// ECharts 实例管理
const overallChartRef = ref(null)
let overallChart = null
let overallResizeObserver = null

let echarts = null
let disposed = false

// ==================== 计算属性 ====================

const projectOptions = computed(() => projectStore.projects)
const moduleOptions = computed(() => failData.value.filters.modules || [])
const sceneOptions = computed(() => failData.value.filters.scenes || [])
const errorTypeOptions = computed(() => failData.value.filters.error_types || [])
const pagination = computed(() => failData.value.pagination || {})

const hasFilter = computed(() => Boolean(
  failModule.value || failScene.value || failErrorType.value || failProjectId.value
))

const hasCurrentDimData = computed(() => {
  // 失败率为 0 的日期不画点，因此「全 0」等同于无数据
  const hasPositive = (daily) => (daily || []).some(d => Number(d.failure_rate) > 0)
  const key = trendDimension.value
  if (key === 'overall') {
    return hasPositive(trendsData.value?.daily)
  }
  const items = trendsData.value?.by_dimension?.[key]
  return items && items.length > 0 && items.some(d => hasPositive(d.daily))
})

const trendDimOptions = computed(() => {
  const options = [{ value: 'overall', label: '整体趋势' }]
  const dimLabels = { module: '按模块', scene: '按提示词', error_type: '按失败原因', project: '按项目' }
  for (const [key, label] of Object.entries(dimLabels)) {
    const items = trendsData.value?.by_dimension?.[key]
    if (items && items.length > 0 && items.some(d => d.daily && d.daily.length > 0)) {
      options.push({ value: key, label })
    }
  }
  return options
})

// ==================== 工具函数 ====================

function rangeToStart(range) {
  const pad = (n) => String(n).padStart(2, '0')
  const fmt = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
  const now = new Date()
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate())
  if (range === 'today') return fmt(today)
  if (range === 'week') {
    const d = new Date(today)
    d.setDate(d.getDate() - 7)
    return fmt(d)
  }
  if (range === 'month') return fmt(new Date(now.getFullYear(), now.getMonth(), 1))
  return ''
}

function optionLabel(option) {
  return `${option.label} (${option.count})`
}

function rowKey(row) {
  return `${row.module}|${row.scene}|${row.error_type}`
}

function formatCost(value) {
  const num = Number(value || 0)
  return num > 0 ? '¥' + num.toFixed(4) : '-'
}

function formatPercent(value) {
  const num = Number(value || 0)
  if (!num) return '0%'
  return (num * 100).toFixed(1) + '%'
}

function formatDecimal(value) {
  const num = Number(value || 0)
  return num > 0 ? num.toFixed(2) : '-'
}

function errorTypeClass(errorType) {
  if (errorType === 'truncated') return 'type-badge--warn'
  if (errorType === 'interrupted' || errorType === 'unknown') return 'type-badge--muted'
  return 'type-badge--danger'
}

function isPromptType(errorType) {
  return errorType === 'json_parse' || errorType === 'validate_failed'
}

function goPromptWorkspace() {
  router.push({ name: 'PromptWorkspace' })
}

function updateTableMaxHeight() {
  const panel = document.querySelector('.table-panel')
  if (!panel) return
  const rect = panel.getBoundingClientRect()
  const height = rect.height - 36 - 36 - 40 - 50 - 8
  tableMaxHeight.value = Math.max(height, 200)
}

function hasRankData(key) {
  const items = trendsData.value?.top?.[key]
  return items && items.length > 0
}

function setRankChartRef(key, el) {
  if (el) rankChartRefs[key] = el
}

const rankChartRefs = {}
const rankCharts = {}
const rankResizeObservers = {}

// ==================== 数据加载 ====================

function loadFailures() {
  return runFailures(async () => {
    const data = await llmApi.getFailures({
      start: rangeToStart(activeRange.value),
      project_id: failProjectId.value,
      module: failModule.value,
      scene: failScene.value,
      error_type: failErrorType.value,
      order_by: failOrderBy.value,
      page: page.value,
      page_size: pageSize.value,
    })
    failSummary.value = data.summary || {}
    failData.value = {
      rows: data.rows || [],
      filters: { ...EMPTY_FILTERS, ...(data.filters || {}) },
      pagination: data.pagination || {},
      notes: data.notes || {},
    }
    const clamped = failData.value.pagination.page
    if (clamped && clamped !== page.value) page.value = clamped
  })
}

function loadTrends() {
  return runTrends(async () => {
    const params = { start: rangeToStart(activeRange.value) }
    if (failProjectId.value) params.project_id = failProjectId.value
    trendsData.value = await llmApi.getTrends(params)
    await nextTick()
    updateAllCharts()
  })
}

function resetAndLoad() {
  if (page.value !== 1) {
    page.value = 1
    return
  }
  loadFailures()
}

function switchRange(range) {
  activeRange.value = range
}

// ==================== ECharts ====================

async function ensureEcharts() {
  if (echarts) return echarts
  const mod = await import('echarts')
  echarts = mod
  return echarts
}

// ---- 公共配置构建 ----

function buildLineChartOption({ dates, seriesData, yAxisMax, tooltipFormatter }) {
  // seriesData: [{ name, data }]  data 中 null 表示无数据
  const hasLegend = seriesData.length > 1
  // 图例按每行约 10 项估算占位高度，避免图例压住 x 轴标签
  const legendRows = hasLegend ? Math.ceil(seriesData.length / 10) : 0
  return {
    backgroundColor: 'transparent',
    grid: {
      left: 8,
      // 右侧留白：末位刻度文字不再旋转，按最长日期标签（约 40px）预留
      right: 44,
      top: 24,
      bottom: 26 + (hasLegend ? 8 + legendRows * 18 : 0),
      containLabel: true,
    },
    tooltip: {
      trigger: 'axis',
      backgroundColor: palette.value.tooltipBg,
      borderColor: palette.value.tooltipBorder,
      borderWidth: 1,
      textStyle: { color: palette.value.tooltipBody, fontSize: 12 },
      formatter: tooltipFormatter,
    },
    legend: hasLegend ? {
      bottom: 0,
      left: 'center',
      textStyle: { color: palette.value.axisLabel, fontSize: 11 },
      itemWidth: 14,
      itemHeight: 8,
      itemGap: 12,
    } : undefined,
    xAxis: {
      type: 'category',
      boundaryGap: false,
      data: dates,
      axisLine: { lineStyle: { color: palette.value.axis } },
      axisTick: { show: false },
      // 日期只显示「月-日」，避免旋转与截断
      axisLabel: {
        color: palette.value.axisLabel,
        fontSize: 11,
        margin: 10,
        formatter: (v) => String(v).slice(5),
      },
    },
    yAxis: {
      type: 'value',
      min: 0,
      max: yAxisMax || 'auto',
      splitLine: { lineStyle: { color: palette.value.splitLine, type: 'dashed' } },
      axisLine: { show: false },
      axisLabel: { color: palette.value.axisLabel, fontSize: 11, formatter: '{value}%' },
    },
    series: seriesData.map((s, idx) => ({
      name: s.name,
      type: 'line',
      // 数据点较少时强平滑会画出过冲的假峰，收窄平滑强度
      smooth: 0.2,
      symbol: 'circle',
      symbolSize: 5,
      data: s.data,
      itemStyle: { color: PALETTE[idx % PALETTE.length] },
      lineStyle: { color: PALETTE[idx % PALETTE.length], width: 2 },
      areaStyle: seriesData.length === 1 ? {
        color: {
          type: 'linear', x: 0, y: 0, x2: 0, y2: 1,
          colorStops: [
            { offset: 0, color: 'rgba(129, 140, 248, 0.3)' },
            { offset: 1, color: 'rgba(129, 140, 248, 0)' },
          ],
        },
      } : undefined,
    })),
  }
}

// 柱子数量上限：不超过则全部正常展示
const RANK_MAX_BARS = 6
// 触发汇总时，保留的明细条目数（第 1~5 名），第 6 名及以后归入「其他」
const RANK_TOP_N = 5

function toBarSeries(items, topN = RANK_TOP_N, maxBars = RANK_MAX_BARS) {
  // items: [{ key, name, failed_requests, failed_attempts, wasted_cost }]
  const sorted = [...items].sort((a, b) => (b.failed_requests || 0) - (a.failed_requests || 0))
  // 条目数未超过上限：全部展示，不汇总
  if (sorted.length <= maxBars) return sorted

  const head = sorted.slice(0, topN)
  const rest = sorted.slice(topN)
  head.push({
    key: '_other',
    name: '其他',
    isOther: true,
    failed_requests: rest.reduce((s, i) => s + (i.failed_requests || 0), 0),
    failed_attempts: rest.reduce((s, i) => s + (i.failed_attempts || 0), 0),
    wasted_cost: rest.reduce((s, i) => s + (i.wasted_cost || 0), 0),
  })
  return head
}

function niceCeil(value) {
  // 取一个好看的坐标上限，保证多张图共用同一刻度
  const steps = [4, 5, 6, 8, 10, 12, 15, 20, 25, 30, 40, 50, 60, 80, 100]
  for (const s of steps) {
    if (value <= s) return s
  }
  return Math.ceil(value / 100) * 100
}

function buildBarChartOption(series, yAxisMax) {
  if (!series || !series.length) return null

  const names = series.map(i => i.name || i.key)
  const values = series.map(i => i.failed_requests || 0)

  return {
    backgroundColor: 'transparent',
    // 固定几何尺寸（不用 containLabel）：三张图绘图区高度与基线完全一致
    // right 加大：标签改为向右下倾斜后，末位类目的文字会向右伸出
    grid: { left: 36, right: 28, top: 30, bottom: 74 },
    tooltip: {
      trigger: 'axis',
      axisPointer: { type: 'shadow' },
      backgroundColor: palette.value.tooltipBg,
      borderColor: palette.value.tooltipBorder,
      borderWidth: 1,
      textStyle: { color: palette.value.tooltipBody, fontSize: 12 },
      formatter: (params) => {
        const p = params[0]
        if (!p) return ''
        const item = series[p.dataIndex]
        return [
          item.name || item.key,
          `失败请求：${item.failed_requests}`,
          `失败尝试：${item.failed_attempts}`,
          `浪费费用：${formatCost(item.wasted_cost)}`,
        ].join('<br/>')
      },
    },
    xAxis: {
      type: 'category',
      data: names,
      axisLine: { lineStyle: { color: palette.value.axis } },
      axisTick: { show: false },
      axisLabel: {
        color: palette.value.axisLabel,
        fontSize: 11,
        // 斜向下（向右下倾斜）：锚点取文字左上角，所有标签起点等高、
        // 且整体落在坐标轴下方，不再向上侵入绘图区压住柱子
        rotate: -45,
        align: 'left',
        verticalAlign: 'top',
        interval: 0,
        width: 72,
        overflow: 'truncate',
        ellipsis: '…',
        margin: 8,
      },
    },
    yAxis: {
      type: 'value',
      min: 0,
      max: yAxisMax || undefined,
      minInterval: 1,
      splitLine: { lineStyle: { color: palette.value.splitLine, type: 'dashed' } },
      axisLine: { show: false },
      axisLabel: { color: palette.value.axisLabel, fontSize: 11 },
    },
    series: [{
      type: 'bar',
      barWidth: 26,
      barMaxWidth: 32,
      label: {
        show: true,
        position: 'top',
        color: palette.value.axisLabelStrong,
        fontSize: 11,
      },
      data: values.map((v, i) => ({
        value: v,
        itemStyle: {
          color: series[i].isOther ? '#64748b' : {
            type: 'linear', x: 0, y: 1, x2: 0, y2: 0,
            colorStops: [
              { offset: 0, color: PALETTE[i % PALETTE.length] + '33' },
              { offset: 1, color: PALETTE[i % PALETTE.length] },
            ],
          },
          borderRadius: [4, 4, 0, 0],
        },
      })),
    }],
  }
}

// ---- 图表初始化与更新 ----

function initOverallChart() {
  if (!overallChartRef.value || disposed || !echarts) return
  overallChart = echarts.init(overallChartRef.value)
  overallResizeObserver = new ResizeObserver(() => overallChart?.resize())
  overallResizeObserver.observe(overallChartRef.value)
}

function initRankChart(key) {
  const el = rankChartRefs[key]
  if (!el || disposed || !echarts || rankCharts[key]) return
  rankCharts[key] = echarts.init(el)
  rankResizeObservers[key] = new ResizeObserver(() => rankCharts[key]?.resize())
  rankResizeObservers[key].observe(el)
}

function calcYMax(values) {
  // 动态计算 y 轴上限，自适应数据量级，上限 100%
  const valid = values.filter(v => v != null)
  if (!valid.length) return 20
  const max = Math.max(...valid)
  if (max <= 0) return 20
  if (max < 1) return Math.ceil(max * 10) / 10 + 0.5        // 例：0.3% → 1%
  if (max < 5) return Math.ceil(max) + 1                      // 例：1.5% → 3%, 3.2% → 5%
  if (max < 20) return Math.ceil(max / 2) * 2 + 2            // 例：7.1% → 12%
  if (max < 50) return Math.ceil(max / 5) * 5 + 5            // 例：35% → 45%
  return Math.min(100, Math.ceil(max / 10) * 10 + 10)        // 例：85% → 100%
}

function toRatePoint(rate) {
  // 失败率(0~1) → 百分比数值；null / 0 都返回 null，即「不画点」
  if (rate == null) return null
  const v = Number((rate * 100).toFixed(1))
  return v > 0 ? v : null
}

function updateOverallChart() {
  if (!overallChart || !trendsData.value) return
  const key = trendDimension.value

  if (key === 'overall') {
    // 整体趋势
    const daily = trendsData.value.daily
    if (!daily || !daily.length) { overallChart.clear(); return }
    const dates = daily.map(d => d.date)
    const rateData = daily.map(d => toRatePoint(d.failure_rate))
    const option = buildLineChartOption({
      dates,
      seriesData: [{ name: '整体失败率', data: rateData }],
      yAxisMax: calcYMax(rateData),
      tooltipFormatter: (params) => {
        const p = params[0]
        if (!p) return ''
        return `${dates[p.dataIndex]}<br/>失败率：${p.value == null ? '-' : p.value + '%'}`
      },
    })
    overallChart.setOption(option, true)
    return
  }

  // 维度趋势
  const rawItems = trendsData.value.by_dimension?.[key]
  if (!rawItems || !rawItems.length) {
    overallChart.clear()
    return
  }

  // 失败数全为 0 的序列在图上只会是空点，直接不展示（图例也不占位）
  const scored = rawItems
    .map(item => ({
      item,
      failed: (item.daily || []).reduce((s, d) => s + (d.failed_requests || 0), 0),
    }))
    .filter(s => s.failed > 0)
  if (!scored.length) {
    overallChart.clear()
    return
  }

  // 序列过多时图例会堆叠并压住坐标轴，只保留失败请求数 top N，其余合并为「其他」
  const MAX_SERIES = 6
  let items = scored
  if (scored.length > MAX_SERIES) {
    const sorted = [...scored].sort((a, b) => b.failed - a.failed)
    items = sorted.slice(0, MAX_SERIES)
    const acc = {}
    sorted.slice(MAX_SERIES).forEach(({ item }) => {
      (item.daily || []).forEach(d => {
        if (!acc[d.date]) acc[d.date] = { total: 0, failed: 0 }
        acc[d.date].total += d.total_requests || 0
        acc[d.date].failed += d.failed_requests || 0
      })
    })
    items.push({
      item: {
        key: '_other',
        name: '其他',
        daily: Object.entries(acc).map(([date, v]) => ({
          date,
          total_requests: v.total,
          failed_requests: v.failed,
          failure_rate: v.total > 0 ? v.failed / v.total : null,
        })),
      },
      failed: 0,
    })
  }

  const dateSet = new Set()
  items.forEach(({ item }) => item.daily?.forEach(dd => dateSet.add(dd.date)))
  const dates = [...dateSet].sort()
  const seriesData = items.map(({ item }) => {
    const rateMap = {}
    item.daily?.forEach(dd => { rateMap[dd.date] = dd.failure_rate })
    return {
      name: item.name || item.key,
      data: dates.map(d => toRatePoint(rateMap[d])),
    }
  })
  const allValues = seriesData.flatMap(s => s.data).filter(v => v != null)
  const option = buildLineChartOption({
    dates,
    seriesData,
    yAxisMax: calcYMax(allValues),
    tooltipFormatter: (params) => {
      const lines = [dates[params[0]?.dataIndex] || '']
      params.forEach(p => {
        if (p.value != null) lines.push(`${p.seriesName}：${p.value}%`)
      })
      return lines.join('<br/>')
    },
  })
  overallChart.setOption(option, true)
}

function updateRankChart(key, series, yAxisMax) {
  const chart = rankCharts[key]
  if (!chart) return
  if (!series || !series.length) { chart.clear(); return }
  const option = buildBarChartOption(series, yAxisMax)
  if (!option) { chart.clear(); return }
  chart.setOption(option, true)
}

function updateAllCharts() {
  updateOverallChart()

  // 三张排行图共用同一 y 轴上限，柱高才可横向比较
  const seriesMap = {}
  let maxValue = 0
  rankingConfigs.forEach(r => {
    const items = trendsData.value?.top?.[r.key] || []
    const series = items.length ? toBarSeries(items) : []
    seriesMap[r.key] = series
    series.forEach(i => { maxValue = Math.max(maxValue, i.failed_requests || 0) })
  })
  const yAxisMax = maxValue > 0 ? niceCeil(maxValue) : undefined

  rankingConfigs.forEach(r => {
    initRankChart(r.key)
    updateRankChart(r.key, seriesMap[r.key], yAxisMax)
  })
}

function disposeCharts() {
  overallResizeObserver?.disconnect()
  overallChart?.dispose()
  overallChart = null
  overallResizeObserver = null

  Object.keys(rankCharts).forEach(k => {
    rankResizeObservers[k]?.disconnect()
    rankCharts[k]?.dispose()
    delete rankCharts[k]
    delete rankResizeObservers[k]
  })

  echarts = null
}

// ==================== 监听 ====================

watch(activeRange, () => {
  if (failProjectId.value) {
    failProjectId.value = ''
    return
  }
  resetAndLoad()
  // 趋势/排行需要重新加载
  if (activeTab.value !== 'details') {
    loadTrends()
  }
})

watch([failModule, failScene, failErrorType, failProjectId, failOrderBy], () => {
  resetAndLoad()
})

watch(pageSize, () => {
  resetAndLoad()
})

watch(page, () => {
  loadFailures()
})

watch(activeTab, (tab) => {
  if (tab !== 'details' && !trendsData.value) {
    loadTrends()
  }
  nextTick(() => {
    if (tab === 'trends') {
      overallChart?.resize()
    } else if (tab === 'ranking') {
      Object.values(rankCharts).forEach(c => c?.resize())
    }
  })
})

watch(trendDimension, () => {
  nextTick(() => updateOverallChart())
})

// 主题切换：重建 option（canvas 内联色不随 CSS 变量变化）
watch(palette, () => nextTick(() => updateAllCharts()))

// ==================== 生命周期 ====================

onMounted(async () => {
  await ensureEcharts()
  loadFailures()
  if (!projectStore.projects.length) {
    projectStore.fetchProjects().catch(() => {})
  }
  updateTableMaxHeight()
  window.addEventListener('resize', updateTableMaxHeight)
  // 初始化图表容器
  await nextTick()
  initOverallChart()
  rankingConfigs.forEach(r => initRankChart(r.key))
})

onBeforeUnmount(() => {
  disposed = true
  window.removeEventListener('resize', updateTableMaxHeight)
  disposeCharts()
})
</script>

<style lang="scss" scoped>
.failure-analysis-view {
  width: 100%;
  height: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.usage-content {
  display: flex;
  flex-direction: column;
  gap: 16px;
  flex: 1;
  min-height: 0;
  overflow: hidden;
}

/* ==================== 时间范围筛选 ==================== */
.range-filter {
  display: flex;
  gap: 8px;
  flex-shrink: 0;
}

/* ==================== 指标卡 ==================== */
.metric-cards {
  display: grid;
  grid-template-columns: repeat(7, 1fr);
  gap: 12px;
  flex-shrink: 0;
}

.metric-card {
  padding: 16px 12px;
  text-align: center;

  .metric-value {
    font-size: 24px;
    font-weight: 700;
    color: var(--text-primary);
    line-height: 1.2;
  }

  .metric-label {
    font-size: 12px;
    color: var(--text-muted);
    margin-top: 4px;
  }
}

.metric-card--waste {
  border-color: rgba(251, 191, 36, 0.25);
  background: rgba(245, 158, 11, 0.06);

  .metric-value {
    color: var(--warning);
  }
}

.metric-card--danger {
  border-color: rgba(248, 113, 113, 0.25);
  background: rgba(239, 68, 68, 0.05);

  .metric-value {
    color: var(--danger);
  }
}

.metric-card--ok {
  border-color: rgba(52, 211, 153, 0.25);
  background: rgba(16, 185, 129, 0.05);

  .metric-value {
    color: var(--success);
  }
}

/* ==================== Tab 面板 ==================== */
.failure-tabs {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;

  :deep(.el-tabs__header) {
    margin: 0;
    flex-shrink: 0;
  }

  :deep(.el-tabs__content) {
    flex: 1;
    min-height: 0;
    overflow: auto;
  }

  :deep(.el-tab-pane) {
    height: 100%;
  }
}

/* ==================== 明细 Tab ==================== */
.tab-details {
  height: 100%;
  display: flex;
  flex-direction: column;
}

.table-panel {
  flex: 1;
  min-height: 0;
  padding: 16px;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

/* ==================== 筛选栏（基类见全局 index.scss） ==================== */
.filter-bar {
  flex-shrink: 0;
}

/* ==================== 趋势 Tab ==================== */
.trend-toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 12px;
  flex-shrink: 0;
}

.chart-section {
  position: relative;
  flex: 1;
  min-height: 0;
  padding: 16px;
  display: flex;
  flex-direction: column;
  align-items: stretch;
}

.chart-container {
  flex: 1;
  min-height: 0;
  width: 100%;
}

.chart-empty {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--text-muted);
  font-size: 13px;
  pointer-events: none;
}

.chart-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-secondary);
  margin-bottom: 8px;
}

/* ==================== 表格面板 ==================== */
.table-wrapper {
  flex: 1;
  min-height: 0;
}

/* ==================== 单元格 ==================== */
.module-badge {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-primary);
  background: rgba(129, 140, 248, 0.12);
  border: 1px solid rgba(129, 140, 248, 0.25);
  border-radius: var(--radius-xs);
  padding: 2px 8px;
}

.scene-name {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
}

.scene-key {
  font-size: 11px;
  color: var(--text-muted);
  margin-top: 2px;
}

.cell-warn {
  color: var(--warning);
  font-weight: 600;
}

/* ==================== 失败原因标签 ==================== */
.type-badge {
  display: inline-block;
  font-size: 12px;
  font-weight: 600;
  border-radius: var(--radius-xs);
  padding: 1px 8px;
  color: var(--primary);
  background: rgba(99, 102, 241, 0.12);
  border: 1px solid rgba(129, 140, 248, 0.2);
}

.type-badge--warn {
  color: var(--warning);
  background: rgba(245, 158, 11, 0.1);
  border-color: rgba(251, 191, 36, 0.25);
}

.type-badge--danger {
  color: var(--danger);
  background: rgba(239, 68, 68, 0.08);
  border-color: rgba(248, 113, 113, 0.25);
}

.type-badge--muted {
  color: var(--text-muted);
  background: rgba(148, 163, 184, 0.1);
  border-color: rgba(148, 163, 184, 0.25);
}

/* ==================== 展开明细 ==================== */
.type-detail {
  padding: 8px 16px 12px 48px;
}

.type-cause {
  font-size: 12px;
  color: var(--text-secondary);
}

.type-action {
  font-size: 12px;
  color: var(--warning);
  margin-top: 2px;
}

.type-meta {
  font-size: 11px;
  color: var(--text-muted);
  margin-top: 4px;
}

.type-tools {
  display: flex;
  gap: 8px;
  margin-top: 8px;
}

.type-message {
  margin: 8px 0 0;
  padding: 8px 10px;
  max-height: 140px;
  overflow: auto;
  font-size: 11px;
  line-height: 1.6;
  color: var(--text-secondary);
  background: var(--code-bg);
  border: 1px solid var(--glass-border);
  border-radius: var(--radius-xs);
  white-space: pre-wrap;
  word-break: break-all;
}

/* ==================== 分页 + 脚注（同一行） ==================== */
.table-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  flex-shrink: 0;
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px solid var(--glass-border);
}

.pager {
  flex-shrink: 0;
  display: flex;
  justify-content: flex-end;
}

/* ==================== 脚注 ==================== */
.failure-notes {
  flex: 1;
  min-width: 0;

  p {
    font-size: 11px;
    color: var(--text-muted);
    line-height: 1.6;
    margin: 0;
  }
}

/* ==================== 趋势 Tab ==================== */
.tab-trends {
  display: flex;
  flex-direction: column;
  min-height: 400px;
  height: 100%;
}

/* ==================== 排行 Tab ==================== */
.tab-ranking {
  display: flex;
  flex-direction: column;
  min-height: 400px;
  height: 100%;
}

.ranking-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 16px;
  flex: 1;
  min-height: 0;
}

/* ==================== 响应式 ==================== */
@media (max-width: 1400px) {
  .metric-cards {
    grid-template-columns: repeat(4, 1fr);
  }
}

@media (max-width: 1100px) {
  .ranking-grid {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 768px) {
  .metric-cards {
    grid-template-columns: repeat(2, 1fr);
  }
}
</style>
