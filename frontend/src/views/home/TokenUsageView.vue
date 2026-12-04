<template>
  <div class="token-usage-view">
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

      <!-- 统计卡片 -->
      <div class="stat-cards">
        <div class="stat-card glass-panel-hover stat-card--input">
          <div class="stat-value">
            {{ formatTokenCount(currentUsage.input_tokens) }}
          </div>
          <div class="stat-label">
            输入 Token
          </div>
        </div>
        <div class="stat-card glass-panel-hover stat-card--output">
          <div class="stat-value">
            {{ formatTokenCount(currentUsage.output_tokens) }}
          </div>
          <div class="stat-label">
            输出 Token
          </div>
        </div>
        <div class="stat-card glass-panel-hover stat-card--hit">
          <div class="stat-value">
            {{ isEstimated ? '-' : formatTokenCount(currentUsage.input_cache_hit_tokens) }}
          </div>
          <div class="stat-label">
            输入缓存命中
          </div>
        </div>
        <div class="stat-card glass-panel-hover stat-card--miss">
          <div class="stat-value">
            {{ isEstimated ? '-' : formatTokenCount(currentUsage.input_cache_miss_tokens) }}
          </div>
          <div class="stat-label">
            输入缓存未命中
          </div>
        </div>
        <div class="stat-card glass-panel-hover stat-card--cost">
          <div class="stat-value">
            {{ currentUsage.cost > 0 ? '¥' + currentUsage.cost.toFixed(4) : '-' }}
          </div>
          <div class="stat-label">
            预估费用
          </div>
        </div>
      </div>

      <!-- Tab 标签页 -->
      <div class="tab-bar">
        <button
          :class="['tab-item', { active: activeTab === 'detail' }]"
          @click="activeTab = 'detail'"
        >
          <el-icon><List /></el-icon>
          <span>详细记录</span>
        </button>
        <button
          :class="['tab-item', { active: activeTab === 'project' }]"
          @click="activeTab = 'project'"
        >
          <el-icon><Collection /></el-icon>
          <span>按项目统计</span>
        </button>
        <button :class="['tab-item', { active: activeTab === 'trace' }]" @click="activeTab = 'trace'">
          <el-icon><Tickets /></el-icon>
          <span>按任务</span>
        </button>
        <button :class="['tab-item', { active: activeTab === 'requests' }]" @click="activeTab = 'requests'">
          <el-icon><Document /></el-icon>
          <span>请求日志</span>
        </button>
      </div>

      <!-- 详细记录面板 -->
      <div
        v-show="activeTab === 'detail'"
        class="tab-panel glass-panel"
      >
        <!-- 筛选栏 -->
        <div class="filter-bar">
          <el-select
            v-model="filterProject"
            placeholder="筛选项目"
            clearable
            size="small"
            style="width: 180px"
          >
            <el-option
              v-for="p in projectOptions"
              :key="p"
              :label="p"
              :value="p"
            />
          </el-select>
          <el-select
            v-model="filterTaskType"
            placeholder="筛选任务类型"
            clearable
            size="small"
            style="width: 180px"
          >
            <el-option
              v-for="t in taskTypeOptions"
              :key="t.value"
              :label="t.label"
              :value="t.value"
            />
          </el-select>
          <span class="filter-count">{{ logCountLabel }}</span>
        </div>

        <!-- 表格 -->
        <div class="table-wrapper">
          <el-table
            v-loading="loading"
            :data="pagedLogs"
            stripe
            style="width: 100%"
            :header-cell-style="{ background: 'transparent', color: 'var(--text-secondary)', fontWeight: 600, borderBottom: '2px solid var(--glass-border)' }"
          >
            <el-table-column
              prop="created_at"
              label="时间"
              width="160"
            />
            <el-table-column
              prop="project"
              label="项目"
              min-width="120"
            >
              <template #default="{ row }">
                {{ row.project || '-' }}
              </template>
            </el-table-column>
            <el-table-column
              prop="task_type"
              label="任务类型"
              width="140"
            >
              <template #default="{ row }">
                {{ getTaskTypeText(row.task_type) }}
              </template>
            </el-table-column>
            <el-table-column
              label="输入"
              width="100"
              align="right"
            >
              <template #default="{ row }">
                {{ formatTokenCount(row.input_tokens) }}
              </template>
            </el-table-column>
            <el-table-column
              label="输出"
              width="100"
              align="right"
            >
              <template #default="{ row }">
                {{ formatTokenCount(row.output_tokens) }}
              </template>
            </el-table-column>
            <el-table-column
              label="缓存命中"
              width="110"
              align="right"
            >
              <template #default="{ row }">
                <template v-if="isLogEstimated(row)">
                  <span class="token-estimated">预估</span>
                </template>
                <template v-else>
                  {{ formatTokenCount(row.input_cache_hit_tokens) }}
                </template>
              </template>
            </el-table-column>
            <el-table-column
              label="缓存未命中"
              width="110"
              align="right"
            >
              <template #default="{ row }">
                <template v-if="isLogEstimated(row)">
                  <span class="token-estimated">预估</span>
                </template>
                <template v-else>
                  {{ formatTokenCount(row.input_cache_miss_tokens) }}
                </template>
              </template>
            </el-table-column>
            <el-table-column
              label="费用"
              width="100"
              align="right"
            >
              <template #default="{ row }">
                {{ row.cost > 0 ? '¥' + Number(row.cost).toFixed(4) : '-' }}
              </template>
            </el-table-column>
            <template #empty>
              <span v-if="isRangeEmpty">{{ { today: '今日', week: '本周', month: '本月', all: '暂' }[activeRange] }}暂无数据</span>
              <span v-else>暂无匹配数据</span>
            </template>
          </el-table>
        </div>

        <!-- 分页 -->
        <div class="pagination-bar">
          <el-pagination
            v-model:current-page="currentPage"
            v-model:page-size="pageSize"
            :total="filteredLogs.length"
            :page-sizes="[20, 50, 100]"
            layout="total, sizes, prev, pager, next"
            size="small"
            background
          />
        </div>
      </div>

      <!-- 按项目统计面板 -->
      <div
        v-show="activeTab === 'project'"
        class="tab-panel glass-panel"
      >
        <div class="project-panel-scroll">
          <EmptyState
            v-if="filteredProjectStats.length === 0 && !loading"
            icon="DataLine"
            text="暂无数据"
          />
          <template v-else>
            <div
              v-for="group in projectStatGroups"
              :key="group.key"
              class="project-stats-group"
            >
              <!-- 仅当存在「已删除的项目」分组时才显示分组标题，避免单一分组时多一层噪音 -->
              <div
                v-if="projectStatGroups.length > 1"
                class="project-stats-group-title"
              >
                {{ group.title }}
                <span class="project-stats-group-count">{{ group.stats.length }}</span>
              </div>
              <div class="project-stats-list">
                <div
                  v-for="stat in group.stats"
                  :key="stat.project_title"
                  class="project-stat-card"
                  :class="{ 'project-stat-card--deleted': stat.is_deleted }"
                >
                  <div class="project-stat-header">
                    <span class="project-stat-title">{{ stat.project_title || '-' }}</span>
                    <span class="project-stat-badge">{{ formatTokenCount(stat.total_tokens) }} tokens · {{ stat.cost > 0 ? '¥' + stat.cost.toFixed(4) : '-' }}</span>
                  </div>
                  <div class="project-stat-progress">
                    <div
                      class="project-stat-progress-bar"
                      :style="{ width: getProjectPercent(stat) + '%' }"
                    />
                  </div>
                  <div class="project-stat-detail">
                    <span>输入: {{ formatTokenCount(stat.input_tokens) }}</span>
                    <span>输出: {{ formatTokenCount(stat.output_tokens) }}</span>
                    <span>命中: {{ isProjectEstimated(stat) ? '预估' : formatTokenCount(stat.input_cache_hit_tokens) }}</span>
                    <span>未命中: {{ isProjectEstimated(stat) ? '预估' : formatTokenCount(stat.input_cache_miss_tokens) }}</span>
                  </div>
                </div>
              </div>
            </div>
          </template>
        </div>
      </div>

      <!-- 按任务统计面板（一次前端请求 = 一行，按 trace_id 聚合） -->
      <div
        v-show="activeTab === 'trace'"
        class="tab-panel glass-panel"
      >
        <div class="filter-bar">
          <span class="filter-count">
            共 {{ tracePagination.total || 0 }} 次请求 · 累计 {{ formatTokenCount(traceSummary.calls || 0) }} 次 LLM 调用
            <template v-if="traceSummary.avg_calls_per_trace">
              · 平均 {{ Number(traceSummary.avg_calls_per_trace).toFixed(1) }} 次/请求
            </template>
          </span>
        </div>

        <div class="table-wrapper">
          <el-table
            v-loading="tabLoading"
            :data="traceRows"
            stripe
            style="width: 100%"
            :header-cell-style="headerCellStyle"
          >
            <el-table-column
              label="请求 trace_id"
              width="150"
            >
              <template #default="{ row }">
                <span
                  class="trace-id"
                  :class="{ 'trace-id--ungrouped': !row.trace_id }"
                  :title="row.trace_id || row.trace_name"
                >{{ shortTraceId(row.trace_name) }}</span>
              </template>
            </el-table-column>
            <el-table-column
              prop="scene_name"
              label="场景"
              min-width="180"
            >
              <template #default="{ row }">
                {{ getTaskTypeText(row.scene) || row.scene_name || '-' }}
              </template>
            </el-table-column>
            <el-table-column
              label="调用次数"
              width="100"
              align="right"
            >
              <template #default="{ row }">
                {{ row.calls }}
              </template>
            </el-table-column>
            <el-table-column
              label="输入"
              width="100"
              align="right"
            >
              <template #default="{ row }">
                {{ formatTokenCount(row.input_tokens) }}
              </template>
            </el-table-column>
            <el-table-column
              label="输出"
              width="100"
              align="right"
            >
              <template #default="{ row }">
                {{ formatTokenCount(row.output_tokens) }}
              </template>
            </el-table-column>
            <el-table-column
              label="费用"
              width="100"
              align="right"
            >
              <template #default="{ row }">
                {{ row.cost > 0 ? '¥' + Number(row.cost).toFixed(4) : '-' }}
              </template>
            </el-table-column>
            <el-table-column
              label="最后调用时间"
              width="160"
            >
              <template #default="{ row }">
                {{ formatDate(row.last_at) || '-' }}
              </template>
            </el-table-column>
            <template #empty>
              <span>暂无数据</span>
            </template>
          </el-table>
        </div>

        <div class="pagination-bar">
          <el-pagination
            v-model:current-page="tracePage"
            :page-size="tracePageSize"
            :total="tracePagination.total || 0"
            layout="total, prev, pager, next"
            size="small"
            background
          />
        </div>
      </div>

      <!-- 请求日志面板（全量 /api/ 请求） -->
      <div
        v-show="activeTab === 'requests'"
        class="tab-panel glass-panel"
      >
        <div class="filter-bar">
          <el-input
            v-model="requestPath"
            placeholder="筛选路径"
            clearable
            size="small"
            style="width: 220px"
          />
          <el-select
            v-model="requestStatus"
            placeholder="筛选状态码"
            clearable
            size="small"
            style="width: 140px"
          >
            <el-option
              v-for="s in [200, 400, 401, 403, 404, 500]"
              :key="s"
              :label="s"
              :value="s"
            />
          </el-select>
          <span class="filter-count">共 {{ requestPagination.total || 0 }} 条</span>
        </div>

        <div class="table-wrapper">
          <el-table
            v-loading="tabLoading"
            :data="requestRows"
            stripe
            style="width: 100%"
            :header-cell-style="headerCellStyle"
          >
            <el-table-column
              label="时间"
              width="160"
            >
              <template #default="{ row }">
                {{ formatDate(row.created_at) || '-' }}
              </template>
            </el-table-column>
            <el-table-column
              prop="method"
              label="方法"
              width="80"
            />
            <el-table-column
              prop="path"
              label="路径"
              min-width="240"
              show-overflow-tooltip
            />
            <el-table-column
              label="状态码"
              width="90"
              align="right"
            >
              <template #default="{ row }">
                <span :class="statusClass(row.status_code)">{{ row.status_code }}</span>
              </template>
            </el-table-column>
            <el-table-column
              label="耗时"
              width="120"
              align="right"
            >
              <template #default="{ row }">
                {{ formatDurationMs(row.duration_ms) }}
                <span
                  v-if="row.is_streaming"
                  class="token-estimated"
                >首字节</span>
              </template>
            </el-table-column>
            <el-table-column
              label="trace_id"
              width="150"
            >
              <template #default="{ row }">
                <span
                  class="trace-id"
                  :class="{ 'trace-id--ungrouped': !row.trace_id }"
                  :title="row.trace_id"
                >{{ shortTraceId(row.trace_id) }}</span>
              </template>
            </el-table-column>
            <el-table-column
              label="用户"
              width="120"
            >
              <template #default="{ row }">
                {{ row.username || '-' }}
              </template>
            </el-table-column>
            <el-table-column
              label="错误"
              min-width="180"
              show-overflow-tooltip
            >
              <template #default="{ row }">
                {{ row.error || '-' }}
              </template>
            </el-table-column>
            <template #empty>
              <span>暂无数据</span>
            </template>
          </el-table>
        </div>

        <div class="pagination-bar">
          <el-pagination
            v-model:current-page="requestPage"
            :page-size="requestPageSize"
            :total="requestPagination.total || 0"
            layout="total, prev, pager, next"
            size="small"
            background
          />
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, watch } from 'vue'
import { tokenUsageApi } from '@/api/tokenUsage'
import { formatTokenCount, formatDate } from '@/utils/format'
import AppButton from '@/components/common/AppButton.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import { useAsyncAction } from '@/composables/useAsyncAction'
import { List, Collection, Tickets, Document } from '@element-plus/icons-vue'

