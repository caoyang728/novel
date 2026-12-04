<!--
  提示词工作台（合并后的单页面）

  - 左：按 app 分组的提示词列表（来自聚合 API，含优化统计）
  - 右：代码版本区（只读 + 复制 + 试渲染）+ 优化存档列表 + 优化进度 + 优化配置
  - 弹窗：试渲染、版本对比、优化配置

  关键概念（见 plan-prompt-workspace.md）：
  - 提示词的运行时唯一真源是各 app 的 `prompts.py` 常量，本页只做展示
  - 优化结果存档于 PromptRevision，由人审阅后手动复制进代码
  - 使用 promptWorkspaceApi.getWorkspace() 一次获取列表 + 优化统计

  数据来源：`/api/prompt/workspace/` + `/api/prompt/` + `/api/prompt/optimization/`（见 api/prompt.js）
-->
<template>
  <div class="prompt-workspace-view">
    <div class="workspace-body">
      <!-- ==================== 左：列表 ==================== -->
      <aside class="list-panel glass-panel">
        <div class="panel-title">
          提示词
          <span class="panel-count">{{ filteredPrompts.length }}</span>
          <label class="filter-toggle">
            <el-switch
              v-model="onlyOptimized"
              size="small"
            />
            <span class="filter-label">仅看已编辑过</span>
          </label>
        </div>
        <div class="list-scroll">
          <EmptyState
            v-if="!filteredPrompts.length"
            icon="Document"
            text="没有匹配的提示词"
          />
          <div
            v-for="group in groupedPrompts"
            :key="group.app"
            class="prompt-group"
          >
            <div
              class="group-header"
              @click="toggleGroup(group.app)"
            >
              <el-icon
                class="group-caret"
                :class="{ collapsed: collapsed[group.app] }"
              >
                <CaretBottom />
              </el-icon>
              <span class="group-name">{{ group.name }}</span>
              <span class="group-count">{{ group.items.length }}</span>
            </div>
            <div
              v-show="!collapsed[group.app]"
              class="group-items"
            >
              <div
                v-for="item in group.items"
                :key="item.key"
                class="prompt-item"
                :class="{ active: item.key === selectedKey }"
                @click="selectPrompt(item.key)"
              >
                <div class="item-top">
                  <span class="item-name text-ellipsis">{{ item.name }}</span>
                  <span
                    v-if="item.best_score != null"
                    class="item-score"
                  >
                    {{ item.best_score.toFixed(1) }}
                  </span>
                </div>
                <div class="item-meta">
                  <span class="item-key text-ellipsis">{{ item.key }}</span>
                  <span
                    v-if="item.optimization_count > 0"
                    class="item-opt-count"
                  >
                    {{ item.optimization_count }} 次优化
                  </span>
                </div>
              </div>
            </div>
          </div>
        </div>
      </aside>

      <!-- ==================== 右：详情 ==================== -->
      <section
        v-loading="detailLoading"
        class="detail-panel glass-panel"
      >
        <EmptyState
          v-if="!detail"
          icon="Pointer"
          text="请选择左侧提示词"
        />
        <template v-else>
          <!-- 头部（始终可见） -->
          <div class="detail-header">
            <div class="detail-title-row">
              <h3 class="detail-name">
                {{ detail.name }}
              </h3>
              <span class="detail-key">{{ detail.key }}</span>
              <el-tag
                size="small"
                effect="plain"
              >
                {{ detail.group || detail.app }}
              </el-tag>
              <AppButton
                size="small"
                class="detail-render-btn"
                @click="openRenderModal"
              >
                试渲染
              </AppButton>
            </div>
            <!-- <div class="adopt-tip">
              <el-icon><InfoFilled /></el-icon>
              <span>采纳方式：复制下方提示词 → 修改对应 app 的 prompts.py → 重启服务生效</span>
            </div> -->
          </div>

          <!-- Tab 内容区 -->
          <el-tabs
            v-model="activeTab"
            class="detail-tabs"
            @tab-change="handleTabChange"
          >
            <!-- Tab 1: 代码提示词 -->
            <el-tab-pane
              label="代码提示词"
              name="code"
            >
              <div class="code-version-section">
                <div class="var-tags">
                  <span class="var-tags-label">可用变量：</span>
                  <el-tag
                    v-for="v in detail.variables"
                    :key="v.name"
                    size="small"
                    effect="plain"
                    class="var-tag"
                    :title="variableTitle(v)"
                  >
                    {{ v.name }}
                  </el-tag>
                  <span
                    v-if="!detail.variables.length"
                    class="var-tags-empty"
                  >该提示词无占位符</span>
                </div>
                <div class="code-inner-tabs">
                  <el-tabs
                    v-model="codeInnerTab"
                    class="code-inner-el-tabs"
                  >
                    <el-tab-pane
                      label="System Prompt"
                      name="system"
                    >
                      <div class="prompt-editor-field">
                        <pre class="prompt-pre prompt-pre-fill">{{ detail.code_system_prompt || '（空）' }}</pre>
                        <AppButton
                          size="small"
                          class="copy-float-btn"
                          @click="copyText(detail.code_system_prompt, 'System Prompt')"
                        >
                          复制
                        </AppButton>
                      </div>
                    </el-tab-pane>
                    <el-tab-pane
                      v-if="detail.code_system_prompt_suffix"
                      label="System Prompt（固定段, 不参与优化）"
                      name="suffix"
                    >
                      <div class="prompt-editor-field">
                        <pre class="prompt-pre prompt-pre-fill">{{ detail.code_system_prompt_suffix }}</pre>
                        <AppButton
                          size="small"
                          class="copy-float-btn"
                          @click="copyText(detail.code_system_prompt_suffix, '固定段')"
                        >
                          复制
                        </AppButton>
                        <span class="hint-float">固定，不参与优化</span>
                      </div>
                    </el-tab-pane>
                    <el-tab-pane
                      label="User Prompt"
                      name="user"
                    >
                      <div class="prompt-editor-field">
                        <pre class="prompt-pre prompt-pre-fill">{{ detail.code_user_prompt_template || '（空）' }}</pre>
                        <AppButton
                          size="small"
                          class="copy-float-btn"
                          @click="copyText(detail.code_user_prompt_template, 'User Prompt')"
                        >
                          复制
                        </AppButton>
                      </div>
                    </el-tab-pane>
                  </el-tabs>
                </div>
              </div>
            </el-tab-pane>

            <!-- Tab 2: 优化记录 -->
            <el-tab-pane
              label="优化记录"
              name="runs"
            >
              <OptimizationRunsTab
                ref="runsTabRef"
                :prompt-key="selectedKey"
                :detail="detail"
                :active-run="activeRun"
                :stopping-run="stoppingRun"
                :progress-percent="progressPercent"
                :deleting="deleting"
                @diff-revision="openDiff"
                @delete-revision="handleDelete"
                @copy="copyText"
                @stop-run="handleStopRun"
                @validate="validateVisible = true"
              />
            </el-tab-pane>

            <!-- Tab 3: 测试集管理 -->
            <el-tab-pane
              label="测试集管理"
              name="samples"
            >
              <TestSamplesTab
                ref="samplesTabRef"
                :prompt-key="selectedKey"
                :variables="detail.variables || []"
              />
            </el-tab-pane>
          </el-tabs>

          <!-- 底部操作栏（始终可见） -->
          <div class="detail-footer">
            <span class="baseline-label">
              基线：{{ baselineLabel }}
            </span>
            <AppButton
              v-if="detail?.optimizable"
              variant="accent"
              @click="openOptimizeModal"
            >
              新建优化任务
            </AppButton>
          </div>
        </template>
      </section>
    </div>

    <!-- ==================== 试渲染弹窗 ==================== -->
    <AppModal
      v-model:visible="renderVisible"
      title="试渲染"
      width="720px"
      height="70vh"
    >
      <div class="render-modal">
        <div class="render-vars">
          <div class="render-vars-head">
            <span class="section-title-inline">变量</span>
            <AppButton
              size="small"
              @click="fillSamples"
            >
              一键填充示例值
            </AppButton>
          </div>
          <div class="render-vars-list">
            <div
              v-for="v in detail?.variables || []"
              :key="v.name"
              class="render-var-item"
            >
              <label
                class="render-var-label"
                :title="variableTitle(v)"
              >{{ v.name }}</label>
              <el-input
                v-model="renderVars[v.name]"
                size="small"
                :placeholder="v.label"
              />
            </div>
            <p
              v-if="!(detail?.variables || []).length"
              class="render-var-empty"
            >
              该提示词无占位符，可直接渲染。
            </p>
          </div>
        </div>
        <div class="render-result">
          <div class="render-result-head">
            <span class="section-title-inline">渲染结果</span>
            <span
              v-if="renderResult?.unmatched_variables?.length"
              class="render-unmatched"
            >
              未匹配：{{ renderResult.unmatched_variables.join('、') }}
            </span>
          </div>
          <div class="render-result-body">
            <p
              v-if="!renderResult"
              class="render-placeholder"
            >
              点击「渲染」查看结果
            </p>
            <template v-else>
              <div class="render-block">
                <div class="render-block-head">
                  System Prompt
                </div>
                <pre class="prompt-pre">{{ renderResult.system_prompt || '（空）' }}</pre>
              </div>
              <div
                v-if="renderResult.system_prompt_suffix"
                class="render-block"
              >
                <div class="render-block-head">
                  固定段（协议 + 题材 + 上下文，不参与优化）
                </div>
                <pre class="prompt-pre">{{ renderResult.system_prompt_suffix }}</pre>
              </div>
              <div class="render-block">
                <div class="render-block-head">
                  User Prompt
                </div>
                <pre class="prompt-pre">{{ renderResult.user_prompt_template || '（空）' }}</pre>
              </div>
            </template>
          </div>
        </div>
      </div>
      <template #footer>
        <div class="modal-footer-content">
          <div class="footer-right">
            <AppButton @click="renderVisible = false">
              关闭
            </AppButton>
            <AppButton
              variant="accent"
              :loading="rendering"
              :disabled="rendering"
              @click="handleRender"
            >
              渲染
            </AppButton>
          </div>
        </div>
      </template>
    </AppModal>

    <!-- ==================== 版本对比弹窗 ==================== -->
    <AppModal
      v-model:visible="diffVisible"
      title="版本对比"
      width="1040px"
      height="72vh"
    >
      <div class="diff-modal">
        <div class="diff-selectors">
          <div class="diff-selector">
            <span class="diff-selector-label">旧版本</span>
            <el-select
              v-model="diffLeftId"
              size="small"
              class="diff-select"
              @change="loadDiffSides"
            >
              <el-option
                v-for="row in diffOptions"
                :key="row.id"
                :label="revisionLabel(row)"
                :value="row.id"
              />
            </el-select>
          </div>
          <el-icon class="diff-arrow">
            <Right />
          </el-icon>
          <div class="diff-selector">
            <span class="diff-selector-label">新版本</span>
            <el-select
              v-model="diffRightId"
              size="small"
              class="diff-select"
              @change="loadDiffSides"
            >
              <el-option
                v-for="row in diffOptions"
                :key="row.id"
                :label="revisionLabel(row)"
                :value="row.id"
              />
            </el-select>
          </div>
        </div>
        <div
          v-loading="diffLoading"
          class="diff-content"
        >
          <MarkdownRenderer
            v-if="diffLeft && diffRight"
            :content="revisionText(diffRight)"
            :baseline="revisionText(diffLeft)"
            highlight-new
            show-removed
            show-diff-background
          />
          <p
            v-else
            class="render-placeholder"
          >
            选择两个版本后查看差异
          </p>
        </div>
      </div>
    </AppModal>

    <!-- ==================== 验证对比弹窗 ==================== -->
    <ValidateCompareModal
      v-model:visible="validateVisible"
      :run="activeRun"
    />

    <!-- ==================== 优化配置弹窗 ==================== -->
    <AppModal
      v-model:visible="optimizeVisible"
      :title="detail ? `提示词优化任务：${detail.name} (${detail.key})` : '优化配置'"
      width="640px"
      height="72vh"
    >
      <div
        v-if="detail"
        class="optimize-form"
      >
        <!-- 基线选择 -->
        <section class="form-section">
          <div class="form-section-title">
            基线选择
          </div>
          <el-select
            v-model="optimizeForm.baseline_type"
            class="baseline-select"
          >
            <el-option
              value="code"
              label="代码版本（当前默认）"
            />
            <el-option
              v-for="rev in baselineOptions"
              :key="rev.id"
              :value="rev.id"
              :label="`存档 v${rev.version}` + (rev.score != null ? ` — ${rev.score.toFixed(2)}分` : '')"
            />
          </el-select>
        </section>

        <!-- 优化参数 -->
        <section class="form-section">
          <div class="form-section-title">
            优化参数
          </div>
          <div class="optimize-grid">
            <div class="optimize-field">
              <label>样本数量</label>
              <el-select
                v-model="optimizeForm.sample_count"
                size="small"
              >
                <el-option
                  :value="3"
                  label="3"
                />
                <el-option
                  :value="5"
                  label="5"
                />
                <el-option
                  :value="7"
                  label="7"
                />
              </el-select>
            </div>
            <div class="optimize-field">
              <label>最大轮次</label>
              <el-select
                v-model="optimizeForm.max_rounds"
                size="small"
              >
                <el-option
                  :value="5"
                  label="5"
                />
                <el-option
                  :value="10"
                  label="10"
                />
                <el-option
                  :value="15"
                  label="15"
                />
              </el-select>
            </div>
            <div class="optimize-field">
              <label>早停轮次</label>
              <el-select
                v-model="optimizeForm.early_stop_rounds"
                size="small"
              >
                <el-option
                  :value="2"
                  label="2"
                />
                <el-option
                  :value="3"
                  label="3"
                />
                <el-option
                  :value="5"
                  label="5"
                />
              </el-select>
            </div>
          </div>
        </section>

        <!-- LLM 配置（提示词生成 + 提示词选优 + 提示词评估） -->
        <section class="form-section">
          <div class="form-section-title">
            LLM 配置
          </div>

          <!-- 提示词生成 -->
          <div class="llm-row">
            <span class="llm-row-label">提示词生成</span>
            <el-select
              v-model="optimizeForm.variant_llm_config_id"
              size="small"
              placeholder="默认"
              clearable
              class="llm-row-select"
            >
              <el-option
                v-for="cfg in llmConfigs"
                :key="cfg.id"
                :value="cfg.id"
                :label="cfg.name || `${cfg.provider} / ${cfg.model_name}`"
              />
            </el-select>
            <span class="llm-row-hint">生成 3 个候选提示词</span>
          </div>

          <!-- 提示词选优 -->
          <div class="llm-row">
            <span class="llm-row-label">提示词选优</span>
            <el-select
              v-model="optimizeForm.judge_llm_config_id"
              size="small"
              placeholder="默认（用第一个评估）"
              clearable
              class="llm-row-select"
            >
              <el-option
                v-for="cfg in llmConfigs"
                :key="cfg.id"
                :value="cfg.id"
                :label="cfg.name || `${cfg.provider} / ${cfg.model_name}`"
              />
            </el-select>
            <span class="llm-row-hint">不跑样本，选出最佳提示词</span>
          </div>

          <!-- 提示词评估 -->
          <div class="scoring-header">
            <span class="llm-row-label">提示词评估</span>
            <AppButton
              size="small"
              @click="addScoringConfig"
            >
              + 添加
            </AppButton>
            <span class="llm-row-hint">跑样本打分</span>
          </div>
          <div class="scoring-configs">
            <div
              v-for="(sc, idx) in optimizeForm.scoring_llm_configs"
              :key="idx"
              class="scoring-config-item"
            >
              <span class="scoring-index">{{ idx + 1 }}</span>
              <el-select
                v-model="sc.llm_config_id"
                size="small"
                placeholder="选择 LLM"
                class="scoring-select"
              >
                <el-option
                  v-for="cfg in llmConfigs"
                  :key="cfg.id"
                  :value="cfg.id"
                  :label="cfg.name || `${cfg.provider} / ${cfg.model_name}`"
                />
              </el-select>
              <el-input-number
                v-model="sc.temperature"
                size="small"
                :min="0"
                :max="2"
                :step="0.1"
                :precision="1"
                controls-position="right"
                class="scoring-temp"
              />
              <AppButton
                size="small"
                variant="danger"
                @click="removeScoringConfig(idx)"
              >
                移除
              </AppButton>
            </div>
          </div>
        </section>

        <!-- 优化方向 -->
        <section class="form-section">
          <div class="form-section-title">
            优化方向
            <span class="section-hint">（可选）</span>
          </div>
          <el-input
            v-model="optimizeForm.optimization_direction"
            type="textarea"
            :rows="2"
            placeholder="描述期望的优化目标，引导 LLM 优化方向，例如：提高内容连贯性和文学性，减少重复表达"
          />
        </section>
      </div>
      <template #footer>
        <div class="modal-footer-content">
          <div class="footer-right">
            <AppButton @click="optimizeVisible = false">
              取消
            </AppButton>
            <AppButton
              variant="ai"
              :loading="starting"
              :disabled="starting"
              @click="handleStartOptimize"
            >
              提交优化
            </AppButton>
          </div>
        </div>
      </template>
    </AppModal>
  </div>
