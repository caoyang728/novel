<template>
  <div class="main-layout">
    <!-- 左侧导航轨道（与项目内共用同一组件） -->
    <AppSideRail />

    <!-- 主内容区 -->
    <main class="main-content">
      <!-- 统一顶栏（与项目内共用同一组件） -->
      <AppTopBar
        :title="topBarTitle"
        :subtitle="topBarSubtitle"
      />

      <!-- 页面内容 -->
      <div class="page-body">
        <router-view v-slot="{ Component }">
          <transition name="page" mode="out-in">
            <component :is="Component" />
          </transition>
        </router-view>
      </div>
    </main>
  </div>
</template>

<script setup>
import { reactive, ref, computed, provide, onMounted, watch } from 'vue'
import { useRoute } from 'vue-router'
import AppSideRail from '@/components/common/AppSideRail.vue'
import AppTopBar from '@/components/common/AppTopBar.vue'
import { useAuthStore } from '@/stores/auth'

const route = useRoute()
const authStore = useAuthStore()

// ---- header 标题注入（与项目内布局保持同一契约）----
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

// 进入主框架时加载用户信息
onMounted(() => {
  authStore.fetchUser()
})
</script>

<style lang="scss" scoped>
.main-layout {
  display: flex;
  min-height: 100vh;
}

// 主内容区
.main-content {
  flex: 1;
  margin-left: 64px;
  display: flex;
  flex-direction: column;
  height: 100vh;
  overflow: hidden;
}

// 页面内容：与项目内布局共用同一份样式（全宽 + 统一内边距，内层不再自带 margin/padding）
// 此处不承担滚动：min-height:0 打通高度链后，由各页面自己的滚动容器负责内部滚动
.page-body {
  flex: 1;
  width: 100%;
  // min-height:0 解除 flex 子项默认的 min-height:auto，
  // 否则内容会把容器撑高、再被 .main-content 的 overflow:hidden 裁掉，
  // 页面内部 height:100% 的滚动容器便参照不到受限高度而无法滚动
  min-height: 0;
  padding: 16px;
}

// 响应式（轨道在 ≤768px 降级为底部 tab bar，故需给内容区让出高度）
@media (max-width: 768px) {
  .main-content {
    margin-left: 0;
    margin-bottom: 56px;
  }

  .page-body {
    padding: 12px;
  }
}
</style>