const ranges = [
  { value: 'today', label: '今日' },
  { value: 'week', label: '本周' },
  { value: 'month', label: '本月' },
  { value: 'all', label: '全部' },
]

const { loading, run: runAction } = useAsyncAction({ errorMsg: '加载数据失败' })
// 新增两个 tab 的独立 loading：避免与「详细记录」表格共用导致互相转圈
const { loading: tabLoading, run: runTabAction } = useAsyncAction({ errorMsg: '加载数据失败' })
const activeRange = ref('today')
const activeTab = ref('detail')
const statsData = ref(null)
const logs = ref([])
const logsTotal = ref(0)
const projectStats = ref([])

// 筛选和分页
const filterProject = ref('')
const filterTaskType = ref('')
const currentPage = ref(1)
const pageSize = ref(20)

// 「按任务」tab：服务端分页
const traceRows = ref([])
const traceSummary = ref({})
const tracePagination = ref({ total: 0 })
const tracePage = ref(1)
const tracePageSize = 20

// 「请求日志」tab：服务端分页 + 路径 / 状态码筛选
const requestRows = ref([])
const requestPagination = ref({ total: 0 })
const requestPage = ref(1)
const requestPageSize = 20
const requestPath = ref('')
const requestStatus = ref('')

// 新表格共用的表头样式（与「详细记录」表格保持一致）
const headerCellStyle = {
  background: 'transparent',
  color: 'var(--text-secondary)',
  fontWeight: 600,
  borderBottom: '2px solid var(--glass-border)',
}

