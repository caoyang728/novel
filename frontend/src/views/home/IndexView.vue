<template>
  <div class="index-view">
    <!-- 继续创作 / 新建书籍 -->
    <section class="hero-card glass-panel">
      <div class="hero-main">
        <p class="hero-label">
          {{ currentProject ? '继续创作' : '开始创作' }}
        </p>
        <h2 class="hero-title">
          {{ currentProject ? currentProject.title : '还没有正在创作的书' }}
        </h2>
        <p class="hero-desc">
          {{ currentProject
            ? (currentProject.description || '暂无简介')
            : '创建一本新书，从世界观、大纲到章节逐步构建你的故事' }}
        </p>
      </div>
      <div class="hero-actions">
        <AppButton
          v-if="currentProject"
          variant="accent"
          size="large"
          @click="goToProject(currentProject)"
        >
          <el-icon><ArrowRight /></el-icon>
          <span>继续创作</span>
        </AppButton>
        <AppButton
          variant="accent"
          size="large"
          @click="openCreateModal"
        >
          <el-icon><Plus /></el-icon>
          <span>新建书籍</span>
        </AppButton>
      </div>
    </section>

    <!-- 书籍功能模块 -->
    <section class="nav-section">
      <h3 class="section-title">
        书籍功能模块
      </h3>
      <div class="nav-cards">
        <button
          v-for="item in moduleItems"
          :key="item.key"
          class="nav-card glass-surface"
          :class="{ 'nav-card--disabled': item.disabled }"
          :disabled="item.disabled"
          :title="item.disabled ? '请先选择或创建一本书' : item.label"
          @click="goTo(item)"
        >
          <el-icon class="nav-icon">
            <component :is="item.icon" />
          </el-icon>
          <span class="nav-label">{{ item.label }}</span>
        </button>
      </div>

      <h3 class="section-title">
        全局功能
      </h3>
      <div class="nav-cards">
        <button
          v-for="item in GLOBAL_ITEMS"
          :key="item.key"
          class="nav-card glass-surface"
          @click="goTo(item)"
        >
          <el-icon class="nav-icon">
            <component :is="item.icon" />
          </el-icon>
          <span class="nav-label">{{ item.label }}</span>
        </button>
      </div>
    </section>

    <!-- 书籍列表 -->
    <section class="books-section">
      <h3 class="section-title">
        我的书籍（{{ projects.length }}）
      </h3>
      <div
        v-loading="loading"
        class="books-grid"
      >
        <ProjectCard
          v-for="project in projects"
          :key="project.id"
          :project="project"
          @click="goToProject(project)"
          @edit="openEditModal(project)"
          @delete="handleDelete(project)"
        />
      </div>
      <EmptyState
        v-if="!loading && projects.length === 0"
        icon="FolderOpened"
        text="还没有书籍，点击「新建书籍」创建第一本"
      />
    </section>

    <!-- 已删除的书籍（回收站，7 天犹豫期内可恢复） -->
    <section v-if="deletedProjects.length > 0" class="books-section">
      <h3 class="section-title">已删除的书籍（{{ deletedProjects.length }}）</h3>
      <div class="books-grid">
        <ProjectCard
          v-for="project in deletedProjects"
          :key="project.id"
          :project="project"
          deleted
          @restore="handleRestore(project)"
          @purge="handlePurge"
        />
      </div>
    </section>

    <!-- 犹豫期未满提示：点「彻底删除」时直接在此说明原因，不发起请求 -->
    <AppModal
      v-model:visible="graceModalVisible"
      title="暂不可彻底删除"
      width="420px"
      min-height="0"
    >
      <p class="grace-tip">
        书籍「{{ graceModalInfo.title }}」犹豫期还剩
        <strong>{{ graceModalInfo.days }}</strong> 天，暂不可彻底删除。
      </p>
      <template #footer>
        <div class="modal-footer-content">
          <div class="footer-right">
            <AppButton
              variant="accent"
              @click="graceModalVisible = false"
            >
              知道了
            </AppButton>
          </div>
        </div>
      </template>
    </AppModal>

    <!-- 创建/编辑弹窗 -->
    <ProjectFormModal
      v-model:visible="formModalVisible"
      :project="editingProject"
      :submitting="formSubmitting"
      @submit="handleFormSubmit"
    />
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onUnmounted, h } from 'vue'
import { useRouter } from 'vue-router'
import { storeToRefs } from 'pinia'
import { Plus, ArrowRight } from '@element-plus/icons-vue'
import { useProjectStore } from '@/stores/project'
import { useUiStore } from '@/stores/ui'
import { GLOBAL_ITEMS, buildModuleItems } from '@/constants/navigation'
import { showSuccess, showError } from '@/utils/notify'
import { showConfirmModal } from '@/utils/modal'
import EmptyState from '@/components/common/EmptyState.vue'
import AppButton from '@/components/common/AppButton.vue'
import AppModal from '@/components/common/AppModal.vue'
import ProjectCard from '@/components/project/ProjectCard.vue'
import ProjectFormModal from '@/components/project/ProjectFormModal.vue'

