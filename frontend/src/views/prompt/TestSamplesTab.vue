<!--
  TestSamplesTab — 测试集管理 Tab

  内联管理指定提示词 key 的测试样例：列表展示、启用/禁用、编辑、删除、添加。
  从 TestSampleModal 的弹窗形式改为 Tab 内联展示。

  Props:
    promptKey      String   提示词 key（如 'chapter.content_generate'）
    variables      Array    提示词变量定义（从 detail.variables 获取）

  Events:
    updated        样例变更后触发，父组件刷新详情
-->
<template>
  <div v-loading="loading" class="test-samples-tab">
    <!-- 统计信息 -->
    <div class="samples-stats">
      <span class="stats-text">
        活跃样例 <strong>{{ activeCount }}</strong> / {{ samples.length }}
      </span>
      <span
        v-if="activeCount < 3 && samples.length > 0"
        class="stats-warning"
      >
        最少需要 3 个活跃样例才能启动优化
      </span>
      <AppButton size="small" variant="accent" style="margin-left: auto;" @click="openAddForm">
        + 添加样例
      </AppButton>
    </div>

    <!-- 样例列表 -->
    <div class="samples-list">
      <EmptyState
        v-if="!samples.length && !loading"
        icon="Document"
        text="暂无测试样例，点击「添加样例」创建第一条"
      />
      <div
        v-for="sample in samples"
        :key="sample.id"
        class="sample-item"
        :class="{ inactive: !sample.is_active }"
      >
        <div class="sample-main">
          <div class="sample-info">
            <div class="sample-label">
              <el-tag
                size="small"
                :type="sample.is_active ? 'success' : 'info'"
                effect="plain"
                class="sample-status-tag"
              >
                {{ sample.is_active ? '活跃' : '已淘汰' }}
              </el-tag>
              {{ sample.label || '（无标题）' }}
            </div>
          </div>
          <div class="sample-actions">
            <el-switch
              :model-value="sample.is_active"
              size="small"
              @change="(val) => handleToggle(sample, val)"
            />
            <AppButton
              size="small"
              @click="openEditForm(sample)"
            >
              编辑
            </AppButton>
            <AppButton
              size="small"
              variant="danger"
              @click="handleDelete(sample)"
            >
              删除
            </AppButton>
          </div>
        </div>
      </div>
    </div>

    <!-- 编辑弹窗 -->
    <AppModal
      v-model:visible="showForm"
      :title="editingSample ? '编辑样例' : '新增样例'"
      width="720px"
      append-to-body
      @closed="editingSample = null"
    >
      <div class="form-fields">
        <div class="form-field">
          <label class="form-label">标题</label>
          <el-input
            v-model="form.label"
            placeholder="样例标题（便于识别）"
          />
        </div>
        <div class="form-field">
          <label class="form-label">变量值</label>
          <div class="form-variables">
            <!-- 变量完全由注册表声明驱动，不针对具体提示词做特判 -->
            <div
              v-for="v in variables"
              :key="v.name"
              class="form-var-item"
            >
              <label
                class="form-var-label"
                :title="v.description || v.label"
              >{{ v.name }}</label>
              <el-select
                v-if="v.name === 'genre_name'"
                v-model="form.input_variables[v.name]"
                placeholder="选择题材"
                filterable
                allow-create
              >
                <el-option
                  v-for="g in GENRE_OPTIONS"
                  :key="g.value"
                  :label="g.label"
                  :value="g.value"
                />
              </el-select>
              <el-input
                v-else
                v-model="form.input_variables[v.name]"
                :placeholder="v.label || v.name"
                type="textarea"
                :autosize="{ minRows: 1, maxRows: 20 }"
              />
            </div>
            <p
              v-if="!variables.length"
              class="form-var-empty"
            >
              该提示词无占位符变量
            </p>
          </div>
        </div>
      </div>
      <template #footer>
        <div class="form-footer-content">
          <div />
          <div class="footer-right">
            <AppButton
              size="small"
              @click="cancelForm"
            >
              取消
            </AppButton>
            <AppButton
              size="small"
              variant="accent"
              :loading="saving"
              :disabled="saving"
              @click="handleSave"
            >
              保存
            </AppButton>
          </div>
        </div>
      </template>
    </AppModal>
  </div>
</template>

<script setup>
import { computed, ref, reactive, watch } from 'vue'
import AppButton from '@/components/common/AppButton.vue'
import AppModal from '@/components/common/AppModal.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import { promptTestSampleApi } from '@/api/prompt'
import { showSuccess, showError } from '@/utils/notify'
import { showConfirmModal } from '@/utils/modal'

const props = defineProps({
  promptKey: { type: String, default: '' },
  variables: { type: Array, default: () => [] },
})

const emit = defineEmits(['updated'])

// ==================== 数据 ====================

const samples = ref([])
const loading = ref(false)
const saving = ref(false)

const activeCount = computed(() => samples.value.filter(s => s.is_active).length)

// ==================== 加载 ====================