const currentUsage = computed(() => {
  if (!statsData.value) return {}
  return statsData.value[activeRange.value] || statsData.value.all || {}
})

const isEstimated = computed(() => {
  const u = currentUsage.value
  return (u.input_cache_hit_tokens || 0) === 0 && (u.input_cache_miss_tokens || 0) === 0
})

const isRangeEmpty = computed(() => {
  const u = currentUsage.value
  return !u.total_tokens && !u.count
})

// 明细与项目统计均按时间范围由后端返回（明细最多最近 100 条），
// 前端不再按本地时间二次过滤，避免与后端 Asia/Shanghai 口径产生差异
// 项目统计直接消费后端按范围聚合的结果，避免用最多 100 条明细重算导致严重漏计
const filteredProjectStats = computed(() => {
  return (projectStats.value || []).map((s) => ({
    project_title: s.project_title,
    // 项目是否已软删除：软删除不清理 token 日志，这里仅用于分组展示
    is_deleted: !!s.project_is_deleted,
    input_tokens: s.input_tokens || 0,
    output_tokens: s.output_tokens || 0,
    total_tokens: s.total_tokens || 0,
    input_cache_hit_tokens: s.input_cache_hit_tokens || 0,
    input_cache_miss_tokens: s.input_cache_miss_tokens || 0,
    cost: Number(s.cost || 0),
  })).sort((a, b) => b.total_tokens - a.total_tokens)
})