const router = useRouter()
const projectStore = useProjectStore()
const uiStore = useUiStore()

const loading = ref(false)
const formModalVisible = ref(false)
const formSubmitting = ref(false)
const editingProject = ref(null)

// 犹豫期未满提示弹窗（点「彻底删除」时展示，不发请求）
const graceModalVisible = ref(false)
const graceModalInfo = ref({ title: '', days: 0 })

const { projects, deletedProjects, currentProjectId } = storeToRefs(projectStore)

/** 上次创作的书籍（按持久化的 currentProjectId 在列表中查找） */
const currentProject = computed(
  () => projects.value.find((p) => p.id === currentProjectId.value) || null,
)

/** 书籍功能模块卡片（无当前书籍时置灰） */
const moduleItems = computed(() => buildModuleItems(currentProjectId.value))

async function loadProjects() {
  loading.value = true
  try {
    await Promise.all([
      projectStore.fetchProjects(),
      projectStore.fetchDeletedProjects(),
    ])
  } catch {
    showError('加载书籍列表失败')
  } finally {
    loading.value = false
  }
}

function goToProject(project) {
  router.push(`/projects/${project.id}`)
}

function goTo(item) {
  if (item.disabled) return
  router.push(item.to)
}

function openCreateModal() {
  editingProject.value = null
  formModalVisible.value = true
}

function openEditModal(project) {
  editingProject.value = project
  formModalVisible.value = true
}

async function handleFormSubmit(formData) {
  formSubmitting.value = true
  try {
    if (formData.isEdit && editingProject.value) {
      await projectStore.updateProject(editingProject.value.id, {
        title: formData.title,
        description: formData.description,
        genre: formData.genre,
        min_words_per_chapter: formData.min_words_per_chapter,
        planned_words: formData.planned_words,
      })
      showSuccess('书籍已更新')
      formModalVisible.value = false
    } else {
      const created = await projectStore.createProject({
        title: formData.title,
        description: formData.description,
        genre: formData.genre,
        min_words_per_chapter: formData.min_words_per_chapter,
        planned_words: formData.planned_words,
      })
      showSuccess('书籍已创建')
      formModalVisible.value = false
      // 新建后直接进入该书籍的项目概览
      if (created?.id) goToProject(created)
    }
  } catch (err) {
    showError(err.message || '操作失败')
  } finally {
    formSubmitting.value = false
  }
}

function handleDelete(project) {
  showConfirmModal({
    title: '删除书籍',
    message: `确定要删除书籍 "${project.title}" 吗？将移入回收站，7 天内可恢复。`,
    danger: true,
    confirmText: '删除',
    onConfirm: async (close) => {
      try {
        await projectStore.deleteProject(project.id)
        showSuccess('书籍已移入回收站')
      } catch {
        showError('删除失败')
      } finally {
        // 无论成功失败都要关闭弹窗，否则确认按钮会一直停在 loading
        close()
      }
    },
  })
}

