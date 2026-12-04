<template>
  <div class="project-home-view">
    <section class="project-info-card glass-panel">
      <header class="info-header">
        <h3 class="info-heading">
          项目信息
        </h3>
        <div class="info-actions">
          <AppButton
            size="small"
            @click="openEdit"
          >
            编辑
          </AppButton>
        </div>
      </header>

      <div class="info-body">
        <h2 class="project-name">
          {{ project?.title || '未命名小说' }}
        </h2>
        <p class="project-desc">
          {{ project?.description || '暂无简介' }}
        </p>
      </div>
    </section>

    <AppModal
      v-model:visible="editVisible"
      title="编辑项目信息"
      width="560px"
      @cancel="handleCancel"
    >
      <div class="info-form">
        <div class="form-field">
          <label class="field-label">小说名</label>
          <div class="title-row">
            <el-input
              v-model="form.title"
              maxlength="100"
              placeholder="请输入小说名"
            />
            <AppButton
              size="small"
              variant="grey"
              :loading="loadingCandidates"
              @click="loadCandidates"
            >
              换一批灵感
            </AppButton>
          </div>
          <div
            v-if="candidates.length"
            class="chips-row"
          >
            <button
              v-for="(item, index) in candidates"
              :key="`${item}-${index}`"
              type="button"
              class="title-chip"
              @click="applyCandidate(item)"
            >
              {{ item }}
            </button>
          </div>
        </div>

        <div class="form-field">
          <label class="field-label">小说简介</label>
          <el-input
            v-model="form.description"
            type="textarea"
            :rows="4"
            maxlength="500"
            placeholder="请输入小说简介"
          />
        </div>

        <p
          v-if="optimizeNotice"
          class="optimize-notice"
        >
          {{ optimizeNotice }}
        </p>
      </div>

      <template #footer>
        <div class="modal-footer-content">
          <AppButton
            variant="ai"
            :loading="optimizing"
            @click="handleOptimize"
          >
            AI 优化
          </AppButton>
          <div class="footer-right">
            <AppButton @click="handleCancel">
              取消
            </AppButton>
            <AppButton
              variant="accent"
              :loading="saving"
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
import { inject, ref, reactive, computed } from 'vue'
import AppButton from '@/components/common/AppButton.vue'
import AppModal from '@/components/common/AppModal.vue'
import { projectApi } from '@/api/project'
import { useProjectStore } from '@/stores/project'
import { useProjectId } from '@/composables/useProjectId'
import { useAiAction } from '@/composables/useAiAction'
import { showSuccess, showError, showWarning } from '@/utils/notify'

const projectStore = useProjectStore()
const { projectId } = useProjectId()
const setPageHeader = inject('setPageHeader')

const project = computed(() => projectStore.currentProject)

const editVisible = ref(false)
const saving = ref(false)
const candidates = ref([])
const optimizeNotice = ref('')

// AI 优化 / 书名候选各自独立的 loading 与防重入
const { loading: optimizing, wrapAction: wrapOptimize } = useAiAction()
const { loading: loadingCandidates, wrapAction: wrapCandidates } = useAiAction()

const form = reactive({ title: '', description: '' })

function openEdit() {
  form.title = project.value?.title || ''
  form.description = project.value?.description || ''
  candidates.value = []
  optimizeNotice.value = ''
  editVisible.value = true
}

function handleCancel() {
  editVisible.value = false
  candidates.value = []
  optimizeNotice.value = ''
}

function applyCandidate(title) {
  form.title = title
}

async function handleSave() {
  const title = form.title.trim()
  if (!title) {
    showWarning('请输入小说名')
    return
  }
  saving.value = true
  try {
    await projectStore.updateProject(projectId.value, {
      title,
      description: form.description.trim(),
    })
    editVisible.value = false
    candidates.value = []
    optimizeNotice.value = ''
    showSuccess('项目信息已保存')
  } catch {
    // 统一提示（request.js 已弹出后端错误文案）
  } finally {
    saving.value = false
  }
}

// 同时优化书名与简介，结果只填入表单，需用户确认后保存
const handleOptimize = wrapOptimize(async () => {
  optimizeNotice.value = ''
  try {
    const data = await projectApi.optimizeDescription(projectId.value, {
      title: form.title.trim(),
      description: form.description.trim(),
    })
    if (!data.success) {
      showError(data.error || 'AI 优化失败')
      return
    }
    if (data.title) form.title = data.title
    if (data.description) form.description = data.description
    optimizeNotice.value = data.notice || ''
    showSuccess('AI 优化完成，请确认后保存')
  } catch {
    // 统一提示（request.js 已弹出后端错误文案）
  }
})

// 书名候选：有书名时基于当前书名改写，无书名时基于大纲发散
const loadCandidates = wrapCandidates(async () => {
  try {
    const data = await projectApi.titleCandidates(projectId.value, {
      title: form.title.trim(),
    })
    if (!data.success) {
      showError(data.message || '生成书名候选失败')
      return
    }
    candidates.value = data.titles || []
    if (data.notice) {
      showWarning(data.notice)
    } else if (!candidates.value.length) {
      showWarning('没有生成候选书名，请稍后重试')
    }
  } catch {
    // 统一提示（request.js 已弹出后端错误文案）
  }
})

// 标题区固定为「项目概览」，书名只由项目切换器承载（D-19）
setPageHeader('项目概览')
</script>

<style lang="scss" scoped>
.project-home-view { width: 100%; }

.project-info-card {
  padding: var(--space-lg);
  margin-bottom: var(--space-lg);
}

.info-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-md);
  margin-bottom: var(--space-md);
}

.info-heading {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary);
}

.info-actions {
  display: flex;
  gap: var(--space-sm);
}

.project-name {
  margin: 0 0 var(--space-sm);
  font-size: 20px;
  font-weight: 600;
  color: var(--text-primary);
}

.project-desc {
  margin: 0;
  font-size: 13px;
  line-height: 1.7;
  color: var(--text-secondary);
  white-space: pre-wrap;
}

.info-form {
  display: flex;
  flex-direction: column;
  gap: var(--space-md);
}

.field-label {
  display: block;
  margin-bottom: var(--space-xs);
  font-size: 12px;
  color: var(--text-secondary);
}

.title-row {
  display: flex;
  align-items: center;
  gap: var(--space-sm);

  :deep(.el-input) {
    flex: 1;
    min-width: 0;
  }
}

.chips-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-sm);
  margin-top: 10px;
}

.title-chip {
  padding: 4px 12px;
  font-size: 12px;
  color: var(--primary);
  background: rgba(129, 140, 248, 0.10);
  border: 1px solid rgba(129, 140, 248, 0.30);
  border-radius: 999px;
  cursor: pointer;
  transition: all var(--transition-fast);

  &:hover {
    background: rgba(129, 140, 248, 0.22);
    border-color: rgba(129, 140, 248, 0.55);
  }
}

.optimize-notice {
  margin: 0;
  font-size: 12px;
  color: var(--warning);
}
</style>