// 项目统计分组：正常项目 / 已删除的项目（已删除分组无数据时不产生）
const projectStatGroups = computed(() => {
  const groups = []
  const active = filteredProjectStats.value.filter(s => !s.is_deleted)
  const deleted = filteredProjectStats.value.filter(s => s.is_deleted)
  if (active.length) groups.push({ key: 'active', title: '我的项目', stats: active })
  if (deleted.length) groups.push({ key: 'deleted', title: '已删除的项目', stats: deleted })
  return groups
})

// 项目选项
const projectOptions = computed(() => {
  const set = new Set(logs.value.map(l => l.project).filter(Boolean))
  return Array.from(set).sort()
})

// 任务类型选项
const taskTypeOptions = computed(() => {
  const set = new Set(logs.value.map(l => l.task_type).filter(Boolean))
  return Array.from(set).sort().map(t => ({ value: t, label: getTaskTypeText(t) }))
})

// 筛选后的日志（后端已按时间范围返回，此处仅做项目 / 任务类型二次筛选）
const filteredLogs = computed(() => {
  let result = logs.value
  if (filterProject.value) {
    result = result.filter(l => l.project === filterProject.value)
  }
  if (filterTaskType.value) {
    result = result.filter(l => l.task_type === filterTaskType.value)
  }
  return result
})