</template>

<script setup>
import { computed, h, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { CaretBottom, InfoFilled, Right, Search } from '@element-plus/icons-vue'
import { ElInput } from 'element-plus'
import AppButton from '@/components/common/AppButton.vue'
import AppModal from '@/components/common/AppModal.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import MarkdownRenderer from '@/components/common/MarkdownRenderer.vue'
import OptimizationRunsTab from './OptimizationRunsTab.vue'
import TestSamplesTab from './TestSamplesTab.vue'
import ValidateCompareModal from './ValidateCompareModal.vue'
import { promptWorkspaceApi, promptRegistryApi, promptOptimizationApi } from '@/api/prompt'
import { useAiAction } from '@/composables/useAiAction'
import { useUiStore } from '@/stores/ui'
import { formatDate, formatTokenCount, formatCost } from '@/utils/format'
import { showConfirmModal } from '@/utils/modal'
import { showSuccess, showError, showWarning } from '@/utils/notify'

/** 「代码版本」虚拟版本 id（存档版本不受影响） */
const CODE_VERSION_ID = 0
const uiStore = useUiStore()

// 设置顶栏搜索
onMounted(() => {
  uiStore.setHeaderActions(h('div', { style: 'display:flex;align-items:center;gap:8px' }, [
    h(ElInput, {
      modelValue: keyword.value,
      'onUpdate:modelValue': (v) => { keyword.value = v },
      placeholder: '搜索名称或 key',
      clearable: true,
      size: 'small',
      style: 'width: 240px',
    }, {
      prefix: () => h(Search),
    }),
  ]))
})
onUnmounted(() => { uiStore.clearHeaderActions() })

// ==================== 列表 ====================

const prompts = ref([])
const keyword = ref('')
const onlyOptimized = ref(false)
const collapsed = reactive({})
const selectedKey = ref('')
const listLoading = ref(false)

/** 分组排序优先级 */
const GROUP_ORDER = ['project', 'worldview', 'outline', 'characters', 'volume', 'chapter', 'timeline', 'note']

const filteredPrompts = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  return prompts.value.filter((p) => {
    if (onlyOptimized.value && p.version_count === 0) return false
    if (kw && !p.name.toLowerCase().includes(kw) && !p.key.toLowerCase().includes(kw)) return false
    return true
  })
})

