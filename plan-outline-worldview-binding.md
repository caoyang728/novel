# 世界观 ↔ 大纲 / 大纲 ↔ 卷 关联规则改造计划

> 状态：待评审（讨论稿）。本文档只描述方案与分期，不包含代码变更。

## 1. 背景

现状：

- `Outline` 没有任何世界观外键（`apps/outline/models.py`），世界观上下文靠「最新未删除版本」临时获取（`utils/helpers.py:format_worldview_context`），既不校验锁定，也不区分版本。
- 世界观有锁定/解锁/删除能力，但**解锁无引用检查**（`apps/worldview/views.py`）。
- `Volume.outline` 是 `PROTECT`，但生成/另存时不校验大纲是否锁定（`apps/volume/views.py`）。
- 知识检索默认按「最新已定稿大纲 + 最新已定稿世界观」收窄（`apps/knowledge/retriever.py:resolve_default_version_filters`）。
- 术语混乱：世界观/卷用「锁定」，大纲 UI 用「已定稿」；大纲侧存在 4 个语义重叠端点（`outline/versions/finalize/`、`outline/finalize/`、`outline/lock/`、`outline/unlock/`）。

目标：让「世界观 → 大纲 → 卷」形成一条**不可回溯的锁定引用链**，且换世界观版本时能低成本复用旧大纲内容。

## 2. 核心概念：世界观槽位（Slot）

大纲的身份 = **（项目, 世界观锁定版本）+ 版本号**，绑定关系是身份的一部分，因此不存在「改绑」，规则「有内容后不可修改关联世界观」成为结构性保证。

- 每个 `(project, worldview)` 下最多一条 **槽位行**（`version=0`，`content=''`），承载 AI 对话与聊天历史。
- 槽位行**不出现在版本列表 / 版本下拉中**，前端呈现为空态。
- 惰性创建时机：该槽位首次发消息、或首次触发「复制其他版本内容」。
- **首次保存 = 原地升级**：槽位行 `version` 赋值为项目内下一个全局版本号，写入正文；聊天历史 FK 不动，无迁移。
- **另存新版本 = 新建版本行**（正文复制自当前），聊天历史留在原行。
- 前端：切**世界观槽位**才重载对话；切**大纲版本**不动对话（当前 `OutlineView.vue` 是切版本即清空聊天，需改）。

### 版本号口径
项目内**全局递增**（v1、v2、v3…），列表按世界观分组展示，避免各组同名 v1 造成混淆。

### 复制口径
- 复制源范围：**项目内任意大纲版本**（含同世界观其他版本；含「未绑定（历史）」伪分组，该分组仅当项目尚无锁定世界观时存在）。
- 复制**不落库**：仅把源正文填入前端编辑器，用户确认后仍需点「保存」才落库。

### 「有内容」的判定与对话状态
- **有内容 = 已落库且 `content` 非空**。槽位行里的对话不计入内容，因此**槽位之间可自由切换**（切换只是换视图，不涉及绑定变更，也就不存在"空大纲改绑"这一动作）。
- 槽位行一旦升级为正式版本（有内容），该版本的 `worldview` **永久固化**，无改绑接口。
- `last_question` / `last_options` 属于**对话状态**，跟随对话留在槽位行或原版本行；另存产生的新版本行初始为空。
- 切换槽位/世界观前若编辑器有未保存内容，需二次确认（复用 `useDiffBaseline.hasUnsavedChanges()`），避免丢失。

## 3. 规则定义（最终口径）

| 编号 | 规则 | 落地手段 |
|-----|------|---------|
| R1 | 大纲必须关联某个**已锁定**的世界观版本 | `Outline.worldview` FK（`PROTECT`）+ 生成/保存前置校验 |
| R2 | 世界观锁定后，才可基于它创建/生成大纲 | 大纲页 AI 入口门禁（后端 400 + 前端禁用并引导） |
| R3 | 大纲有内容后，关联世界观不可修改 | 世界观是身份维度，无改绑接口 |
| R4 | 空槽位可复制其他大纲版本内容，再基于本世界观检查并修复冲突 | 复制（不落库）+ 冲突检查 SSE + 用户确认后应用 patch |
| R5 | 卷只能关联**已锁定**的大纲；卷有内容后不可换大纲（无内容可换） | 卷生成/另存校验；同一卷版本内多卷必须指向同一大纲 |
| R6 | 世界观被大纲引用 → 禁止解锁与删除 | 引用计数校验（返回明确错误 + 引用数量） |
| R7 | 大纲被卷引用 → 禁止解锁与删除 | 同上（`PROTECT` 已覆盖删除，需补解锁校验与友好提示） |
| R8 | 下游（角色/时间线/章节/随手记/知识检索）**各自选择**来源大纲，选择器**只列已锁定版本**，默认取最新锁定版本 | 后端可选参数 `outline_version_id` + 前端公共选择器组件 |