// 明细条数提示：后端只返回范围内最近 100 条，超出时明确告知，避免「共 100 条」误导
const logCountLabel = computed(() => {
  const shown = filteredLogs.value.length
  const hasClientFilter = !!(filterProject.value || filterTaskType.value)
  if (!hasClientFilter && logsTotal.value > shown) {
    return `共 ${logsTotal.value} 条（仅展示最近 ${shown} 条）`
  }
  return `共 ${shown} 条`
})

// 分页后的日志
const pagedLogs = computed(() => {
  const start = (currentPage.value - 1) * pageSize.value
  return filteredLogs.value.slice(start, start + pageSize.value)
})

// 筛选变化时重置页码
watch([filterProject, filterTaskType], () => {
  currentPage.value = 1
})

// 时间范围变化时重置页码和筛选，并重新按新范围取数（明细与项目统计都需刷新）
watch(activeRange, () => {
  currentPage.value = 1
  filterProject.value = ''
  filterTaskType.value = ''
  loadData()
  // 新增两个 tab 同样按范围收窄：清掉旧范围结果并重置页码
  tracePage.value = 1
  requestPage.value = 1
  if (activeTab.value === 'trace') loadTraceRows()
  if (activeTab.value === 'requests') loadRequestRows()
})

// 新 tab 按需加载：切过去时才发请求（首次进入也会取一次）
watch(activeTab, (tab) => {
  if (tab === 'trace') {
    tracePage.value = 1
    loadTraceRows()
  } else if (tab === 'requests') {
    requestPage.value = 1
    loadRequestRows()
  }
})

watch(tracePage, () => loadTraceRows())
watch(requestPage, () => loadRequestRows())
watch([requestPath, requestStatus], () => {
  requestPage.value = 1
  loadRequestRows()
})

function isLogEstimated(row) {
  return (row.input_cache_hit_tokens || 0) === 0 && (row.input_cache_miss_tokens || 0) === 0
}

function isProjectEstimated(stat) {
  return (stat.input_cache_hit_tokens || 0) === 0 && (stat.input_cache_miss_tokens || 0) === 0
}

function getProjectPercent(stat) {
  if (!filteredProjectStats.value.length) return 0
  const max = filteredProjectStats.value[0].total_tokens || 1
  return Math.min((stat.total_tokens / max) * 100, 100)
}

function switchRange(range) {
  activeRange.value = range
}

function loadData() {
  return runAction(async () => {
    // 把时间范围下推给后端：明细与项目聚合都在数据库端按范围收窄
    const data = await tokenUsageApi.getStats({ range: activeRange.value })
    const usage = data.usage || data
    statsData.value = usage
    logs.value = usage.logs || []
    logsTotal.value = usage.logs_total ?? (usage.logs || []).length
    projectStats.value = usage.project_stats || []
  })
}