/** 按 app 分组，按预设顺序排序，默认全部折叠 */
const groupedPrompts = computed(() => {
  const map = new Map()
  for (const p of filteredPrompts.value) {
    if (!map.has(p.app)) {
      map.set(p.app, { app: p.app, name: p.group || p.app, items: [] })
    }
    map.get(p.app).items.push(p)
  }
  const groups = Array.from(map.values())
  groups.sort((a, b) => {
    const ai = GROUP_ORDER.indexOf(a.app)
    const bi = GROUP_ORDER.indexOf(b.app)
    return (ai === -1 ? 999 : ai) - (bi === -1 ? 999 : bi)
  })
  return groups
})

function toggleGroup(app) {
  const expanding = !!collapsed[app]
  // 手风琴模式：展开一个分组时，其余分组自动折叠
  prompts.value.forEach(p => { collapsed[p.app] = true })
  if (expanding) collapsed[app] = false
}

async function loadWorkspace() {
  listLoading.value = true
  try {
    const data = await promptWorkspaceApi.getWorkspace()
    prompts.value = data.prompts || []
  } catch {
    // 错误已由 request 层提示
  } finally {
    listLoading.value = false
  }
}

// ==================== 详情 ====================

const detail = ref(null)
const detailLoading = ref(false)
const activeTab = ref('code')
const codeInnerTab = ref('system')
const runsTabRef = ref(null)
const samplesTabRef = ref(null)