async function loadSamples() {
  if (!props.promptKey) return
  loading.value = true
  try {
    const data = await promptTestSampleApi.list(props.promptKey)
    samples.value = data.samples || data.results || data || []
  } catch {
    samples.value = []
  } finally {
    loading.value = false
  }
}

watch(() => props.promptKey, (key) => {
  if (key) loadSamples()
}, { immediate: true })

// ==================== 表单 ====================

const showForm = ref(false)
const editingSample = ref(null)
const form = reactive({
  label: '',
  input_variables: {},
})

function openAddForm() {
  editingSample.value = null
  form.label = ''
  form.input_variables = {}
  for (const v of props.variables) {
    form.input_variables[v.name] = ''
  }
  showForm.value = true
}

function openEditForm(sample) {
  editingSample.value = sample
  form.label = sample.label || ''
  form.input_variables = { ...(sample.input_variables || {}) }
  for (const v of props.variables) {
    if (!(v.name in form.input_variables)) {
      form.input_variables[v.name] = ''
    }
  }
  showForm.value = true
}

function cancelForm() {
  showForm.value = false
  editingSample.value = null
}

async function handleSave() {
  if (!form.label.trim()) {
    showError('请输入样例标题')
    return
  }
  saving.value = true
  try {
    const data = {
      label: form.label.trim(),
      input_variables: { ...form.input_variables },
    }
    if (editingSample.value) {
      await promptTestSampleApi.update(editingSample.value.id, data)
      showSuccess('样例已更新')
    } else {
      await promptTestSampleApi.create(props.promptKey, data)
      showSuccess('样例已添加')
    }
    cancelForm()
    await loadSamples()
    emit('updated')
  } catch {
    // 错误已由 request 层提示
  } finally {
    saving.value = false
  }
}

// ==================== 操作 ====================

async function handleToggle(sample, isActive) {
  try {
    await promptTestSampleApi.toggle(sample.id, isActive)
    sample.is_active = isActive
    showSuccess(isActive ? '已启用' : '已禁用')
    emit('updated')
  } catch {
    // 错误已由 request 层提示
  }
}

function handleDelete(sample) {
  showConfirmModal({
    title: '删除测试样例',
    message: `确定要删除样例「${sample.label || '无标题'}」吗？删除后不可恢复。`,
    confirmText: '删除',
    danger: true,
    onConfirm: async (close) => {
      close()
      try {
        await promptTestSampleApi.delete(sample.id)
        showSuccess('样例已删除')
        await loadSamples()
        emit('updated')
      } catch {
        // 错误已由 request 层提示
      }
    },
  })
}

// ==================== 工具函数 ====================

const GENRE_OPTIONS = [
  { label: '玄幻/仙侠', value: '玄幻/仙侠' },
  { label: '武侠', value: '武侠' },
  { label: '西方奇幻', value: '西方奇幻' },
  { label: '科幻', value: '科幻' },
  { label: '历史/架空', value: '历史/架空' },
  { label: '都市', value: '都市' },
  { label: '末世/灾变', value: '末世/灾变' },
  { label: '通用', value: '通用' },
]

// ==================== 暴露给父组件 ====================

defineExpose({ loadSamples })
</script>

<style lang="scss" scoped>
.test-samples-tab {
  display: flex;
  flex-direction: column;
  gap: 12px;
  height: 100%;
  min-height: 0;
}

/* ==================== 统计信息 ==================== */
.samples-stats {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-shrink: 0;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--glass-border);
}

.stats-text {
  font-size: 13px;
  color: var(--text-secondary);

  strong {
    color: var(--primary);
    font-weight: 600;
  }
}

.stats-warning {
  font-size: 12px;
  color: #fbbf24;
}

/* ==================== 样例列表 ==================== */
.samples-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding-right: 4px;

}

.sample-item {
  border: 1px solid var(--glass-border);
  border-radius: var(--radius-sm);
  background: var(--overlay-subtle);
  padding: 10px 12px;
  transition: all var(--transition-fast);

  &:hover {
    background: var(--overlay-soft);
  }

  &.inactive {
    opacity: 0.6;
  }
}

.sample-main {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.sample-info {
  flex: 1;
  min-width: 0;
}

.sample-label {
  font-size: 13px;
  font-weight: 500;
  color: var(--text-primary);
  display: flex;
  align-items: center;
  gap: 6px;
}

.sample-status-tag {
  flex-shrink: 0;
}

.sample-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

/* ==================== 编辑弹窗 ==================== */
.form-fields {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.form-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.form-label {
  font-size: 12px;
  font-weight: 500;
  color: var(--text-secondary);
}

.form-variables {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.form-var-item {
  display: flex;
  align-items: flex-start;
  gap: 8px;
}

.form-var-label {
  font-family: monospace;
  font-size: 11px;
  color: var(--text-muted);
  min-width: 100px;
  padding-top: 6px;
  flex-shrink: 0;
}

.form-var-empty {
  font-size: 12px;
  color: var(--text-muted);
  margin: 0;
}

.form-footer-content {
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
}

.footer-right {
  display: flex;
  gap: 8px;
}
</style>