// 时间范围 → 后端 start/end（`YYYY-MM-DD`，后端按 `created_at__date` 收窄）
// 「本周」沿用后端 `start_of_week = today - 7 天` 的滚动口径，避免两处口径打架
function currentRangeDates() {
  const fmt = (d) => {
    const y = d.getFullYear()
    const m = String(d.getMonth() + 1).padStart(2, '0')
    const day = String(d.getDate()).padStart(2, '0')
    return `${y}-${m}-${day}`
  }
  const today = new Date()
  if (activeRange.value === 'today') return { start: fmt(today), end: fmt(today) }
  if (activeRange.value === 'week') {
    const from = new Date(today)
    from.setDate(from.getDate() - 7)
    return { start: fmt(from), end: fmt(today) }
  }
  if (activeRange.value === 'month') {
    return { start: fmt(new Date(today.getFullYear(), today.getMonth(), 1)), end: fmt(today) }
  }
  return {}
}

// 按任务（trace_id）聚合：一次前端请求 = 一行
function loadTraceRows() {
  return runTabAction(async () => {
    const data = await tokenUsageApi.getTraceSummary({
      ...currentRangeDates(),
      page: tracePage.value,
      page_size: tracePageSize,
    })
    traceRows.value = data.rows || []
    traceSummary.value = data.summary || {}
    tracePagination.value = data.pagination || { total: 0 }
  })
}

// 全量 API 请求日志
function loadRequestRows() {
  return runTabAction(async () => {
    const data = await tokenUsageApi.getApiRequestLogs({
      ...currentRangeDates(),
      page: requestPage.value,
      page_size: requestPageSize,
      path: requestPath.value,
      status_code: requestStatus.value,
    })
    requestRows.value = data.rows || []
    requestPagination.value = data.pagination || { total: 0 }
  })
}

// trace_id 截断展示：完整值通过 title 提示，避免表格被 32 位十六进制撑开
function shortTraceId(value) {
  if (!value) return '-'
  return value.length > 10 ? `${value.slice(0, 8)}…` : value
}

function formatDurationMs(ms) {
  const value = Number(ms) || 0
  if (value < 1000) return `${value}ms`
  return `${(value / 1000).toFixed(2)}s`
}

function statusClass(code) {
  const num = Number(code) || 0
  if (num >= 500) return 'status-code status-code--error'
  if (num >= 400) return 'status-code status-code--warn'
  return 'status-code'
}

// 子调用后缀：stream_structured 的 repair / regen 轮次会在 task_type 后追加后缀
// （与后端 `apps/llm/services.py` 的 `_SUBTASK_SUFFIXES` 保持一致）
const TASK_SUBTASK_SUFFIXES = ['_repair', '_retry']