/** diff 弹窗中的版本选项：代码版本 + 所有存档 */
const diffOptions = computed(() => {
  if (!detail.value) return []
  const codeOpt = {
    id: CODE_VERSION_ID,
    version: 0,
    source: 'code',
    source_display: '代码版本',
    score: null,
    system_prompt: detail.value.code_system_prompt || '',
    user_prompt_template: detail.value.code_user_prompt_template || '',
  }
  return [codeOpt, ...(detail.value.revisions || [])]
})

/** 优化配置弹窗中的基线选项：仅存档版本 */
const baselineOptions = computed(() => {
  if (!detail.value) return []
  return (detail.value.revisions || []).filter(r => r.id != null)
})

/** 基线标签 */
const baselineLabel = computed(() => {
  return '代码版本'
})

function variableTitle(v) {
  const parts = [v.label]
  if (v.description) parts.push(v.description)
  return parts.filter(Boolean).join(' · ')
}

async function loadDetail(key) {
  if (!key) return
  detailLoading.value = true
  try {
    const data = await promptRegistryApi.getPrompt(key)
    detail.value = data
    // 加载该提示词的最新优化运行记录
    await loadLatestRun(key)
  } catch {
    // 错误已由 request 层提示
  } finally {
    detailLoading.value = false
  }
}

async function loadLatestRun(promptKey) {
  try {
    const sceneKey = promptKey.replace(/\./g, '_')
    const runsData = await promptOptimizationApi.listRuns({ scene: sceneKey })
    const runs = runsData.runs || runsData || []
    // 找到最新的 running 或 completed 的 run
    const latest = runs.find(r => r.status === 'running' || r.status === 'completed')
    if (latest) {
      activeRun.value = {
        run_id: latest.run_id,
        current_round: latest.current_round || 0,
        max_rounds: latest.max_rounds || 10,
        best_score: latest.best_score,
        best_round: latest.best_round,
        token_usage: latest.token_usage || null,
        status: latest.status,
      }
      // 如果还在运行，启动轮询
      if (latest.status === 'running') {
        startPolling(latest.run_id)
      }
    } else {
      activeRun.value = null
    }
  } catch {
    activeRun.value = null
  }
}

function selectPrompt(key) {
  if (key === selectedKey.value) return
  selectedKey.value = key
  activeTab.value = 'code'
  codeInnerTab.value = 'system'
  loadDetail(key)
}

function handleTabChange(tabName) {
  if (tabName === 'runs') runsTabRef.value?.loadRuns({ autoSelect: true })
  if (tabName === 'samples') samplesTabRef.value?.loadSamples()
}

