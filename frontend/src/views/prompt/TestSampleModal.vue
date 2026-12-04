<!--
  TestSampleModal — 测试集管理弹窗

  管理指定提示词 key 的测试样例：列表展示、启用/禁用、编辑、删除、添加。

  Props:
    visible   Boolean  控制弹窗显示/隐藏（v-model:visible）
    key       String   提示词 key（如 'chapter.content_generate'）

  Events:
    updated   样例变更后触发，父组件刷新详情

  API: promptTestSampleApi（见 api/prompt.js）
-->
<template>
  <AppModal
    v-model:visible="modalVisible"
    title="测试集管理"
    width="700px"
    height="60vh"
    :close-on-click-modal="false"
  >
    <div
      v-loading="loading"
      class="test-sample-modal"
    >
      <!-- 统计信息 -->
      <div class="sample-stats">
        <span class="stats-text">
          活跃样例 <strong>{{ activeCount }}</strong> / {{ samples.length }}
          <span
            v-if="activeCount < 3"
            class="stats-warning"
          >
            （最少需要 3 个活跃样例）
          </span>
        </span>
        <AppButton
          size="small"
          variant="accent"
          @click="openAddForm"
        >
          <el-icon><Plus /></el-icon>
          添加样例
        </AppButton>
      </div>

      <!-- 样例列表 -->
      <div class="sample-list">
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
                {{ sample.label || '（无标题）' }}
              </div>
              <div class="sample-meta">
                <el-tag
                  size="small"
                  :type="sample.is_active ? 'success' : 'info'"
                  effect="plain"
                >
                  {{ sample.is_active ? '活跃' : '已淘汰' }}
                </el-tag>
                <span
                  v-if="getVariableKeys(sample).length"
                  class="sample-variables"
                >
                  变量：{{ getVariableKeys(sample).join('、') }}
                </span>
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

          <!-- 展开的变量预览 -->
          <div
            v-if="getVariableKeys(sample).length"
            class="sample-vars-preview"
          >
            <div
              v-for="vk in getVariableKeys(sample)"
              :key="vk"
              class="var-preview-item"
            >
              <span class="var-preview-key">{{ vk }}：</span>
              <span class="var-preview-value text-ellipsis">{{ sample.input_variables?.[vk] || '（空）' }}</span>
            </div>
          </div>
        </div>
      </div>

      <!-- 内联编辑表单 -->
      <div
        v-if="showForm"
        class="sample-form glass-panel"
      >
        <div class="form-title">
          {{ editingSample ? '编辑样例' : '新增样例' }}
        </div>
        <div class="form-field">
          <label class="form-label">标题</label>
          <el-input
            v-model="form.label"
            size="small"
            placeholder="样例标题（便于识别）"
          />
        </div>
        <div class="form-field">
          <label class="form-label">变量值</label>
          <div class="form-variables">
            <div
              v-for="v in promptVariables"
              :key="v.name"
              class="form-var-item"
            >
              <label
                class="form-var-label"
                :title="v.description || v.label"
              >{{ v.name }}</label>
              <el-input
                v-model="form.input_variables[v.name]"
                size="small"
                :placeholder="v.label || v.name"
                type="textarea"
                :autosize="{ minRows: 1, maxRows: 4 }"
              />
            </div>
            <p
              v-if="!promptVariables.length"
              class="form-var-empty"
            >
              该提示词无占位符变量
            </p>
          </div>
        </div>
        <div class="form-footer">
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
    </div>

    <template #footer>
      <div class="modal-footer-content">
        <div class="footer-right">
          <AppButton @click="modalVisible = false">
            关闭
          </AppButton>
        </div>
      </div>
    </template>
  </AppModal>
</template>

<script setup>
import { computed, ref, reactive, watch } from 'vue'
import { Plus } from '@element-plus/icons-vue'
import AppModal from '@/components/common/AppModal.vue'
import AppButton from '@/components/common/AppButton.vue'
import EmptyState from '@/components/common/EmptyState.vue'
import { promptTestSampleApi, promptRegistryApi } from '@/api/prompt'
import { showSuccess, showError } from '@/utils/notify'
import { showConfirmModal } from '@/utils/modal'

const props = defineProps({
  visible: { type: Boolean, default: false },
  key: { type: String, default: '' },
})

const emit = defineEmits(['update:visible', 'updated'])

// ==================== 弹窗控制 ====================

const modalVisible = computed({
  get: () => props.visible,
  set: (val) => emit('update:visible', val),
})

// ==================== 数据 ====================

const samples = ref([])
const loading = ref(false)
const saving = ref(false)
const promptVariables = ref([])

const activeCount = computed(() => samples.value.filter(s => s.is_active).length)

// ==================== 加载数据 ====================

async function loadSamples() {
  if (!props.key) return
  loading.value = true
  try {
    const [sampleData, promptData] = await Promise.all([
      promptTestSampleApi.list(props.key),
      promptRegistryApi.getPrompt(props.key),
    ])
    samples.value = sampleData.samples || sampleData.results || sampleData || []
    promptVariables.value = promptData.variables || []
  } catch {
    // 错误已由 request 层提示
  } finally {
    loading.value = false
  }
}

watch(() => props.visible, (val) => {
  if (val && props.key) {
    loadSamples()
    cancelForm()
  }
})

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
  // 初始化变量空值
  for (const v of promptVariables.value) {
    form.input_variables[v.name] = ''
  }
  showForm.value = true
}

function openEditForm(sample) {
  editingSample.value = sample
  form.label = sample.label || ''
  form.input_variables = { ...(sample.input_variables || {}) }
  // 确保所有变量都有值（包括新增的变量）
  for (const v of promptVariables.value) {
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
      await promptTestSampleApi.create(props.key, data)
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

function getVariableKeys(sample) {
  const vars = sample.input_variables
  if (!vars || typeof vars !== 'object') return []
  return Object.keys(vars).filter(k => vars[k] != null && vars[k] !== '')
}
</script>

<style lang="scss" scoped>
.test-sample-modal {
  display: flex;
  flex-direction: column;
  gap: 12px;
  height: 100%;
  min-height: 0;
}

/* ==================== 统计信息 ==================== */
.sample-stats {
  display: flex;
  align-items: center;
  justify-content: space-between;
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
  color: #fbbf24;
  font-size: 12px;
}

/* ==================== 样例列表 ==================== */
.sample-list {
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
}

.sample-meta {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 4px;
}

.sample-variables {
  font-size: 11px;
  color: var(--text-muted);
}

.sample-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.sample-vars-preview {
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px solid var(--glass-border);
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.var-preview-item {
  display: flex;
  align-items: baseline;
  gap: 4px;
  font-size: 12px;
  min-width: 0;
}

.var-preview-key {
  font-family: monospace;
  color: var(--text-muted);
  flex-shrink: 0;
}

.var-preview-value {
  color: var(--text-secondary);
  flex: 1;
  min-width: 0;
}

/* ==================== 编辑表单 ==================== */
.sample-form {
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px;
  border: 1px solid rgba(129, 140, 248, 0.35);
  background: rgba(99, 102, 241, 0.06);
  border-radius: var(--radius-sm);
}

.form-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-primary);
  padding-bottom: 6px;
  border-bottom: 1px solid var(--glass-border);
}

.form-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.form-label {
  font-size: 12px;
  font-weight: 500;
  color: var(--text-secondary);
}

.form-variables {
  display: flex;
  flex-direction: column;
  gap: 8px;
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

.form-footer {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding-top: 8px;
  border-top: 1px solid var(--glass-border);
}
</style>