function getTaskTypeText(taskType) {
  const texts = {
    'outline': '大纲-大纲生成',
    'volume_structure_analyze': '卷-结构分析',
    'volume_detail_expand': '卷-逐卷扩展',
    'volume_quality_eval': '卷-质量评分',
    'volume_chat': '卷-聊天',
    'volume_chat_merge': '卷-跨卷合并',
    'volume_single_optimize': '卷-单卷优化',
    'volume_single_generate': '卷-单卷生成',
    // 旧任务类型（历史日志展示兼容）
    'volume_analysis': '卷-大纲分析（旧）',
    'volume_generate': '卷-批量生成（旧）',
    'volume_optimize': '卷-批量优化（旧）',
    'chapter_outline': '章节-大纲生成（旧）',
    'chapter_content': '章节-正文生成（旧）',
    'chapter_verify': '章节-校验',
    'chapter_verify_fix': '章节-校验修复',
    'chapter_split': '章节-拆分',
    'chapter_chat': '章节-对话写作',
    'character_generate': '角色-角色生成',
    'character_polish': '角色-角色润色',
    'character_check': '角色-角色检测',
    'character_optimize': '角色-角色优化',
    'timeline_generate': '时间线-生成',
    'timeline_chat': '时间线-聊天',
    'timeline_single_optimize': '时间线-单项优化',
    'timeline_generate_fields': '时间线-字段生成',
    'timeline_merge': '时间线-合并',
    'timeline_check': '时间线-一致性检查',
    'timeline_check_optimize': '时间线-一致性修复',
    'worldview_build': '世界观-构建',
    'worldview_doc_build': '世界观-文档构建',
    'worldview_doc_chat': '世界观-文档对话',
    'worldview_faction_extract': '世界观-阵营提取',
    'worldview_deepen': '世界观-宏观缺口检测',
    'worldview_deepen_integrate': '世界观-缺口检测整合',
    'worldview_consistency': '世界观-宏观一致性检查',
    'worldview_consistency_fix': '世界观-宏观一致性修复',
    'faction_design': '世界观-阵营生成',
    'location_design': '世界观-地点生成',
    'relation_generate': '世界观-关系生成',
    'worldview_foundation': '世界观-世界基础生成',
    'worldview_power': '世界观-力量体系生成',
    'worldview_races': '世界观-种族族群生成',
    'worldview_society': '世界观-组织势力生成',
    'worldview_culture': '世界观-文化习俗生成',
    'worldview_history': '世界观-重要事件生成',
    'worldview_special': '世界观-特殊规则生成',
    'worldview_setting': '世界观-基础设定生成',
    'worldview_init_question': '世界观-引导问题',
    'worldview_chat': '世界观-聊天',
    'project_title_suggest_json': '项目-书名建议',
    'project_description_suggest': '项目-简介建议',
    'project_info_generate': '项目-信息生成',
    'project_title_suggest': '项目-书名建议',
    'project_title_rewrite': '项目-书名改写',
    'project_description_optimize': '项目-简介优化',
    'project_enhance_description': '项目-描述完善',
    'project_title_candidates': '项目-书名候选',
    'note_polish': '随手记-AI整理',
    'character_state_extract': '角色-状态提取',
    // 补齐缺失场景（此前直接显示原始英文 key）
    'outline_build': '大纲-大纲构建',
    'outline_conflict_check': '大纲-冲突检查',
    'character_design': '角色-角色设计',
    'character_from_outline': '角色-从大纲提取',
    'character_from_volume': '角色-从本卷生成',
    'prompt_optimize_generate': '提示词-变体生成',
    'prompt_optimize_gen': '提示词-变体生成（旧）',
    'prompt_optimize_score': '提示词-评分',
    'prompt_optimize_judge': '提示词-评委选优',
    'volume_structure_eval': '卷-结构评测',
    'volume_structure_eval_none': '卷-结构评测（关思考）',
    'volume_structure_eval_low': '卷-结构评测（开思考）',
    'volume_content_quality_eval': '卷-内容质量评测',
    'default': '默认配置',
    'probe_check': '探针检查',
    'ok': '未分类',
    'chapter_outline_generate': '章节-大纲生成',
    'chapter_content_generate': '章节-正文生成',
    'chapter_verify': '章节-校验',
    'chapter_verify_fix': '章节-校验修复',
    'chapter_split': '章节-拆分',
    'chapter_chat': '章节-对话改写',
    'batch_chapter_check': '章节-批量校验',
    'batch_chapter_fix': '章节-批量修复',
    'chapter_scoring': '章节-评分',
    'reader_review': '章节-读者审阅',
    'other': '其他任务',
  }
  if (!taskType) return taskType
  // 先剥子调用后缀再查表：一次覆盖 outline_build_repair / chapter_content_generate_retry 等
  const suffix = TASK_SUBTASK_SUFFIXES.find(s => taskType.endsWith(s))
  const baseKey = suffix ? taskType.slice(0, -suffix.length) : taskType
  return texts[baseKey] || texts[taskType] || baseKey
}

onMounted(() => {
  loadData()
})
</script>