async function refreshAll() {
  await Promise.all([loadWorkspace(), loadDetail(selectedKey.value)])
  // 优化记录 Tab：列表与右栏详情一起刷新，避免结束后右栏仍停留在旧轮次
  if (activeTab.value === 'runs') runsTabRef.value?.refresh()
  if (activeTab.value === 'samples') samplesTabRef.value?.loadSamples()
}

// ==================== 复制 ====================

async function copyText(text, label) {
  if (!text) {
    showWarning(`${label} 为空`)
    return
  }
  try {
    await navigator.clipboard.writeText(text)
    showSuccess(`已复制 ${label}`)
  } catch {
    showError('复制失败')
  }
}

// ==================== 删除存档 ====================

const { loading: deleting, wrapAction: wrapDelete } = useAiAction()

const doDelete = wrapDelete(async (row) => {
  try {
    await promptRegistryApi.deleteRevision(row.id)
    showSuccess(`已删除 v${row.version}`)
    await refreshAll()
  } catch {
    // 错误已由 request 层提示
  }
})

function handleDelete(row) {
  showConfirmModal({
    title: '删除存档版本',
    message: `确定要删除 v${row.version} 吗？删除后该版本不再出现在版本列表中。`,
    confirmText: '删除',
    danger: true,
    onConfirm: async (close) => {
      close()
      await doDelete(row)
    },
  })
}

// ==================== 试渲染 ====================

const renderVisible = ref(false)
const renderVars = ref({})
const renderResult = ref(null)
const rendering = ref(false)

function openRenderModal() {
  const vars = {}
  ;(detail.value?.variables || []).forEach((v) => {
    vars[v.name] = ''
  })
  renderVars.value = vars
  renderResult.value = null
  renderVisible.value = true
}

function fillSamples() {
  const vars = {}
  ;(detail.value?.variables || []).forEach((v) => {
    vars[v.name] = v.sample || ''
  })
  renderVars.value = vars
}

async function handleRender() {
  rendering.value = true
  try {
    renderResult.value = await promptRegistryApi.renderPreview(detail.value.key, {
      system_prompt: detail.value.code_system_prompt || '',
      user_prompt_template: detail.value.code_user_prompt_template || '',
      variables: renderVars.value,
    })
    const unmatched = renderResult.value.unmatched_variables || []
    if (unmatched.length) {
      showWarning(`有 ${unmatched.length} 个变量未填值，占位符将原样保留`)
    }
  } catch {
    // 错误已由 request 层提示
  } finally {
    rendering.value = false
  }
}

// ==================== 版本对比 ====================

const diffVisible = ref(false)
const diffLeftId = ref(CODE_VERSION_ID)
const diffRightId = ref(CODE_VERSION_ID)
const diffLeft = ref(null)
const diffRight = ref(null)
const diffLoading = ref(false)

function revisionLabel(row) {
  const score = row.score != null ? ` · ${row.score.toFixed(2)}` : ''
  return `v${row.version} · ${row.source === 'code' ? '代码版本' : row.source === 'optimization' ? '优化' : '手动'}${score}`
}

function revisionText(revision) {
  if (!revision) return ''
  return `# System Prompt\n${revision.system_prompt || '（空）'}\n\n# User Prompt 模板\n${revision.user_prompt_template || '（空）'}`
}

/** 代码版本的对比快照 */
function codeRevision() {
  return {
    id: CODE_VERSION_ID,
    version: 0,
    source: 'code',
    source_display: '代码版本',
    score: null,
    system_prompt: detail.value?.code_system_prompt || '',
    user_prompt_template: detail.value?.code_user_prompt_template || '',
  }
}

async function fetchRevisionSide(id) {
  if (id === CODE_VERSION_ID) return codeRevision()
  // 优先从缓存取
  if (revisionCache[id]) return revisionCache[id]
  const data = await promptRegistryApi.getRevision(id)
  revisionCache[id] = data.revision
  return data.revision
}

function openDiff(row) {
  diffLeftId.value = CODE_VERSION_ID
  diffRightId.value = row.id
  diffVisible.value = true
  loadDiffSides()
}

async function loadDiffSides() {
  diffLoading.value = true
  try {
    const [left, right] = await Promise.all([
      fetchRevisionSide(diffLeftId.value),
      fetchRevisionSide(diffRightId.value),
    ])
    diffLeft.value = left
    diffRight.value = right
  } catch {
    // 错误已由 request 层提示
  } finally {
    diffLoading.value = false
  }
}

// ==================== 优化配置 ====================

const optimizeVisible = ref(false)
const validateVisible = ref(false)
const starting = ref(false)
const optimizeForm = reactive({
  baseline_type: 'code', // 'code' | revisionId
  sample_count: 5,
  max_rounds: 10,
  early_stop_rounds: 3,
  variant_llm_config_id: null, // 提示词生成使用的 LLM 配置
  judge_llm_config_id: null, // 提示词选优使用的 LLM 配置
  optimization_direction: '', // 优化方向描述
  scoring_llm_configs: [], // D-17: 提示词评估配置列表
})

const llmConfigs = ref([])

function addScoringConfig() {
  optimizeForm.scoring_llm_configs.push({ llm_config_id: null, temperature: 0.7 })
}

function removeScoringConfig(idx) {
  optimizeForm.scoring_llm_configs.splice(idx, 1)
}

async function loadLlmConfigs() {
  try {
    const { llmConfigApi } = await import('@/api/llmConfig')
    const resp = await llmConfigApi.getAll()
    llmConfigs.value = resp.configs || []
  } catch {
    // 忽略
  }
}

