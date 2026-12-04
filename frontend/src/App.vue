<template>
  <router-view />
  <!-- 命令式弹窗宿主（showModal / showConfirmModal） -->
  <ModalHost />
</template>

<script setup>
// App 根组件 — 路由视图承载 + 全局命令式弹窗宿主
import ModalHost from '@/components/common/ModalHost.vue'
import { useUiStore } from '@/stores/ui'

// 启动时把已保存的主题同步到 <html>（index.html 默认写死 class="dark"）
useUiStore().initTheme()
</script>

<style lang="scss">
// 全局样式已在 main.js 通过 import './styles/index.scss' 引入
</style>