<style lang="scss" scoped>
.token-usage-view {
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

/* ==================== 统计卡片 ==================== */
.stat-cards {
  display: grid;
  grid-template-columns: repeat(5, 1fr);
  gap: 12px;
  flex-shrink: 0;
}

.stat-card {
  padding: 16px;
  text-align: center;

  .stat-value {
    font-size: 24px;
    font-weight: 700;
    color: var(--text-primary);
    line-height: 1.2;
  }

  .stat-label {
    font-size: 12px;
    color: var(--text-muted);
    margin-top: 4px;
  }
}

.stat-card--hit,
.stat-card--output {
  border-color: rgba(129, 140, 248, 0.25);
  background: rgba(99, 102, 241, 0.06);

  .stat-value {
    color: var(--primary);
  }
}

.stat-card--miss {
  border-color: rgba(248, 113, 113, 0.25);
  background: rgba(239, 68, 68, 0.05);

  .stat-value {
    color: var(--danger);
  }
}

.stat-card--cost {
  border-color: rgba(251, 191, 36, 0.25);
  background: rgba(245, 158, 11, 0.05);

  .stat-value {
    color: var(--warning);
  }
}

/* ==================== Tab 标签页（基类见全局 index.scss） ==================== */
.tab-bar {
  flex-shrink: 0;
}

.tab-item .el-icon {
  font-size: 16px;
}

/* ==================== Tab 面板 ==================== */
.tab-panel {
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

/* ==================== 表格容器 ==================== */
.table-wrapper {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
}

/* ==================== 分页栏 ==================== */
.pagination-bar {
  flex-shrink: 0;
  display: flex;
  justify-content: flex-end;
  padding-top: 12px;
  border-top: 1px solid var(--glass-border);
  margin-top: 12px;
}

/* ==================== 预估标记 ==================== */
.token-estimated {
  display: inline-block;
  font-size: 11px;
  color: var(--text-muted);
  background: rgba(107, 114, 128, 0.2);
  border-radius: 3px;
  padding: 0 6px;
  vertical-align: middle;
}

/* ==================== trace_id / 状态码展示 ==================== */
.trace-id {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12px;
  color: var(--text-secondary);
}

/* 存量数据（`trace_id` 为空）聚合出的「未分组」行 */
.trace-id--ungrouped {
  color: var(--text-muted);
}

.status-code {
  font-weight: 600;
  color: var(--text-secondary);
}

.status-code--warn {
  color: var(--warning);
}

.status-code--error {
  color: var(--danger);
}

/* ==================== 项目统计面板 ==================== */
.project-panel-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding-right: 4px;
}

.project-stats-group + .project-stats-group {
  margin-top: 20px;
}

.project-stats-group-title {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
  font-size: 13px;
  font-weight: 600;
  color: var(--text-secondary);
}

.project-stats-group-count {
  font-size: 11px;
  font-weight: 600;
  color: var(--text-muted);
  background: var(--overlay-soft);
  border-radius: var(--radius-xs);
  padding: 1px 7px;
}

.project-stats-list {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.project-stat-card {
  background: var(--overlay-subtle);
  border: 1px solid var(--glass-border);
  border-radius: var(--radius-sm);
  padding: 16px;
  transition: all var(--transition-fast);

  &:hover {
    background: rgba(99, 102, 241, 0.06);
    border-color: rgba(129, 140, 248, 0.25);
  }
}

// 已删除项目：降低对比度，与「我的项目」区分（与首页回收站卡片口径一致）
.project-stat-card--deleted {
  opacity: 0.85;
}

.project-stat-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
}

.project-stat-title {
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary);
}

.project-stat-badge {
  font-size: 12px;
  font-weight: 600;
  color: var(--primary);
  background: rgba(99, 102, 241, 0.1);
  border: 1px solid rgba(129, 140, 248, 0.2);
  border-radius: var(--radius-xs);
  padding: 2px 10px;
}

.project-stat-progress {
  height: 6px;
  background: var(--overlay-soft);
  border-radius: 3px;
  overflow: hidden;
  margin-bottom: 10px;
}

.project-stat-progress-bar {
  height: 100%;
  background: var(--primary-gradient);
  border-radius: 3px;
  transition: width var(--transition-normal);
}

.project-stat-detail {
  display: flex;
  justify-content: space-between;
  font-size: 12px;
  color: var(--text-muted);
}

/* ==================== 响应式 ==================== */
@media (max-width: 1200px) {
  .stat-cards {
    grid-template-columns: repeat(3, 1fr);
  }
}

@media (max-width: 768px) {
  .stat-cards {
    grid-template-columns: repeat(2, 1fr);
  }

  .project-stat-detail {
    flex-wrap: wrap;
    gap: 4px 12px;
  }
}
</style>