### 术语统一
- 用户可见文案统一为「**锁定**」（世界观/大纲/卷一致）。
- 字段名统一为 `is_locked`（`WorldView.is_finalized` → `is_locked`；`Outline.is_finalized` → `is_locked`；`Volume` 已是 `is_locked`）。
- 语义定义：**锁定 = 内容冻结（只读）+ 允许被下一级引用**。
- 大纲侧 4 个重叠端点收敛为 `lock` / `unlock` 两个，前端 `outline.js` 中的 `finalize` / `finalizeVersion` 一并清理。

## 4. 数据模型变更

### 4.1 Outline
- 新增 `worldview = FK(WorldView, on_delete=PROTECT, null=True, related_name='outlines')`。
- 新增约束 `UniqueConstraint(fields=['project', 'worldview', 'version'], nulls_distinct=False, name='uq_outline_project_worldview_version')`（PostgreSQL 16 + Django 5.2 支持 `nulls_distinct`）。
- `is_finalized` → `is_locked`（`RenameField`，保留原语义）。
- `version=0` 的语义由「项目级构建中草稿」变为「世界观槽位行」，`get_or_create_building(project)` 改为 `get_or_create(project, worldview, version=0)`。

### 4.2 WorldView
- `is_finalized` → `is_locked`。

### 4.3 Volume
- 「必须关联锁定大纲」「同一卷版本内 outline 一致」以服务层校验实现（不加 DB 约束，避免存量数据迁移阻塞）。

### 4.4 存量数据迁移

回填口径：**存量大纲统一归档到项目内最新的锁定世界观版本**——前端上表现为"这些历史大纲都属于当前的锁定世界观"，内容与绑定版本之间的偏差由后续「复制 + 检查修复」（R4）流程人工纠正。

- `version >= 1` 的存量大纲：`worldview` 回填为该项目**最新锁定的世界观版本**。
- 存量 `version=0` 行：同样回填最新锁定世界观，从而天然成为该世界观槽位的槽位行（每个项目只存在一条 v0 行）。
- **项目没有任何锁定世界观时**：`worldview` 保持 `NULL`，归入「未绑定（历史）」伪分组 —— 只读、可删除、**可作复制源**，不可继续生成/锁定；用户先锁定世界观，再通过复制 + 修复把内容落到新槽位。
- `is_finalized` 状态原样保留：存量已锁定的大纲回填后即可被卷正常引用，R6/R7 引用检查对它们同样生效。

迁移报告输出：回填数量 / 落入未绑定伪分组的数量 / 冲突中止项。

迁移序列（单次发布内完成，避免中间态）：

1. 新增 `Outline.worldview`（`null=True`，暂不建约束）。
2. `RenameField`：`WorldView.is_finalized` → `is_locked`、`Outline.is_finalized` → `is_locked`（保留原数据，无回填）。
3. 存量回填：按上文口径写入 `worldview`（无锁定世界观的项目保持 NULL）；输出回填/未绑定数量报告。
4. 建唯一约束：先扫 `(project, worldview, version)` 重复项（回填后同项目多条大纲会落到同一世界观，需确认版本号无重复），重复则中止并打印冲突记录，人工处理后重跑。
5. 代码侧切换到新口径：`get_or_create_building(project)` → `get_or_create(project, worldview, version=0)`。

回滚：撤销 `RenameField` + 置空新字段 + 删除约束即可；回填只写 `worldview` 一列，不做破坏性改写。

## 5. 后端接口变更

### 5.1 世界观
- `lock`：不变。
- `unlock` / `delete`：新增引用检查 —— 被任意未删除大纲引用时拒绝，错误信息含引用数量（如「已被 2 个大纲版本引用，无法解锁」）。

### 5.2 大纲
- 生成（`ApiChatOutlineView`）：入参增加 `worldview_id`；校验该世界观存在且 `is_locked=True`；槽位行写入 `worldview`。
- 保存（`ApiSaveOutlineView`）：
  - 槽位行原地升级：`version` 取项目内下一个全局版本号。
  - `new_version=true`（另存）：新建版本行，校验「当前版本已锁定则禁止」。