/** 从回收站恢复书籍 */
async function handleRestore(project) {
  try {
    await projectStore.restoreProject(project.id)
    showSuccess('书籍已恢复')
  } catch (err) {
    showError(err?.message || '恢复失败')
  }
}

/** 彻底删除书籍（物理删除，仅犹豫期已满可用） */
function handlePurge(project, graceDays = 0) {
  // 犹豫期未满：在弹窗中说明原因并拦下，不发起请求
  // （否则后端返回 400，确认弹窗会卡在 loading 且无法关闭）
  if (graceDays > 0) {
    graceModalInfo.value = { title: project.title, days: graceDays }
    graceModalVisible.value = true
    return
  }
  showConfirmModal({
    title: '彻底删除书籍',
    message: `确定要彻底删除书籍 "${project.title}" 吗？删除后不可恢复。`,
    danger: true,
    confirmText: '彻底删除',
    onConfirm: async (close) => {
      try {
        await projectStore.purgeProject(project.id)
        showSuccess('书籍已彻底删除')
      } catch (err) {
        showError(err?.message || '彻底删除失败')
      } finally {
        // 无论成功失败都要关闭弹窗，否则确认按钮会一直停在 loading
        close()
      }
    },
  })
}

onMounted(() => {
  loadProjects()
  uiStore.setHeaderActions(h(AppButton, {
    variant: 'accent',
    onClick: openCreateModal,
  }, () => [h(Plus), ' 新建书籍']))
})

onUnmounted(() => {
  uiStore.clearHeaderActions()
})
</script>

<style lang="scss" scoped>
.index-view {
  width: 100%;
  height: 100%;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 20px;
  overflow-y: auto;
}

/* ==================== 继续创作 ==================== */
.hero-card {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 24px;
  flex-wrap: wrap;
  padding: 24px 28px;
  border-radius: var(--radius-lg);
  flex-shrink: 0;
}

.hero-main {
  min-width: 0;
  flex: 1;
}

.hero-label {
  margin: 0 0 6px;
  font-size: 12px;
  letter-spacing: 1px;
  color: var(--text-muted);
  text-transform: uppercase;
}

.hero-title {
  margin: 0 0 8px;
  font-size: 22px;
  font-weight: 700;
  color: var(--text-primary);
}

.hero-desc {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--text-secondary);
  display: -webkit-box;
  line-clamp: 2;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.hero-actions {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-shrink: 0;
}

/* ==================== 功能导航 ==================== */
.nav-section {
  display: flex;
  flex-direction: column;
  gap: 12px;
  flex-shrink: 0;
}

.nav-cards {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
  gap: 12px;
}

.nav-card {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 14px 16px;
  border: 1px solid var(--line-faint);
  border-radius: var(--radius-lg);
  background: transparent;
  color: var(--text-secondary);
  font-size: 13px;
  cursor: pointer;
  transition: all 0.2s ease;

  &:hover:not(.nav-card--disabled) {
    color: var(--text-primary);
    border-color: var(--primary);
    transform: translateY(-2px);
  }
}

.nav-card--disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.nav-icon {
  font-size: 18px;
  color: var(--primary);
  flex-shrink: 0;
}

.nav-label {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* ==================== 书籍列表 ==================== */
.books-section {
  display: flex;
  flex-direction: column;
  gap: 12px;
  /* 不参与 flex 高度分配：两个分区（我的书籍 / 已删除的书籍）按内容自然高度排列，
     由 .index-view 统一纵向滚动；否则会被压缩导致分区内容互相重叠 */
  flex: 0 0 auto;
}

.books-grid {
  display: flex;
  flex-wrap: wrap;
  gap: 24px;
  padding: 4px 0 20px;
}

/* ==================== 犹豫期未满提示弹窗 ==================== */
.grace-tip {
  margin: 0;
  font-size: 14px;
  line-height: 1.8;
  color: var(--text-regular);

  strong {
    color: #f87171;
    font-weight: 600;
  }
}
</style>