async function openOptimizeModal() {
  optimizeForm.baseline_type = 'code'
  optimizeForm.sample_count = 5
  optimizeForm.max_rounds = 10
  optimizeForm.early_stop_rounds = 3
  optimizeForm.variant_llm_config_id = null
  optimizeForm.judge_llm_config_id = null
  optimizeForm.optimization_direction = ''
  optimizeForm.scoring_llm_configs = []
  await loadLlmConfigs()
  // 自动选择默认 LLM（提示词生成 + 提示词选优）
  const defaultCfg = llmConfigs.value.find(c => c.is_default)
  if (defaultCfg) {
    optimizeForm.variant_llm_config_id = defaultCfg.id
    optimizeForm.judge_llm_config_id = defaultCfg.id
  }
  // 自动填充提示词评估：优先选默认配置，再依次选其余配置，最多5个
  const judges = []
  const sorted = [...llmConfigs.value].sort((a, b) => (b.is_default ? 1 : 0) - (a.is_default ? 1 : 0))
  for (const cfg of sorted) {
    if (judges.length >= 5) break
    judges.push({ llm_config_id: cfg.id, temperature: 0.7 })
  }
  optimizeForm.scoring_llm_configs = judges
  optimizeVisible.value = true
}

async function handleStartOptimize() {
  starting.value = true
  try {
    // 过滤掉未选择 LLM 的评估配置
    const validScoringConfigs = optimizeForm.scoring_llm_configs.filter(
      sc => sc.llm_config_id != null,
    )
    const payload = {
      scene: detail.value.key.replace(/\./g, '_'),
      baseline_revision_id: optimizeForm.baseline_type === 'code' ? null : optimizeForm.baseline_type,
      sample_count: optimizeForm.sample_count,
      max_rounds: optimizeForm.max_rounds,
      early_stop_rounds: optimizeForm.early_stop_rounds,
      variant_llm_config_id: optimizeForm.variant_llm_config_id || undefined,
      judge_llm_config_id: optimizeForm.judge_llm_config_id || undefined,
      optimization_direction: optimizeForm.optimization_direction || undefined,
      scoring_llm_configs: validScoringConfigs.length > 0 ? validScoringConfigs : undefined,
    }
    const data = await promptOptimizationApi.start(payload)
    optimizeVisible.value = false
    showSuccess('优化任务已提交')
    // 设置活跃 run，开始轮询
    activeRun.value = {
      run_id: data.run_id,
      current_round: 0,
      max_rounds: optimizeForm.max_rounds,
      best_score: null,
      best_round: null,
      token_usage: null,
      status: 'running',
    }
    startPolling(data.run_id)
  } catch {
    // 错误已由 request 层提示
  } finally {
    starting.value = false
  }
}

// ==================== 优化进度 ====================

const activeRun = ref(null)
const stoppingRun = ref(false)
let pollTimer = null

/**
 * 轮询间隔。
 * DRF 的 `UserRateThrottle` 为 60 次/分钟/用户（全局默认），
 * 若每次轮询都回刷「运行列表 + 运行详情」，单页就会打满整个配额，
 * 导致同页其他接口 429。故放宽到 5 秒 + 变化检测，只在数据真正更新时才回刷。
 */
const POLL_INTERVAL_MS = 5000

const progressPercent = computed(() => {
  if (!activeRun.value) return 0
  const current = activeRun.value.current_round || 0
  const max = activeRun.value.max_rounds || 1
  return Math.min(Math.round((current / max) * 100), 100)
})

async function handleStopRun() {
  if (!activeRun.value) return
  stoppingRun.value = true
  try {
    await promptOptimizationApi.stop(activeRun.value.run_id)
    showSuccess('已请求停止，将在当前轮结束后生效')
  } catch {
    // 错误已由 request 层提示
  } finally {
    stoppingRun.value = false
  }
}

function startPolling(runId) {
  stopPolling()
  // 上一次已回刷列表/详情的快照，仅在轮次 / 分数 / 状态变化时才追加请求
  let lastSnapshot = ''
  pollTimer = setInterval(async () => {
    try {
      // 后台轮询失败（如偶发 429）不弹提示，等下一次 tick 自行恢复
      const data = await promptOptimizationApi.getStatus(runId, { showError: false })
      if (activeRun.value?.run_id === runId) {
        activeRun.value = {
          run_id: runId,
          current_round: data.current_round || 0,
          max_rounds: data.max_rounds || 0,
          best_score: data.best_score,
          best_round: data.best_round,
          token_usage: data.token_usage,
          status: data.status,
          current_step: data.current_step || null,
        }
        // 仅在真正产生新数据时回刷优化记录 Tab 的列表与右栏详情（静默，不闪 loading）
        // 轮内步骤变化只更新 activeRun.current_step（响应式），不触发额外请求
        const snapshot = `${data.current_round}|${data.best_score}|${data.status}`
        if (snapshot !== lastSnapshot) {
          lastSnapshot = snapshot
          runsTabRef.value?.refresh()
        }
        if (data.status !== 'running') {
          stopPolling()
          // 优化结束，刷新存档列表
          if (data.status === 'completed') {
            showSuccess('优化已完成')
          }
          activeRun.value = null
          await refreshAll()
        }
      }
    } catch {
      // 轮询出错，静默处理
    }
  }, POLL_INTERVAL_MS)
}

function stopPolling() {
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

// ==================== 初始化 ====================

onMounted(async () => {
  await loadWorkspace()
  // 默认折叠所有分组，且不预选提示词（右栏显示空状态，等用户主动选择）
  const apps = new Set(prompts.value.map(p => p.app))
  apps.forEach(app => { collapsed[app] = true })
})

onUnmounted(() => {
  stopPolling()
})
</script>

<style lang="scss" scoped>
.prompt-workspace-view {
  width: 100%;
  height: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 12px;
  overflow: hidden;
}

.filter-toggle {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-left: auto;
  cursor: pointer;
}

.filter-label {
  font-size: 12px;
  color: var(--text-muted);
  white-space: nowrap;
}

.workspace-body {
  flex: 1;
  min-height: 0;
  display: flex;
  gap: 12px;
  overflow: hidden;
  padding: 0 4px;
}

/* ==================== 通用面板 ==================== */
.panel-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 600;
  color: var(--text-secondary);
  flex-shrink: 0;
}

.panel-count {
  font-size: 11px;
  font-weight: 400;
  color: var(--text-muted);
}

.section-title-inline {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-secondary);
}

