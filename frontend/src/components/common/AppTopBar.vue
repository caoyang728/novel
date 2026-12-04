<template>
  <!-- 统一顶栏：页面名 + 书籍名（两行）| 中间插槽 | 右侧功能区 -->
  <!-- 同时保留 .project-topbar 类名：7 个全屏工作区页用 unscoped 选择器覆盖它 -->
  <header class="top-bar project-topbar glass-surface">
    <div class="top-bar-left">
      <h2 class="top-bar-title">
        {{ title }}
      </h2>

      <!-- 书籍切换：书名即触发器，点击展开下拉（支持搜索） -->
      <div
        v-if="projectId"
        class="top-bar-subtitle"
      >
        <el-dropdown
          ref="dropdownRef"
          trigger="click"
          placement="bottom-start"
          @visible-change="onDropdownChange"
        >
          <span
            class="project-switcher-btn"
            title="切换书籍"
          >
            <span class="project-switcher-name text-ellipsis">{{ projectTitle }}</span>
            <el-icon class="project-switcher-arrow"><ArrowDown /></el-icon>
          </span>
          <template #dropdown>
            <div
              class="project-switcher-panel"
              @click.stop
            >
              <div class="ps-search">
                <el-icon><Search /></el-icon>
                <input
                  v-model="keyword"
                  class="ps-input"
                  type="text"
                  placeholder="搜索书籍"
                >
              </div>
              <div class="ps-list">
                <div
                  v-for="p in filteredProjects"
                  :key="p.id"
                  class="ps-item"
                  :class="{ active: Number(p.id) === Number(projectId) }"
                  @click="onSelectProject(p.id)"
                >
                  <span class="ps-item-name text-ellipsis">{{ p.title }}</span>
                  <el-icon
                    v-if="Number(p.id) === Number(projectId)"
                    class="ps-item-check"
                  >
                    <Check />
                  </el-icon>
                </div>
                <div
                  v-if="filteredProjects.length === 0"
                  class="ps-empty"
                >
                  没有匹配的书籍
                </div>
              </div>
            </div>
          </template>
        </el-dropdown>
      </div>

      <!-- 全局页无书籍上下文时回退为路由副标题 -->
      <p
        v-else-if="subtitle"
        class="top-bar-subtitle-text"
      >
        {{ subtitle }}
      </p>
    </div>

    <div
      id="page-header-center"
      ref="centerEl"
      class="top-bar-center"
    />

    <div class="top-bar-right">
      <!-- 全局卷版本上下文：仅在下游模块（卷/章节/人物/时间线/图谱）展示 -->
      <VolumeVersionSelect
        v-if="showVolumeVersion"
        :project-id="projectId"
        :hide-deleted="route.name === 'Chapter'"
      />
      <div id="header-right-teleport" class="header-right-content"/>
      <div v-if="rightHtml" v-html="rightHtml"/>
      <component :is="uiStore.headerActions" v-if="uiStore.headerActions"/>
    </div>
  </header>
</template>

<script setup>
import { ref, computed, inject, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { storeToRefs } from 'pinia'
import { ArrowDown, Search, Check } from '@element-plus/icons-vue'
import { useProjectStore } from '@/stores/project'
import { useUiStore } from '@/stores/ui'
import VolumeVersionSelect from '@/components/common/VolumeVersionSelect.vue'

defineProps({
  /** 页面名（layout 侧做 `pageHeader.title || route.meta.title` 的 fallback） */
  title: { type: String, default: '' },
  /** 路由副标题：仅在无书籍上下文（全局页）时作为第二行展示 */
  subtitle: { type: String, default: '' },
})

const route = useRoute()
const router = useRouter()
const projectStore = useProjectStore()
const uiStore = useUiStore()
const { currentProject, projects } = storeToRefs(projectStore)

/** 书籍上下文：仅项目内路由带 projectId 参数 */
const projectId = computed(() => route.params.projectId || '')

/**
 * 由 AppTopBar 全局渲染卷版本选择器的模块（下游数据统一挂卷版本）。
 * 卷页不在此列：卷页要求「卷版本」排在页面自己的「大纲版本」选择器之后，
 * 因此由 `VolumeView.vue` 自行渲染（见 plan-volume-version-tree.md §10）。
 * 章节页在列内：章节按卷操作，需与其它下游页共用同一份卷版本上下文
 * （本地记忆 / 已删除版本兜底 / 跨页同步）。章节页另通过 `hideDeleted` 隐藏
 * 已软删除的卷版本——它没有回收站语义，已删版本选进来只会是空壳。
 */
const VOLUME_VERSION_ROUTES = ['Character', 'Timeline', 'Graph', 'Chapter']
const showVolumeVersion = computed(() => !!projectId.value && VOLUME_VERSION_ROUTES.includes(route.name))

/** 书名优先取项目列表（切换后即时更新），回退到已加载的当前项目 */
const projectTitle = computed(() => {
  const id = projectId.value
  if (!id) return ''
  const fromList = projects.value.find((p) => Number(p.id) === Number(id))
  if (fromList?.title) return fromList.title
  if (currentProject.value && Number(currentProject.value.id) === Number(id)) {
    return currentProject.value.title || '未命名书籍'
  }
  return '未命名书籍'
})

// ---- 书籍下拉 ----
const dropdownRef = ref(null)
const keyword = ref('')
const filteredProjects = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  if (!kw) return projects.value
  return projects.value.filter((p) => (p.title || '').toLowerCase().includes(kw))
})

