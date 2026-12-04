<template>
  <div class="project-layout">
    <!-- 左侧导航轨道（零 props，内部自算三组导航项） -->
    <AppSideRail />

    <!-- 统一顶栏（页面名 + 书籍名 + 中间/右侧插槽） -->
    <AppTopBar
      :title="topBarTitle"
      :subtitle="topBarSubtitle"
    />

    <!-- 页面内容：用 projectId 作 key，切换项目时重建子页面以重新加载数据 -->
    <main class="page-body">
      <router-view v-slot="{ Component }">
        <transition
          name="page"
          mode="out-in"
        >
          <component
            :is="Component"
            :key="projectId"
          />
        </transition>
      </router-view>
    </main>
  </div>
</template>

<script setup>
import { reactive, ref, computed, provide, onMounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AppSideRail from '@/components/common/AppSideRail.vue'
import AppTopBar from '@/components/common/AppTopBar.vue'
import { useProjectStore } from '@/stores/project'
import { useProjectId } from '@/composables/useProjectId'

const route = useRoute()
const router = useRouter()
const projectStore = useProjectStore()
const { projectId } = useProjectId()

// ---- header 标题注入（与 MainLayout 保持同一契约）----
const pageHeader = reactive({
  title: '',
  subtitle: '',
})

provide('setPageHeader', (title, subtitle) => {
  pageHeader.title = title || ''
  pageHeader.subtitle = subtitle || ''
})

const pageHeaderRightRef = ref('')
provide('pageHeaderRightRef', pageHeaderRightRef)

const pageHeaderCenterRef = ref('')
provide('pageHeaderCenterRef', pageHeaderCenterRef)

/** 顶栏标题：页面注入优先，回退路由 meta（切页时清空注入，避免残留） */
const topBarTitle = computed(() => pageHeader.title || route.meta.title || 'Novel Agent')
const topBarSubtitle = computed(() => pageHeader.subtitle || route.meta.subtitle || '')

watch(() => route.name, () => {
  pageHeader.title = ''
  pageHeader.subtitle = ''
  pageHeaderRightRef.value = ''
  pageHeaderCenterRef.value = ''
})

async function loadProject() {
  if (projectId.value) {
    try {
      await projectStore.fetchProject(projectId.value)
    } catch {
      // 书籍不存在 / 无权限：清掉当前书籍并回主页，避免停留在失效 id 上
      projectStore.clearCurrentProjectId()
      router.push('/')
    }
  }
}

async function loadProjects() {
  if (projectStore.projects.length === 0) {
    try {
      await projectStore.fetchProjects()
    } catch {
      // ignore
    }
  }
}

onMounted(() => {
  loadProject()
  loadProjects()
})

watch(projectId, () => {
  loadProject()
})
</script>

<style lang="scss" scoped>
.project-layout {
  display: flex;
  flex-direction: column;
  min-height: 100vh;
  // 给常驻的 64px 导航轨道让位（展开态为 fixed 覆盖，不推挤内容区）
  padding-left: 64px;
}

// 页面内容：与全局布局共用同一份样式（全宽 + 统一内边距，内层不再自带 margin/padding）
.page-body {
  flex: 1;
  width: 100%;
  padding: 16px;
}

// 响应式：≤768px 轨道降级为底部 tab bar
@media (max-width: 768px) {
  .project-layout {
    padding-left: 0;
    padding-bottom: 56px;
  }

  .page-body {
    padding: 12px;
  }
}
</style>