.section-count {
  font-size: 11px;
  font-weight: 400;
  color: var(--text-muted);
}

/* ==================== 左：列表 ==================== */
.list-panel {
  width: 300px;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  padding: 14px 12px;
  min-height: 0;
}

.list-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  margin-top: 10px;
  padding-right: 4px;

}

.prompt-group + .prompt-group {
  margin-top: 8px;
}

.group-header {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 4px;
  font-size: 12px;
  font-weight: 600;
  color: var(--text-secondary);
  cursor: pointer;
  user-select: none;

  &:hover {
    color: var(--text-primary);
  }
}

.group-caret {
  font-size: 12px;
  transition: transform var(--transition-fast);

  &.collapsed {
    transform: rotate(-90deg);
  }
}

.group-count {
  margin-left: auto;
  font-weight: 400;
  color: var(--text-muted);
}

.group-items {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.prompt-item {
  padding: 6px 10px;
  border-left: 2px solid transparent;
  border-radius: var(--radius-xs);
  cursor: pointer;
  transition: all var(--transition-fast);

  &:hover {
    background: var(--overlay-weak);
  }

  &.active {
    border-left-color: var(--primary);
    background: var(--surface-dark);
  }
}

.item-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  min-width: 0;
}

.item-name {
  font-size: 13px;
  color: var(--text-primary);
  flex: 1;
  min-width: 0;
}

.item-score {
  font-size: 11px;
  font-weight: 600;
  color: var(--primary);
  flex-shrink: 0;
  margin-left: 8px;
  padding: 1px 5px;
  border-radius: var(--radius-xs);
  background: rgba(129, 140, 248, 0.12);
}

.item-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  margin-top: 2px;
}

.item-key {
  font-family: monospace;
  font-size: 11px;
  color: var(--text-muted);
  flex: 1;
  min-width: 0;
}

.item-opt-count {
  font-size: 10px;
  color: var(--text-muted);
  flex-shrink: 0;
  white-space: nowrap;
}

/* ==================== 右：详情 ==================== */
.detail-panel {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  padding: 14px;
  gap: 10px;
  overflow: hidden;
}

.detail-header {
  flex-shrink: 0;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--glass-border);
}

.detail-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.detail-render-btn {
  margin-left: auto;
}

.detail-name {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary);
}

.detail-key {
  font-family: monospace;
  font-size: 12px;
  color: var(--text-muted);
}

.adopt-tip {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 8px;
  padding: 6px 10px;
  border-radius: var(--radius-xs);
  background: rgba(129, 140, 248, 0.10);
  border: 1px solid rgba(129, 140, 248, 0.35);
  color: var(--primary);
  font-size: 12px;
}

/* ---------- 代码版本区 ---------- */
.code-version-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
  height: 100%;
  min-height: 0;
}

.code-inner-tabs {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.code-inner-el-tabs {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;

  :deep(.el-tabs__header) {
    margin: 0;
    flex-shrink: 0;
  }

  :deep(.el-tabs__nav-wrap) {
    &::after {
      height: 1px;
      background: var(--glass-border);
    }
  }

  :deep(.el-tabs__item) {
    color: var(--text-muted);
    font-size: 12px;
    height: 32px;
    line-height: 32px;

    &.is-active {
      color: var(--primary);
      font-weight: 600;
    }

    &:hover {
      color: var(--text-primary);
    }
  }

  :deep(.el-tabs__active-bar) {
    background: var(--primary);
  }

  :deep(.el-tabs__content) {
    flex: 1;
    min-height: 0;
    overflow: hidden;
  }

  :deep(.el-tab-pane) {
    height: 100%;
    min-height: 0;
  }
}

.prompt-editor-field {
  position: relative;
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
}

.copy-float-btn {
  position: absolute;
  top: 6px;
  right: 6px;
  z-index: 1;
  opacity: 0.7;
  transition: opacity var(--transition-fast);

  &:hover {
    opacity: 1;
  }
}

.hint-float {
  position: absolute;
  top: 8px;
  left: 10px;
  font-size: 11px;
  color: var(--text-muted);
  pointer-events: none;
  z-index: 1;
}

.var-tags {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  flex-shrink: 0;
  padding: 8px 12px;
  background: var(--overlay-faint);
  border: 1px solid var(--glass-border);
  border-radius: var(--radius-sm);
}

.var-tags-label {
  font-size: 12px;
  color: var(--text-muted);
}

.var-tags-empty {
  font-size: 12px;
  color: var(--text-muted);
}

.var-tag {
  cursor: default;
}

.code-fields {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.editor-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.field-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.field-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-secondary);
}

.field-hint {
  font-size: 11px;
  color: var(--text-muted);
  font-weight: 400;
}

.prompt-pre {
  margin: 0;
  padding: 10px;
  min-height: 80px;
  max-height: 240px;
  overflow-y: auto;
  background: rgba(0, 0, 0, 0.25);
  border: 1px solid var(--glass-border);
  border-radius: var(--radius-xs);
  font-family: monospace;
  font-size: 12px;
  line-height: 1.6;
  color: var(--text-secondary);
  white-space: pre-wrap;
  word-break: break-word;

}

.prompt-pre-fill {
  flex: 1;
  min-height: 0;
  max-height: none;
  overflow-y: auto;
}

