# 抽取「生成遮罩 + 原始流预览」为公共模块

## Context（为什么做）

「工作区/全屏 loading 遮罩 + 遮罩内实时打印 LLM 原始流（最新 3 行等宽小字）」这套交互目前在 3 个页面各写了一份完全等价的实现，逻辑（保留尾部 4000 字符 + 只显示最后 3 行）与样式（等宽 11px、3 行高度底对齐、`top: calc(50% + 58px)`）被复制粘贴了 3 遍，改一处要改三处。按 `AGENTS.md` 的复用规则（≥3 处复用即抽 composable/utils），抽成 **1 个 composable + 1 个公共组件**，调用点只保留「append / reset / 传给组件」三行。

现状与差异：

| 调用点 | 状态变量 | 定位方式 | z-index | 宽度 | Teleport |
|---|---|---|---|---|---|
| [ChapterView.vue](file:///d:/Develop/novel/frontend/src/views/chapter/ChapterView.vue#L48-L59) 概述生成 | `outlineStreamRaw` | `absolute`（相对 `.chapter-workspace`） | 3000 | `min(360px, 50% - 24px)` | 否 |
| [OutlineView.vue](file:///d:/Develop/novel/frontend/src/views/outline/OutlineView.vue#L7-L15) 冲突检查 | `conflictStreamRaw` | `fixed`（全屏遮罩） | 9999 | `min(360px, 50vw - 24px)` | 是（`to="body"`） |
| [VolumeView.vue](file:///d:/Develop/novel/frontend/src/views/volume/VolumeView.vue#L75-L81) 生成卷 / 卷大纲 | `streamRaw` | `absolute`（相对 `.volume-workspace`） | 3000 | `min(420px, 50% - 24px)` | 否 |

三处共有的逻辑：`raw` 字符串 → `append(text)` 按 `MAX_CHARS=4000` 截尾 → `computed` 取最后 `LINES=3` 行非空文本 → 空则隐藏。

## 方案

### 1. 新增 `frontend/src/composables/useStreamPreview.js`

```js
export function useStreamPreview({ maxChars = 4000, lines = 3 } = {}) {
  const raw = ref('')
  const previewTail = computed(() => /* 取最后 lines 行非空文本 */)
  function append(text) { /* 空入参直接返回；截尾到 maxChars */ }
  function reset() { raw.value = '' }
  return { previewTail, append, reset }
}
```

- 参照 [useDiffBaseline.js](file:///d:/Develop/novel/frontend/src/composables/useDiffBaseline.js) 的写法：中文 JSDoc 头注释（用途 / 核心设计 / 用法示例）+ `export function` + 返回具名对象
- `raw` 不外露（调用点只需要 `append` / `reset` / `previewTail`），避免各处再直接改字符串

### 2. 新增 `frontend/src/components/common/StreamPreview.vue`

- Props：`text`（String，已算好的尾部文本，空则整块不渲染）、`fullscreen`（Boolean，默认 `false`）
- 模板：`<Teleport to="body" :disabled="!fullscreen">` 包一层，内部 `v-if="text"` 渲染 `<pre>`；`fullscreen` 为真时用 `--fullscreen` 修饰类（`position: fixed` + `z-index: 9999`），否则 `position: absolute` + `z-index: 3000`（父容器需 `position: relative`，在组件头注释里写明）
- 样式：把三处 CSS 合并成一份 scoped SCSS（`.stream-preview` / `.stream-preview-text`），宽度统一为 `min(360px, calc(50% - 24px))`（全屏时 `50vw`）—— 去掉 VolumeView 那份 `420px` 差异，视觉等价
- 组件头注释写明用法，参照 [EmptyState.vue](file:///d:/Develop/novel/frontend/src/components/common/EmptyState.vue) 的简洁风格

### 3. 改造 3 个调用点（模式一致）

每个页面：删掉本地常量 + `computed` + `append` 函数 + 相关 CSS 块，改为

```js
const { previewTail, append: appendStream, reset: resetStream } = useStreamPreview()
```

模板替换为 `<StreamPreview :text="previewTail" />`（OutlineView 传 `fullscreen`），原有 `xxxStreamRaw.value = ''` 全部改成 `resetStream()`。

- [ChapterView.vue](file:///d:/Develop/novel/frontend/src/views/chapter/ChapterView.vue)：状态定义在 ~L935-L950，清空点在 L1367 / L1395 / L1435，CSS 在 ~L2360-L2384
- [OutlineView.vue](file:///d:/Develop/novel/frontend/src/views/outline/OutlineView.vue)：状态定义在 L609-L624，清空点在 L971 / L985 / L997 / L1007，CSS 在 L1581-L1607，模板 L7-L15（`fullscreen`）
- [VolumeView.vue](file:///d:/Develop/novel/frontend/src/views/volume/VolumeView.vue)：状态定义在 L577-L592，清空点在 generateAll / generateSingle 的起始与 `finally`，CSS 在 L1335-L1362

### 4. 同步文档

在 `AGENTS.md` 的两张表各补一行：composables 表加 `useStreamPreview.js`，公共组件清单加 `StreamPreview`。

## 验证

1. `npm run build`（frontend 目录，编译期校验 SFC / 引用）
2. 浏览器实测（`http://localhost:5173`，账号 `browser_verify`）：
   - **local 变体**：项目「卷流式验证」(id 59) → 第 2 卷「魔渊血战」→「AI 生成卷大纲」，遮罩 + 预览仍在遮罩下方正常流式刷新、完成后收起
   - **local 变体**：章节页「AI 生成概述」，预览仍贴合 loading 文案下方
   - **fullscreen 变体**：大纲页「冲突检查」（`v-loading.fullscreen.lock` + Teleport 到 body），预览仍浮在全屏遮罩之上、z-index 正常
3. 后端无改动，无需迁移；确认已有 `apps.volume` 测试与全量测试仍通过（防回归）