/** 切换书籍：保持当前模块（仅替换 projectId 参数） */
function onSelectProject(id) {
  const numericId = Number(id)
  dropdownRef.value?.handleClose?.()
  if (!numericId || numericId === Number(projectId.value)) return
  router.push({ name: route.name, params: { projectId: numericId } })
}

function onDropdownChange(visible) {
  if (!visible) return
  keyword.value = ''
  if (projects.value.length === 0) {
    projectStore.fetchProjects().catch(() => {})
  }
}

// ---- header 中间 / 右侧插槽注入（契约与 ProjectLayout 一致）----
const pageHeaderCenterRef = inject('pageHeaderCenterRef', null)
const pageHeaderRightRef = inject('pageHeaderRightRef', null)

const centerEl = ref(null)
const rightHtml = computed(() => pageHeaderRightRef?.value || '')

// 中间插槽：把子组件通过 pageHeaderCenterRef 写入的内容同步到 DOM
// （写入时机与原 ProjectLayout 一致：仅在该 ref 变化时写入，避免覆盖 CharacterView 手动 appendChild 的筛选栏）
watch(pageHeaderCenterRef, (val) => {
  if (centerEl.value) centerEl.value.innerHTML = val || ''
})
</script>

<style lang="scss" scoped>
.top-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  min-height: 64px;
  padding: 12px 24px;
  position: sticky;
  top: 0;
  z-index: 50;
  border-radius: 0;
  border-left: none;
  border-top: none;
  border-right: none;
  gap: 16px;
}

.top-bar-left {
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  justify-content: center;
  align-items: flex-start;
  min-width: 0;
}

.top-bar-title {
  font-size: 16px;
  font-weight: 600;
  color: var(--text-primary);
  margin: 0;
  line-height: 1.3;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.top-bar-subtitle {
  margin-top: 2px;
  min-width: 0;
}

.top-bar-subtitle-text {
  margin: 2px 0 0;
  font-size: 12px;
  color: var(--text-muted);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

// 书籍切换器：书名 + 下拉箭头（整块可点）
.project-switcher-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  max-width: 220px;
  padding: 1px 6px;
  border-radius: var(--radius-sm);
  font-size: 12px;
  color: var(--text-muted);
  cursor: pointer;
  transition: all var(--transition-fast);

  &:hover {
    color: var(--primary);
    background: rgba(129, 140, 248, 0.12);
  }

  &:focus {
    outline: none;
  }
}

html:not(.dark) .project-switcher-btn:hover {
  background: rgba(99, 102, 241, 0.12);
}

.project-switcher-name {
  min-width: 0;
  max-width: 190px;
}

.project-switcher-arrow {
  flex-shrink: 0;
  font-size: 12px;
}

// 书籍下拉面板（自定义内容，替代 el-select）
.project-switcher-panel {
  width: 240px;
  padding: 6px;
}

.ps-search {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 10px;
  margin-bottom: 4px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--glass-border);
  color: var(--text-muted);

  .el-icon {
    flex-shrink: 0;
  }
}

.ps-input {
  flex: 1;
  min-width: 0;
  border: none;
  outline: none;
  background: transparent;
  color: var(--text-primary);
  font-size: 13px;

  &::placeholder {
    color: var(--text-muted);
  }
}

.ps-list {
  max-height: 260px;
  overflow-y: auto;
}

.ps-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 10px;
  border-radius: var(--radius-sm);
  color: var(--text-secondary);
  font-size: 13px;
  cursor: pointer;
  transition: all var(--transition-fast);

  &:hover {
    background: rgba(129, 140, 248, 0.12);
    color: var(--text-primary);
  }

  &.active {
    color: var(--primary);
  }
}

.ps-item-name {
  min-width: 0;
}

.ps-item-check {
  flex-shrink: 0;
}

.ps-empty {
  padding: 16px 10px;
  text-align: center;
  color: var(--text-muted);
  font-size: 12px;
}

.top-bar-center {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
}

.top-bar-right {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  gap: 8px;
}

.header-right-content {
  display: flex;
  align-items: center;
  gap: 10px;
}

// 响应式：窄屏压缩书名，为中间弹性区让出空间
@media (max-width: 1400px) {
  .project-switcher-btn {
    max-width: 150px;
  }

  .project-switcher-name {
    max-width: 120px;
  }
}

@media (max-width: 768px) {
  .top-bar {
    min-height: 52px;
    padding: 8px 12px;
    gap: 8px;
  }

  .top-bar-center {
    display: none;
  }

  .top-bar-title {
    font-size: 15px;
  }

  .project-switcher-btn {
    max-width: 120px;
  }

  .project-switcher-name {
    max-width: 100px;
  }
}
</style>