- 版本列表（`ApiOutlinesView`）：默认按 `worldview_id` 分组返回；过滤掉 `version=0 且 content 为空` 的槽位行；返回项标注 `worldview_version` / `worldview_id`。
- 新增「复制来源列表」接口：返回项目内全部版本（含伪分组），字段含 `id / version_number / worldview_version(nullable) / is_locked / content_length`。
- 新增「冲突检查」SSE 接口：入参 `worldview_id` + 源大纲内容（或 `source_outline_id`），输出 patch 列表 + 逐条 reason，**不落库**。
- 锁定/删除：新增「被卷引用则禁止解锁」校验；收敛 finalize/lock 端点。

### 5.3 卷
- 生成：`outline_version_id` 必须 `is_locked=True`，否则 400。
- 另存版本：目标版本下**任意卷 content 非空**时禁止更换 `outline`；空版本允许。
- 服务层统一校验：同一 `(project, version)` 下 `outline_id` 唯一。

### 5.4 端点变更清单

| 端点 | 变更 |
|-----|------|
| `worldviews/versions/<id>/unlock/` | 修改：被未删除大纲引用时拒绝（含引用数量） |
| `worldviews/versions/<id>/delete/` | 修改：被引用时拒绝 |
| `outline/chat/` | 修改：新增 `worldview_id` 必填 + 锁定校验 |
| `outline/versions/save/` | 修改：槽位行原地升级 / 另存新建两条路径 |
| `outline/versions/` | 修改：按世界观分组、过滤槽位行、返回世界观标注 |
| `outline/latest/` | 修改：语义改为「当前世界观槽位」，**前端调用点需逐个确认** |
| `outline/versions/finalize/`、`outline/finalize/` | 废弃，统一到 `outline/lock/` |
| `outline/copy-sources/` | 新增：复制来源列表 |
| `outline/conflict-check/` | 新增：冲突检查 SSE |
| 卷生成 / 另存版本接口 | 修改：校验锁定大纲、空版本才可换大纲 |
| `outline/unlock/`、`outline/delete/` | 修改：被卷引用时拒绝 |

## 6. 取词与检索口径

- `format_worldview_context(project, worldview=None)`：显式传入则按该版本取词，否则回退「最新锁定版本」。
- 下游接口（角色生成、时间线、章节生成/校验、随手记润色、知识检索）增加可选 `outline_version_id`：解析为「大纲 → 其绑定世界观版本」，再传给检索的 `worldview_version` 过滤器（检索器已支持）。
- `resolve_default_version_filters(project)` 的默认口径由「最新已定稿世界观」调整为「各下游显式传入的大纲所绑定的世界观版本」，未传时回退最新锁定。
- 前端：新增公共组件 `OutlineSourceSelect.vue`（各下游页面头部复用），**只列已锁定大纲版本**，选择结果持久化到对应 Pinia store。
- 大纲向量 `metadata` 增加 `worldview_version`（`apps/knowledge/indexer.py`），便于按世界观维度排查与后续收窄；主过滤条件仍是 `outline_version_id`。

## 7. 前端改造

- `OutlineView.vue`：头部两级下拉（世界观锁定版本 → 该槽位下的大纲版本）；世界观下拉列出全部已锁定版本并标注该槽位是否已有大纲；无锁定世界观时，AI 入口禁用并引导「请先锁定世界观」；空槽位展示「复制其他版本内容」按钮 + 来源下拉；复制后提供「检查并修复冲突」入口。
- 冲突检查结果以**逐条差异卡片**呈现（复用 `utils/diff.js:computeMarkdownDiffGroups` + `MarkdownRenderer` 的 diff 模式），每条支持「应用 / 忽略」；应用后编辑器进入**未保存状态**，仍需点「保存」才落库。
- `VolumeView.vue`：大纲版本下拉只列 `is_locked=True` 的版本，并标注其世界观版本；版本已有内容时禁止更换来源大纲。
- `WorldviewView.vue`：解锁/删除时展示引用提示；文案统一为「锁定」。
- `VersionSidebar.vue` / 各下游页面：术语与选择器统一。
- 全局提示：当存在比当前大纲绑定版本更新的锁定世界观时，提示「当前大纲基于世界观 vN，已有 vM 锁定」，引导进入 R4 流程。

## 8. 冲突检查与修复（LLM 场景）

