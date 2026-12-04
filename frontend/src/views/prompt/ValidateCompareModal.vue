<!--
  ValidateCompareModal — 验证对比弹窗

  对比旧提示词和新提示词在同一项目上的效果。
  后端验证 API 尚未实现，当前为前端 UI 占位。

  Props:
    visible  Boolean  控制弹窗显示/隐藏（v-model:visible）
    run      Object   当前优化任务的结果对象（包含 best_score 等）

  API:  projectApi（见 api/project.js）— 加载项目列表
-->
<template>
  <AppModal
    v-model:visible="modalVisible"
    title="验证对比"
    width="500px"
    :close-on-click-modal="false"
  >
    <div
      v-loading="loading"
      class="validate-compare"
    >
      <!-- 选择项目 -->
      <div class="section">
        <label class="section-label">选择项目</label>
        <el-select
          v-model="selectedProjectId"
          placeholder="请选择一个项目进行验证"
          class="project-select"
          filterable
        >
          <el-option
            v-for="p in projects"
            :key="p.id"
            :label="p.name"
            :value="p.id"
          />
        </el-select>
      </div>

      <!-- 得分对比区域 -->
      <div
        v-if="hasResult"
        class="compare-result glass-panel"
      >
        <div class="compare-header">
          对比结果
        </div>
        <div class="compare-scores">
          <div class="score-card old">
            <div class="score-label">
              旧提示词
            </div>
            <div class="score-value">
              {{ resultData.oldScore }}
            </div>
          </div>
          <div class="score-divider">
            <span class="score-vs">VS</span>
          </div>
          <div class="score-card new">
            <div class="score-label">
              新提示词
            </div>
            <div class="score-value">
              {{ resultData.newScore }}
            </div>
          </div>
        </div>
        <div
          class="compare-delta"
          :class="deltaClass"
        >
          {{ deltaText }}
        </div>
      </div>

      <!-- 占位结果区域 -->
      <div
        v-else
        class="compare-placeholder"
      >
        <div class="placeholder-icon">
          📊
        </div>
        <div class="placeholder-text">
          选择项目并点击「开始验证」查看对比结果
        </div>
      </div>
    </div>

    <template #footer>
      <div class="modal-footer-content">
        <div class="footer-right">
          <AppButton @click="modalVisible = false">
            关闭
          </AppButton>
          <AppButton
            variant="ai"
            :loading="validating"
            :disabled="!selectedProjectId || validating"
            @click="handleValidate"
          >
            开始验证
          </AppButton>
        </div>
      </div>
    </template>
  </AppModal>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import AppModal from '@/components/common/AppModal.vue'
import AppButton from '@/components/common/AppButton.vue'
import { projectApi } from '@/api/project'
import { showWarning } from '@/utils/notify'

const props = defineProps({
  visible: { type: Boolean, default: false },
  run: { type: Object, default: null },
})

const emit = defineEmits(['update:visible'])

// ==================== 弹窗控制 ====================

const modalVisible = computed({
  get: () => props.visible,
  set: (val) => emit('update:visible', val),
})

// ==================== 数据 ====================

const projects = ref([])
const selectedProjectId = ref(null)
const loading = ref(false)
const validating = ref(false)
const hasResult = ref(false)
const resultData = ref({ oldScore: 0, newScore: 0 })

// ==================== 计算属性 ====================

const delta = computed(() => {
  if (!hasResult.value) return 0
  return resultData.value.newScore - resultData.value.oldScore
})

const deltaClass = computed(() => {
  if (delta.value > 0) return 'positive'
  if (delta.value < 0) return 'negative'
  return 'neutral'
})

const deltaText = computed(() => {
  const d = delta.value
  if (d > 0) return `新提示词提升了 ${d.toFixed(2)} 分`
  if (d < 0) return `新提示词降低了 ${Math.abs(d).toFixed(2)} 分`
  return '两者得分相同'
})

// ==================== 加载项目 ====================

async function loadProjects() {
  loading.value = true
  try {
    const res = await projectApi.list()
    projects.value = res.results || res || []
  } catch {
    // 错误已由 request 层提示
  } finally {
    loading.value = false
  }
}

watch(() => props.visible, (val) => {
  if (val) {
    loadProjects()
    selectedProjectId.value = null
    hasResult.value = false
    resultData.value = { oldScore: 0, newScore: 0 }
  }
})

// ==================== 开始验证 ====================

function handleValidate() {
  if (!selectedProjectId.value) {
    showWarning('请先选择一个项目')
    return
  }
  // 后端验证 API 尚未实现，显示提示
  showWarning('功能开发中，敬请期待')
  validating.value = false
}
</script>

<style lang="scss" scoped>
.validate-compare {
  display: flex;
  flex-direction: column;
  gap: 16px;
  min-height: 120px;
}

.section {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.section-label {
  font-size: 13px;
  font-weight: 500;
  color: var(--text-secondary);
}

.project-select {
  width: 100%;
}

/* ==================== 对比结果 ==================== */
.compare-result {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px;
  border-radius: var(--radius-sm);
}

.compare-header {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-primary);
  padding-bottom: 8px;
  border-bottom: 1px solid var(--glass-border);
}

.compare-scores {
  display: flex;
  align-items: center;
  gap: 12px;
}

.score-card {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  padding: 12px 8px;
  border-radius: var(--radius-sm);
  background: var(--overlay-weak);
  border: 1px solid var(--glass-border);

  &.old {
    border-color: rgba(251, 191, 36, 0.3);
  }

  &.new {
    border-color: rgba(129, 140, 248, 0.3);
  }
}

.score-label {
  font-size: 12px;
  color: var(--text-muted);
}

.score-value {
  font-size: 22px;
  font-weight: 700;
  color: var(--text-primary);
  font-variant-numeric: tabular-nums;
}

.score-divider {
  display: flex;
  flex-direction: column;
  align-items: center;
}

.score-vs {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-muted);
  background: var(--overlay-soft);
  padding: 2px 8px;
  border-radius: 10px;
}

.compare-delta {
  text-align: center;
  font-size: 13px;
  font-weight: 500;
  padding-top: 4px;

  &.positive {
    color: #34d399;
  }

  &.negative {
    color: #f87171;
  }

  &.neutral {
    color: var(--text-muted);
  }
}

/* ==================== 占位区域 ==================== */
.compare-placeholder {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 32px 16px;
  border: 1px dashed var(--glass-border);
  border-radius: var(--radius-sm);
  background: var(--overlay-faint);
}

.placeholder-icon {
  font-size: 28px;
  line-height: 1;
}

.placeholder-text {
  font-size: 13px;
  color: var(--text-muted);
}
</style>
