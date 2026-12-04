# 导航轨道与 Header 统一重构

## Context（为什么做）

阶段一 ~ 八完成后，导航轨道虽然全站复用，但仍遗留四个体验问题：

1. **主页是「必须先选书」的门槛**：`/` 渲染书架，用户必须点一本书才能看到模块入口。
2. **轨道与浮层是两套数据**：轨道常驻 5 个全局项（[MainLayout.vue:52](file:///d:/Develop/novel/frontend/src/layouts/MainLayout.vue#L52-L58)），浮层是 8 个模块项（[projectModules.js](file:///d:/Develop/novel/frontend/src/constants/projectModules.js)）。书籍模块在全局页完全不可见，必须先进书。
3. **展开态割裂**：展开时 Teleport 到 body 渲染一个独立的实色面板（`.rail-flyout`，`left:64px` + 自有边框/阴影），与轨道不是同一列视觉，像「两个东西」。
4. **header 有两种且契约不对称**：[MainLayout.vue](file:///d:/Develop/novel/frontend/src/layouts/MainLayout.vue#L9-L18) 用 `route.meta.title` + `uiStore.headerActions`，**没有** `setPageHeader` / `#header-right-teleport` / `#page-header-center`；[ProjectNavRailLayout.vue](file:///d:/Develop/novel/frontend/src/layouts/ProjectNavRailLayout.vue#L80-L99) 三者齐全，被 10 个视图消费。

**目标**：主页无需选书即可进入模块；14 项导航常驻同一条轨道、展开时是「同一列变宽」而非独立面板；header 合并为一个共享组件（两行左侧 + 中间插槽 + 右侧功能区，去掉返回按钮）。

---

## 决策记录（本轮新增）

| # | 决策点 | 结论 |
|---|--------|------|
| D-20 | 主页形态 | `/` 自动重定向到「当前书籍」的 `/projects/{id}`（项目概览）；书架移到 `/bookshelf` 独立成项；无书籍或书籍已失效时 `/` → `/bookshelf` |
| D-21 | 当前书籍 | `stores/project.js` 新增 `currentProjectId`，持久化 localStorage `novel-agent-current-project`；`fetchProject(id)` 成功后写入 |
| D-22 | 轨道项 | 14 项分 3 组：**主页** / **8 个书籍模块** / **5 个全局功能**（书架·Token 统计·失败分析·LLM 配置·提示词工作台） |
| D-23 | 展开形态 | **fixed 轨道自身变宽**：`width: 64px` ↔ `180px`，`transition: width 200ms`；内容区补偿**恒为 64px**（不重排）。展开时轨道覆盖内容区左缘 116px |
| D-24 | 展开持久化 | localStorage `novel-agent-rail-expanded`，默认折叠 |
| D-25 | 展开交互 | 点底部展开按钮切换 / `Esc` 收起。**取消**「鼠标离开 4s 收起」「点击外部收起」「点菜单项收起」（展开是持久态，取代 D-5/D-10） |
| D-26 | header 统一 | 新建共享组件 `AppTopBar.vue`，两个布局都用它；去掉返回按钮；`.top-bar-title` = 页面名，`.top-bar-subtitle` = 书籍名 + 下拉 |
| D-27 | 书籍下拉 | `el-dropdown` + 自定义面板（搜索框 + 书籍列表），点击书籍名或箭头均可展开，切换后保持当前模块 |
| D-28 | 布局不合并 | **保留** `MainLayout` 与 `ProjectNavRailLayout` 两个文件，各自瘦身为「容器 + `<AppSideRail />` + `<AppTopBar />`」。**不合并、不扁平化路由**（理由见下） |
| D-29 | 轨道数据源 | `AppSideRail.vue` 改为**零 props、内部自算**（读 navigation 常量 + project store + route），两个布局都只需 `<AppSideRail />` |
| D-30 | 全屏页自动收起 | 进入 7 个全屏工作区页面时轨道**临时**收起（不改持久值），离开后恢复 —— 缓解展开态遮挡左栏主交互区 |
| D-31 | 移动端 | ≤768px 保持底部 tab bar，改为横向可滚动；隐藏展开按钮 |

### 为什么 D-28 不合并布局

Plan agent 复核发现：5 个全局页（[TokenUsageView](file:///d:/Develop/novel/frontend/src/views/home/TokenUsageView.vue#L456)、[LlmConfigView](file:///d:/Develop/novel/frontend/src/views/home/LlmConfigView.vue#L1196)、[FailureAnalysisView](file:///d:/Develop/novel/frontend/src/views/home/FailureAnalysisView.vue#L992)、[PromptWorkspaceView](file:///d:/Develop/novel/frontend/src/views/prompt/PromptWorkspaceView.vue#L1012)、BookshelfView）大量使用 `height: 100%` + `overflow-y: auto`，**依赖 `.main-content { height: 100vh; overflow: hidden }` 这条定高祖先链**。合并后 `.project-content` 只有 `flex: 1`，`height: 100%` 的百分比祖先不再是定高 → 内部滚动布局会塌缩。改造成本高于收益。

由于 D-29 + D-26 已把轨道与 header 抽成共享组件，**用户看到的渲染结果是统一的**，文件数不影响体验。

---

## 不变约束（实施时不得违反）

1. **路由 name 全部不改**（`Bookshelf` / `Outline` / `Chapter` … 保持原名），子页面的 `router.push({ name })` 零改动
2. **CSS class 名不改**：`.project-layout` / `.project-topbar` / `.project-content` / `.main-content` / `.page-content`
3. **header 契约保留**：`#header-right-teleport` / `#page-header-center` / `setPageHeader` / `pageHeaderCenterRef` / `pageHeaderRightRef`
4. **`#page-header-center` 的 id 与 DOM 必须保留** —— [CharacterView.vue:685](file:///d:/Develop/novel/frontend/src/views/character/CharacterView.vue#L685-L694) 用 `document.querySelector('#page-header-center')` 手动 `appendChild`
5. **`uiStore.headerActions` 不能删** —— 3 个消费者：[BookshelfView:54](file:///d:/Develop/novel/frontend/src/views/home/BookshelfView.vue#L54)、[PromptWorkspaceView:482](file:///d:/Develop/novel/frontend/src/views/prompt/PromptWorkspaceView.vue#L482)、[LlmConfigView:560](file:///d:/Develop/novel/frontend/src/views/home/LlmConfigView.vue#L560)
6. **Content（内容管理）不纳入轨道**，仍由 ChapterView 按钮进入
7. `templates/` 与 `static/` 目录不动

---

## 实施步骤

### 阶段 1：当前书籍全局化

**`frontend/src/stores/project.js`**
- 新增 `currentProjectId` ref，初值从 localStorage 读 `novel-agent-current-project`
- `fetchProject(id)` 成功后写入 `currentProjectId` + 持久化
- `deleteProject(id)` 时若删的是当前书籍，清空
- 新增 `setCurrentProjectId(id)` / `clearCurrentProjectId()`
- 导出时一并返回

### 阶段 2：共享导航常量

**新建 `frontend/src/constants/navigation.js`**

```js
// 三组导航项，统一字段：{ key, label, icon, to, routeName, disabled? }
// routeName 用于 activeKey 匹配（主页匹配 ProjectHome，因 / 会重定向过去）
export const HOME_ITEM = { key: 'home', label: '主页', icon: HomeFilled, to: '/', routeName: 'ProjectHome' }
export const GLOBAL_ITEMS = [ /* 书架 /bookshelf · Token 统计 · 失败分析 · LLM 配置 · 提示词工作台 */ ]
export const FULLSCREEN_ROUTE_NAMES = ['Outline','Volume','Chapter','Worldview','Timeline','Note','Graph']
```

- 模块项**从现有 `PROJECT_MODULES` 派生**（不复制文本，避免双真源）；`to` 由 `currentProjectId` 动态决定
- `constants/projectModules.js` 保持不动（仍是模块的唯一真源）

### 阶段 3：改造 AppSideRail

**`frontend/src/components/common/AppSideRail.vue`**

删除：
- `.rail-logo`（第一项即「主页」，消除与主页项的重复）
- `.rail-flyout` 模板块、`<Teleport to="body">`、`.flyout-*` 样式
- `props`（`railItems` / `flyoutItems` / `activeKey`）
- 展开/收起计时逻辑：`COLLAPSE_DELAY` / `collapseTimer` / `onFlyoutEnter` / `onFlyoutLeave` / `onDocumentClickCapture`（点击外部吞事件）
- `--rail-solid-bg` / `--rail-shadow` 中仅供浮层使用的部分

改为：
- 内部 `useRoute()` + `useProjectStore()` 自算 `sections`（三组）与 `activeKey`
- `.icon-rail` 加 `.icon-rail--expanded` 修饰类，宽度 `64px` ↔ `180px`，`transition: width 200ms`
- 分组渲染 + 组间分隔线（1px，`--glass-border`）+ 轨道 `overflow-y: auto`（溢出兜底）
- 项高 `40px → 36px`，间距 `8px → 6px`（14 项适配 1366×768）
- 展开时显示 `.rail-label` 文字（`text-ellipsis`），折叠时隐藏
- 底部新增展开/折叠按钮（主题切换上方，`PanelLeft` / `Expand` 图标）
- 展开状态持久化 `novel-agent-rail-expanded`；`watch(route)` 进入 `FULLSCREEN_ROUTE_NAMES` 时临时收起，离开时恢复
- 无 `currentProjectId` 时模块项加 `.disabled`（置灰 + tooltip「请先选择书籍」），`to` 指向 `/bookshelf`
- 移动端：`.rail-top` 横向 `overflow-x: auto`，隐藏展开按钮

### 阶段 4：新建 AppTopBar

**新建 `frontend/src/components/common/AppTopBar.vue`**

```
┌──────────────────────────────────────────────────────────┐
│ 页面名（.top-bar-title）      #page-header-center   右侧功能区 │
│ 书籍名 ▾（.top-bar-subtitle）                                │
└──────────────────────────────────────────────────────────┘
```

- props：`title` / `subtitle`（由 layout 传入，layout 侧做 `pageHeader.x || route.meta.x` 的 fallback）
- inject：`pageHeaderCenterRef` / `pageHeaderRightRef`；`watch` 它们并负责写 `#page-header-center` 的 `innerHTML` 与 `rightHtml`（该逻辑从 layout 迁入）
- 右侧功能区渲染顺序：`#header-right-teleport` → `rightHtml` → `uiStore.headerActions`
- 书籍下拉：`el-dropdown trigger="click"`，触发器是 `.project-switcher-btn`（书籍名 + `ArrowDown`），面板内含搜索框 + 书籍列表；切换后 `router.push({ name: route.name, params: { projectId } })` 保持当前模块
- 无 `projectId` 时（全局页）不渲染书籍行，`.top-bar-title` 单行垂直居中
- **删除返回按钮**及其 `goBack()`
- 高度 `min-height: 64px`（对齐主页 header 的两行高度；项目页原为固定 60px）

### 阶段 5：两个布局接入

**`frontend/src/layouts/MainLayout.vue`**
- 删除内联 `<header>` 与 `railItems` / `ROUTE_KEY_MAP`
- 改为 `<AppSideRail />` + `<AppTopBar :title="topBarTitle" :subtitle="topBarSubtitle" />`
- **新增** `pageHeader` reactive 与 `provide('setPageHeader' / 'pageHeaderCenterRef' / 'pageHeaderRightRef')`，让全局页也获得统一契约
- `.main-content` / `.page-content` / `isWidePage` 逻辑**保持不变**（高度链不能动）

**`frontend/src/layouts/ProjectNavRailLayout.vue`**
- 删除内联 `<header>`（含 `.back-btn` / `el-select` 切换器 / `.page-header`）、`goBack()`、`railItems` / `moduleItems` / `activeModuleKey` / `selectedProjectId` / `onProjectChange`（迁入 AppTopBar 或 AppSideRail）
- 改为 `<AppSideRail />` + `<AppTopBar :title="topBarTitle" :subtitle="topBarSubtitle" />`
- 保留 `provide` 三个契约、`.project-layout` / `.project-content`、`<component :is="Component" :key="projectId">`
- **`loadProject()` 的 catch 改为**：`clearCurrentProjectId()` + `router.push('/bookshelf')`（防止失效 id 造成 `/` ↔ `/projects/:id` 重定向死循环）

### 阶段 6：路由调整（最小改动）

**`frontend/src/router/index.js`**
- `/` 的 `''`（`Bookshelf`）改为 `path: 'bookshelf'`，**name 仍为 `Bookshelf`**
- `/` 新增 `path: ''`，`redirect` 函数：

```js
redirect: () => {
  const id = localStorage.getItem('novel-agent-current-project')
  return id ? { name: 'ProjectHome', params: { projectId: id } } : { name: 'Bookshelf' }
}
```

- 其余路由**完全不动**（`/projects/:projectId` 仍嵌套，URL 与 name 不变）

### 阶段 7：验证

**浏览器验证**（dev server 5173，测试账号 `browser_verify`）
1. `/` → 有书籍时跳到 `/projects/{id}`；`localStorage` 清空后 → `/bookshelf`
2. 手动把 `novel-agent-current-project` 改成不存在的 id → `/` 应落到 `/bookshelf` 且不循环
3. 轨道：折叠/展开切换、14 项分 3 组、展开态文字显示、`Esc` 收起、刷新后状态保持
4. 7 个全屏页逐个检查：`:has()` 覆盖仍生效（`height:100vh; overflow:hidden`）、轨道进入时自动收起
5. header：页面名 + 书籍名两行、书籍下拉可搜索/切换后保持当前模块、**无返回按钮**
6. header 注入回归：TimelineView 筛选栏、CharacterView 手动 `appendChild`、7 个 `#header-right-teleport` 按钮、Bookshelf / PromptWorkspace 的 `headerActions`
7. 图表页（`/projects/{id}/graph`、`/timeline`）在展开/收起轨道时 canvas 不畸变（内容区不重排，预期无影响）
8. 暗色 / 亮色两态各过一遍

**命令验证**
```bash
cd frontend && npm run lint
cd frontend && npm run build      # 确认无新增构建错误
```

---

## 风险与缓解

| 风险 | 缓解 |
|------|------|
| `/` 重定向死循环（失效 id → fetch 404 → push('/') → 又重定向） | `loadProject()` catch 中先 `clearCurrentProjectId()` 再跳 `/bookshelf`；redirect 只读 localStorage 不 await |
| 展开态遮挡全屏页左栏（章节列表 / 大纲树被盖 116px） | D-30：进入全屏页自动临时收起；展开宽度压到 180px；计划审阅时可改为推挤方案 |
| `#page-header-center` 被 AppTopBar 的 `innerHTML` 覆盖 CharacterView 的内容 | 保持与现状一致的写入时机（`immediate: true` + watch），行为不劣化 |
| 全局页新增 provide 后 `pageHeader` 残留（切页时标题不更新） | layout 内 `watch(route, () => resetPageHeader())` 清空，fallback 回 `meta.title` |
| 移动端 14 项 tab bar 需横滚 | 已知限制，桌面为主；后续可加「更多」二级入口 |

---

## 待确认

- **D-30（全屏页自动收起）**：若你希望全屏页也能常驻展开（接受遮挡左栏），实施时去掉这一条即可。