- 场景 key：`outline_conflict_check`（下划线，登记于 `apps/prompt/scenes.py:SCENE_SPECS`）。
- 提示词：`apps/outline/prompts.py` 新增常量，key `outline.conflict_check`（点号，登记于 `apps/prompt/registry.py`，占位符只认小写标识符）。
- 输入：源大纲全文 + 目标世界观全文 + 项目题材。
- 输出：`patch_list`（`old_snippet` / `new_snippet` / `reason`），复用 `validate_patch_data` 与既有 patch 应用逻辑；无 patch 表示无冲突。
- 传输：`llm_sse_response` + `stream_structured`（chunk 进思考区，complete 给最终内容）。
- `max_tokens`：16384（大纲极长时可提到 32768），登记到场景配置。
- 边界：世界观中无对应设定时，输出标记为冲突的 patch 并在 reason 说明；用户可逐条忽略；全部结果**均不落库**。

## 9. 测试与覆盖率

受影响文件（需同步调整）：`worldview/tests/test_views.py`、`outline/tests/test_views.py`、`volume/tests/test_volume.py`、`knowledge/tests/*`、`project/tests/test_views.py`、`chapter/tests/test_api_helpers.py`、`characters/tests/*`、前端 `WorldviewView.vue` 相关。

新增测试重点：

- 存量回填：项目有锁定世界观时正确回填、无锁定世界观时保持未绑定、重复项中止与复跑。
- 槽位行：惰性创建、首次保存原地升级、另存新建、空行不入版本列表。
- 门禁：无锁定世界观禁止生成；卷只能选锁定大纲；有内容卷版本禁止换大纲。
- 引用完整性：世界观被引用禁止解锁/删除；大纲被卷引用禁止解锁。
- 复制：跨世界观与同世界观复制、来源列表过滤、复制不落库。
- 冲突检查：patch 解析、空结果、LLM mock 失败路径。
- 检索/取词：显式版本参数生效、默认可回退。

覆盖率门槛：单接口 ≥ 80%，单文件 ≥ 90%，整体 ≥ 80%。

## 10. 分期与验收

| 阶段 | 内容 | 验收标准 |
|-----|------|---------|
| P1 | 数据模型与约束：`Outline.worldview`、槽位行口径、唯一约束、字段改名 `is_locked`、存量数据回填 | 存量大纲回填至最新锁定世界观（无锁定世界观的项目归入未绑定伪分组）；重复项中止并可复跑；全量测试通过 |
| P2 | 后端门禁：世界观解锁/删除引用检查；大纲生成前置校验；卷生成/另存校验；端点收敛 | 违反规则的请求返回明确 400；既有合法流程不受影响 |
| P3 | 取词与检索口径：`format_worldview_context` 支持显式版本；下游接口可选参数；默认过滤调整 | 下游选择不同来源大纲时，注入的世界观版本随之变化 |
| P4 | 复制 + 冲突检查：来源列表接口、检查 SSE、提示词登记与场景配置 | 复制不落库；检查结果可逐条确认后应用；无 patch 时正确提示无冲突 |
| P5 | 前端：两级下拉、空态引导、复制与检查入口、锁定标注、下游选择器、文案统一 | 浏览器实操全链路走通（含未锁定世界观的禁用态） |
| P6 | 测试与覆盖率补齐 | 单文件 ≥ 90%，整体 ≥ 80% |

## 11. 风险与备注

1. **存量内容与绑定世界观的偏差**：存量大纲回填到最新锁定世界观后，其正文可能与该世界观不符（这正是回填口径的已知代价，靠 R4 复制 + 检查修复纠正）；建议大纲页对这类历史版本给出「可能需重新校对」提示（可选，P5 决定）。
2. **「未绑定（历史）」伪分组的触发条件**：现在只在「项目尚无任何锁定世界观」时出现，前端分组展示需覆盖该状态；一旦项目锁定首个世界观，回归后应引导用户把这些历史大纲复制到新槽位。
3. **唯一约束与并发**：`UniqueConstraint` 落地前，`get_or_create` 在多标签页并发下可能创建重复槽位行，需配合事务与 `select_for_update` 或捕获 IntegrityError。
4. **多套锁定大纲并存**：下游各自选择时，若用户忘记切换，可能拿到非预期的一套；依赖前端展示当前来源标注来缓解。
5. **字段改名影响面**：后端 22 个文件 142 处、前端 4 个文件 20 处（含测试与迁移），需一次性改完并回归。
6. **回填后的存量卷**：存量大纲回填后即受 R6/R7 约束，其解锁会被引用检查拦截（符合预期）；仅在「项目无锁定世界观」时，存量卷仍可能指向未绑定大纲，建议在卷页面标注「来源大纲未绑定」。
7. **`outline/latest/` 语义变更**：现有前端 `outlineApi.getLatest` 的调用点需逐个确认，避免槽位行被当成正式版本展示或参与下游取词。