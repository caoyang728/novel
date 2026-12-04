<!--
  StreamPreview — 生成遮罩内的原始流预览

  用途：AI 流式生成时，在 loading 遮罩中央（spinner 文案下方）实时打印 LLM 原始流
  的最新几行，纯文字、无滚动条，让用户感知「正在工作」。文本裁剪逻辑见
  `composables/useStreamPreview.js`，本组件只负责定位与样式。

  用法：
    <StreamPreview :text="previewTail" />
    <StreamPreview
      :text="previewTail"
      fullscreen
    />

  两种定位变体：
    - 默认（局部）：`position: absolute`，相对最近的定位祖先（调用方的 workspace
      容器需为 `position: relative`），z-index 3000 —— 用于 `v-loading` 局部遮罩
    - `fullscreen`：Teleport 到 body + `position: fixed`，z-index 9999 —— 用于
      `v-loading.fullscreen.lock` 全屏遮罩（需盖过全屏遮罩层）
-->
<template>
  <Teleport
    to="body"
    :disabled="!fullscreen"
  >
    <div
      v-if="text"
      class="stream-preview"
      :class="{ 'stream-preview--fullscreen': fullscreen }"
    >
      <pre class="stream-preview-text">{{ text }}</pre>
    </div>
  </Teleport>
</template>

<script setup>
defineProps({
  /** 已裁剪好的尾部文本（空则不渲染） */
  text: { type: String, default: '' },
  /** 全屏遮罩模式（Teleport 到 body + fixed 定位 + 更高 z-index） */
  fullscreen: { type: Boolean, default: false },
})
</script>

<style lang="scss" scoped>
// 纯文字悬浮在生成遮罩之上，紧贴加载文案下方
// 固定 3 行高度 + 底部对齐 → 始终显示最新内容，上方溢出被裁掉（无滚动条）
.stream-preview {
  position: absolute;
  left: 50%;
  top: calc(50% + 58px);
  transform: translateX(-50%);
  z-index: 3000; // 需高于 el-loading-mask（其 z-index 由 nextZIndex 自 2000 起分配）
  width: min(360px, calc(50% - 24px));
  height: 4.5em; // 与下方 11px × 1.5 行高对应 = 3 行
  font-size: 11px;
  display: flex;
  align-items: flex-end;
  overflow: hidden;
  pointer-events: none;
  text-align: center;

  // 全屏遮罩：fixed 定位需覆盖全屏 loading，宽度按视口计算
  &--fullscreen {
    position: fixed;
    z-index: 9999;
    width: min(360px, calc(50vw - 24px));
  }
}

.stream-preview-text {
  margin: 0;
  font-family: 'SF Mono', 'Fira Code', 'Consolas', monospace;
  font-size: 11px;
  line-height: 1.5;
  color: var(--text-muted);
  white-space: pre-wrap;
  word-break: break-all;
}
</style>