/* ---------- 优化存档列表 ---------- */
.revision-section {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.sort-group {
  display: flex;
  gap: 4px;
  margin-left: auto;
}

.sort-btn {
  padding: 3px 8px;
  border: 1px solid transparent;
  background: transparent;
  color: var(--text-muted);
  font-size: 11px;
  border-radius: var(--radius-xs);
  cursor: pointer;
  transition: all var(--transition-fast);

  &:hover {
    color: var(--primary);
    background: rgba(99, 102, 241, 0.08);
  }

  &.active {
    color: var(--primary);
    background: rgba(99, 102, 241, 0.12);
    border-color: rgba(129, 140, 248, 0.35);
    font-weight: 600;
  }
}

.revision-scroll {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  margin-top: 10px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding-right: 4px;

}

.revision-item {
  border: 1px solid var(--glass-border);
  border-radius: var(--radius-xs);
  background: var(--overlay-subtle);
  transition: all var(--transition-fast);

  &.expanded {
    border-color: rgba(129, 140, 248, 0.35);
    background: rgba(99, 102, 241, 0.06);
  }
}

.revision-row {
  padding: 8px 10px;
  cursor: pointer;
}

.revision-top {
  display: flex;
  align-items: center;
  gap: 6px;
}

.revision-number {
  font-family: monospace;
  font-size: 12px;
  font-weight: 600;
  color: var(--primary);
}

.revision-score {
  margin-left: auto;
  font-size: 12px;
  font-weight: 600;
  color: var(--text-secondary);
}

.revision-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 4px;
  font-size: 11px;
  color: var(--text-muted);
  min-width: 0;
}

.revision-note {
  flex: 1;
}

.revision-actions {
  display: flex;
  gap: 6px;
  margin-top: 6px;
}

.revision-detail {
  padding: 10px 10px 12px;
  border-top: 1px solid var(--glass-border);
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.revision-detail-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.revision-detail-meta {
  display: flex;
  align-items: center;
  gap: 12px;
  font-size: 11px;
  color: var(--text-muted);
}

/* ---------- 底部操作栏 ---------- */
.detail-footer {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding-top: 10px;
  border-top: 1px solid var(--glass-border);
}

.baseline-label {
  font-size: 12px;
  color: var(--text-muted);
}

.footer-right {
  display: flex;
  align-items: center;
  gap: 8px;
}

/* ==================== Tab 样式 ==================== */
.detail-tabs {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  overflow: hidden;

  :deep(.el-tabs__header) {
    margin: 0;
    flex-shrink: 0;
  }

  :deep(.el-tabs__nav-wrap) {
    &::after {
      height: 1px;
      background: var(--glass-border);
    }
  }

  :deep(.el-tabs__item) {
    color: var(--text-muted);
    font-size: 13px;
    height: 36px;
    line-height: 36px;

    &.is-active {
      color: var(--primary);
      font-weight: 600;
    }

    &:hover {
      color: var(--text-primary);
    }
  }

  :deep(.el-tabs__active-bar) {
    background: var(--primary);
  }

  :deep(.el-tabs__content) {
    flex: 1;
    min-height: 0;
    overflow: hidden;
  }

  :deep(.el-tab-pane) {
    height: 100%;
    min-height: 0;
    overflow-y: auto;
    padding-right: 4px;

  }
}

/* ==================== 试渲染弹窗 ==================== */
.render-modal {
  display: flex;
  gap: 16px;
  height: 100%;
  min-height: 0;
}

.render-vars {
  width: 300px;
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.render-vars-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-shrink: 0;
}

.render-vars-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  margin-top: 8px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-right: 4px;
}

.render-var-item {
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.render-var-label {
  font-family: monospace;
  font-size: 11px;
  color: var(--text-muted);
}

.render-var-empty {
  font-size: 12px;
  color: var(--text-muted);
  margin: 0;
}

.render-result {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.render-result-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-shrink: 0;
}

.render-unmatched {
  font-size: 11px;
  color: #fbbf24;
}

.render-result-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  margin-top: 8px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.render-placeholder {
  font-size: 12px;
  color: var(--text-muted);
  margin: 0;
}

.render-block-head {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-secondary);
  margin-bottom: 4px;
}

/* ==================== 版本对比弹窗 ==================== */
.diff-modal {
  display: flex;
  flex-direction: column;
  gap: 12px;
  height: 100%;
  min-height: 0;
}

.diff-selectors {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-shrink: 0;
}

.diff-selector {
  display: flex;
  align-items: center;
  gap: 8px;
}

.diff-selector-label {
  font-size: 12px;
  color: var(--text-muted);
  flex-shrink: 0;
}

.diff-select {
  width: 220px;
}

.diff-arrow {
  color: var(--text-muted);
}

.diff-content {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 12px;
  background: rgba(0, 0, 0, 0.18);
  border: 1px solid var(--glass-border);
  border-radius: var(--radius-sm);
}

/* ==================== 优化配置弹窗 ==================== */
.optimize-form {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.form-section {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.form-section-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-primary);
  padding-bottom: 6px;
  border-bottom: 1px solid var(--glass-border);

  &::before {
    content: '';
    display: inline-block;
    width: 3px;
    height: 13px;
    border-radius: 2px;
    background: var(--primary);
    margin-right: 8px;
    vertical-align: middle;
  }
}

.baseline-select {
  width: 100%;
}

.optimize-grid {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 12px 16px;
}

.optimize-field {
  display: flex;
  flex-direction: column;
  gap: 4px;

  label {
    font-size: 12px;
    font-weight: 500;
    color: var(--text-secondary);
  }

  .el-select {
    width: 100%;
  }
}

.section-hint {
  font-weight: 400;
  font-size: 11px;
  color: var(--text-muted);
}

/* ── LLM 配置 ────────────────────────────────── */

.llm-row {
  display: flex;
  align-items: center;
  gap: 10px;
}

.llm-row-label {
  font-size: 12px;
  font-weight: 500;
  color: var(--text-secondary);
  width: 72px;
  flex-shrink: 0;
}

.llm-row-select {
  flex: 1;
}

.llm-row-hint {
  font-size: 11px;
  color: var(--text-muted);
  width: 132px;
  flex-shrink: 0;
}

.scoring-header {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 6px;

  // 提示右对齐，与上方两行的提示列对齐
  .llm-row-hint {
    margin-left: auto;
  }
}

.scoring-configs {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.scoring-config-item {
  display: flex;
  align-items: center;
  gap: 6px;

  .scoring-index {
    font-size: 11px;
    font-weight: 600;
    color: var(--text-muted);
    width: 16px;
    text-align: center;
    flex-shrink: 0;
  }

  .scoring-select {
    flex: 1;
  }

  .scoring-temp {
    width: 90px;
  }
}
</style>
