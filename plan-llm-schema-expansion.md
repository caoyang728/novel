# 方案：全站 LLM 调用点盘点 + JSON Schema 分批补全 + 前端死代码核验

> 决策定稿（2026-09-25）：
> - **背景**：`agent/` 已落地统一 JSON 约束注入机制（见 `plan-llm-structured-output.md`），
>   schema 扩展点已就绪，世界观 / 大纲 / 卷结构 / 角色抽取已挂 schema + 思考模式。
> - **本期（本文档）只做「盘点 + 改造计划」，不一次性实现**：按用户要求先写成 plan。
> - **结论前瞻**：**text 场景一律不需要 schema**（正文类自由文本，加 JSON schema 是负优化）。
> - **新增：前端调用点核验**——逐点对照前端 URL，识别后端死代码（详见第 2 节 + 死代码结论）。
> - **彻底重构原则**（沿用）：改调用点 / 测试 / 契约都可以，不写兼容 shim，可改 `response_format` 契约。

## 1. 目标

1. 盘点全站 LLM 业务调用点（后端视角）：json/text、schema、思考、改造状态。
2. 为每个调用点标注**前端触发 URL 与前端是否活跃**，识别后端死代码。
3. 为剩余 JSON 场景分批补 `json_schema`，降低 `json_parse` / `validate_failed`。
4. 清理死代码（前端无人触发的后端 LLM 视图）。
5. text 场景保持不动。

## 2. 现状：全站 LLM 调用点统计表（含前端调用点 / 活跃判定）

> 通用说明：
> - **schema**：`get_llm_client(json_schema=...)` 显式传 provider schema；未传的 JSON 调用在 provider
>   支持时自动落 `json_object` 档。
> - **思考级别**：来自场景默认 `default_thinking` 或调用点显式 `thinking=`；未登记/未传 = 不注入。
> - **改造状态**：✅ = JSON 已挂 schema；🔧 = JSON 已走 `stream_structured` 容错，未挂 schema；— = text 无需。
> - **前端活跃**：`文件:行 (URL)` = 后端 URL 的真实前端入口；`❌死代码` = 前端无任何调用。

### 世界观 (apps/worldview)
| 视图 | 场景 | 用途 | 返回 | Schema | 思考 | 状态 | 前端调用点(URL/活跃) |
|---|---|---|---|---|---|---|---|
| `ApiChatWorldviewView`(stream) | `worldview_build` | 世界观构建 | JSON | ✅ `WORLDVIEW_BUILD_SCHEMA` | none | ✅ | `WorldviewView.vue:911` (`/worldviews/stream/`) ✅ |
| `ApiWorldviewFactionExtractView` | `worldview_chat`（`worldview_faction_extract`） | 提取阵营索引 | TEXT | 无 | — | ⚠️ | **`/worldviews/factions/extract/` ❌死代码** |

### 大纲 (apps/outline)
| 视图 | 场景 | 用途 | 返回 | Schema | 思考 | 状态 | 前端调用点(URL/活跃) |
|---|---|---|---|---|---|---|---|
| `ApiChatOutlineView` | `outline_build` | 大纲对话构建 | JSON | ✅ `OUTLINE_BUILD_SCHEMA` | medium | ✅ | `OutlineView.vue` (`/outline/chat/`) ✅ |
| `ApiOutlineConflictCheckView` | `outline_conflict_check` | 冲突检查 | JSON | ✅ `OUTLINE_CONFLICT_CHECK_SCHEMA` | — | 🔧 | `OutlineView.vue:1231` (`/outline/conflict-check/`) ✅ |

### 卷 (apps/volume)
| 视图 | 场景 | 用途 | 返回 | Schema | 思考 | 状态 | 前端调用点(URL/活跃) |
|---|---|---|---|---|---|---|---|
| 结构分析（内嵌） | `volume_structure_analyze` | 卷结构分析 | JSON | ✅ `VOLUME_STRUCTURE_SCHEMA` | low | ✅ | 无独立 URL，`generate` 链路内嵌 ✅ |
| `ApiVolumeGenerateView` | `volume_single_generate` | 单卷生成 | JSON | ✅ `VOLUME_PLAN_SCHEMA` | — | 🔧 | `VolumeView.vue` (`/volumes/<id>/generate/`) ✅ |
| `ApiVolumeOptimizeView` | `volume_single_optimize` | 单卷优化 | JSON | ✅ `VOLUME_PLAN_SCHEMA` | — | 🔧 | `VolumeView.vue` (`/volumes/optimize/`) ✅ |
| `ApiVolumeVersionChatView` | `volume_chat` | 卷对话写作 | JSON | ✅ `VOLUME_CHAT_SCHEMA` | — | 🔧 | `VolumeView.vue:1512` (`/volume-versions/<id>/chat/`) ✅ |
| `ApiVolumeVersionEvaluateView` | `volume_quality_eval` | 卷质量评分 | JSON | ✅ `VOLUME_QUALITY_EVAL_SCHEMA` | — | 🔧 | `VolumeView.vue` (`/volume-versions/<id>/evaluate/`) ✅ |

### 章节 (apps/chapter)
| 视图 | 场景 | 用途 | 返回 | Schema | 思考 | 状态 | 前端调用点(URL/活跃) |
|---|---|---|---|---|---|---|---|
| `ApiChapterSummaryGenerateView` | `chapter_outline_generate` | 幕概述（任务） | JSON | ✅ `CHAPTER_SUMMARY_SCHEMA` | — | 🔧 | `ChapterView.vue:1824` (`/chapters/summary/generate/`) ✅ |
| `ApiChapterContentGenerateView` | `chapter_content_generate` | 单章正文 | TEXT | 无 | — | — | `ChapterView.vue` (`/chapters/<id>/content/generate/`) ✅ |
| `ApiChapterVerifyView` | `chapter_verify` | 章节校验 | JSON | ✅ `CHAPTER_AUDIT_SCHEMA` | — | 🔧 | `ChapterView.vue:2188` (`/chapters/<id>/verify/`) ✅ |
| `ApiChapterVerifyFixView` | `chapter_verify` | 校验修复文 | TEXT | 无 | — | — | `ChapterView.vue:2231` (`/chapters/<id>/verify-fix/`) ✅ |
| `ApiChapterSplitView` | `chapter_split` | 章节拆分 | JSON | ✅ `CHAPTER_SPLIT_SCHEMA` | — | 🔧 | `ChapterView.vue:2303` (`/chapters/<id>/split/`) ✅ |
| `ApiChapterChatView` | `default` | 章节对话改写 | JSON | ✅ `CHAPTER_CHAT_SCHEMA` | — | 🔧 | `ChapterView.vue:2576` (`/chapters/<id>/chat/`) ✅ |
| `ApiChapterBatchVerifyView` | `chapter_scoring` | 批量校验 | JSON | ✅ `CHAPTER_BATCH_CHECK_SCHEMA` | — | 🔧 | `ChapterView.vue:2738` (`/chapters/batch-verify/`) ✅ |
| `ApiChapterBatchFixView` | `chapter_scoring` | 批量修复 | JSON | ✅ `CHAPTER_BATCH_FIX_SCHEMA` | — | 🔧 | `ChapterView.vue:2797` (`/chapters/batch-fix/`) ✅ |
| `ApiChapterReaderReviewView` | `chapter_scoring` | 读者审阅 | JSON | ✅ `CHAPTER_READER_REVIEW_SCHEMA` | — | 🔧 | `ContentManagerView.vue:452` (`/chapters/reader-review/`) ✅ |
| `character_state_extract`（内嵌） | `character_state_extract` | 角色动态状态 | JSON | ✅ `CHAPTER_STATE_EXTRACT_SCHEMA` | — | ✅ | 无独立 URL （章节内容生成后内嵌调用） ✅ |

### 角色 (apps/characters)
| 视图 | 场景 | 用途 | 返回 | Schema | 思考 | 状态 | 前端调用点(URL/活跃) |
|---|---|---|---|---|---|---|---|
| `ApiCharacterGenerateView` | `character_design` | 角色生成 | JSON | ✅ `CHARACTER_GENERATE_SCHEMA` | — | 🔧 | `CharacterView.vue` (`/characters/generate/`) ✅ |
| `ApiCharacterPolishView` | `character_polish` | 角色润色 | JSON | ✅ `CHARACTER_POLISH_SCHEMA` | — | 🔧 | `CharacterView.vue` (`/characters/polish/`) ✅ |
| `ApiCharacterCheckView` | `character_check` | 角色校验 | JSON | ✅ `CHARACTER_CHECK_SCHEMA` | — | 🔧 | `CharacterView.vue` (`/characters/check/`) ✅ |
| `ApiCharacterOptimizeView` | `character_polish` | 角色优化 | JSON | ✅ `CHARACTER_OPTIMIZE_SCHEMA` | — | 🔧 | `CharacterView.vue` (`/characters/optimize/`) ✅ |
| `ApiCharacterGenerateFromOutlineView` | `character_design` | 角色抽取(大纲) | JSON | ✅ `CHARACTER_EXTRACT_SCHEMA` | low | ✅ | `CharacterCandidateModal.vue:473` (`/characters/generate-from-outline/`) ✅ |
| `ApiCharacterGenerateFromVolumeView` | `character_design` | 角色抽取(卷) | JSON | ✅ `CHARACTER_EXTRACT_SCHEMA` | low | ✅ | `CharacterCandidateModal.vue:470` (`/characters/generate-from-volume/`) ✅ |

### 时间线 (apps/timeline)
| 视图 | 场景 | 用途 | 返回 | Schema | 思考 | 状态 | 前端调用点(URL/活跃) |
|---|---|---|---|---|---|---|---|
| `ApiTimelineGenerateView` | `timeline_generate` | 事件生成 | JSON | ✅ `TIMELINE_GENERATION_SCHEMA` | — | 🔧 | `TimelineView.vue:1479` ✅ |
| `ApiTimelineChatGenerateView` | `timeline_generate` | 时间线对话 | JSON | ✅ `TIMELINE_CHAT_SCHEMA` | — | 🔧 | `TimelineView.vue` ✅ |
| `ApiTimelineSingleOptimizeView` | `timeline_generate` | 条目优化 | JSON | ✅ `TIMELINE_SINGLE_OPTIMIZE_SCHEMA` | — | 🔧 | `TimelineView.vue:1643` ✅ |
| `ApiTimelineGenerateFieldsView` | `timeline_generate` | 字段生成 | JSON | ✅ `TIMELINE_GENERATE_FIELDS_SCHEMA` | — | 🔧 | `TimelineView.vue` ✅ |
| `ApiTimelineMergeView` | `timeline_merge` | 事件合并 | JSON | ✅ `TIMELINE_MERGE_SCHEMA` | — | 🔧 | `TimelineView.vue` ✅ |
| `ApiTimelineCheckView` | `timeline_check` | 一致性检查 | JSON | ✅ `TIMELINE_CHECK_SCHEMA` | — | 🔧 | `TimelineView.vue:1717` ✅ |
| `ApiTimelineCheckOptimizeView` | `timeline_check` | 检查修复 | JSON | ✅ `TIMELINE_CHECK_OPTIMIZE_SCHEMA` | — | 🔧 | `TimelineView.vue:1889` ✅ |

### 项目 / 随手记 / 提示词优化
| app | 视图 | 场景 | 用途 | 返回 | Schema | 思考 | 状态 | 前端调用点(URL/活跃) |
|---|---|---|---|---|---|---|---|---|
| project | `ApiTitleCandidatesView` | `default` | 书名候选 | JSON | ✅ `PROJECT_TITLE_SCHEMA` | — | 🔧 | `/projects/<id>/title/candidates/` ✅ |
| project | `ApiEnhanceDescriptionView` | `default` | 简介完善 | JSON | ✅ `PROJECT_INFO_SCHEMA` | — | 🔧 | `/projects/<id>/description-optimization/` ✅ |
| note | `ApiNotePolishView` | `note_polish` | 随手记润色 | JSON | ✅ `NOTE_POLISH_SCHEMA` | — | 🔧 | `NoteView.vue:439` (`/notes/polish/`) ✅ |
| prompt | `PromptOptimizationService.generate_candidates_only` | `prompt_optimize_generate` | 变体 / 进化变体生成 | JSON | ✅ `PROMPT_VARIANT_GENERATE_SCHEMA` / `PROMPT_EVOLUTION_GENERATE_SCHEMA` | — | ✅ | 优化任务内部 ✅ |
| prompt | `PromptOptimizationService.evaluate_baseline` | `prompt_optimize_score` | 优化评分 | JSON | ✅ `SINGLE_SCORE_SCHEMA` / `BATCH_SCORE_SCHEMA` | — | 🔧 | 优化任务内部 ✅ |
| prompt | `PromptOptimizationService.judge_selects_best` | `prompt_optimize_judge` | 评委选优 | JSON | ✅ `JUDGE_SCHEMA` | — | 🔧 | 优化任务内部 ✅ |

### 盘点汇总
> 注：第 2 节表格的 **Schema 列已按实际落地结果更新**（✅ = 已挂）；**状态列仍保留初始盘点值**（🔧 = 改造前待补）未刷新，仅作对照。实际进度以批次 A / B/C 进度注、以及「全量收尾」为准——截至 2026-09-26，所有业务 JSON 调用已全部挂 schema。
- **已用 schema（✅）**：worldview_build / outline_build / volume_structure_analyze / 角色抽取×2。
- **JSON 待补 schema（🔧）**：卷 4 + 章 5 + 角色 4 + 时间线 7 + 冲突 1 + project 2 + note 1 + prompt 2 ≈ 26。
- **TEXT 无需 schema（—）**：章正文 / 校验修复 / 变体生成 ≈ 若干。
- **死代码（前端无入口）**：`worldview_faction_extract` 1 处。
- **配置遗留（无活跃调用点，未在上表）**：`worldview_deepen` / `worldview_consistency` / `worldview_doc_*` / `volume_detail_expand` / `volume_chat_merge` —— 仅登记在 `JSON_SCENES`。

## 3. 前端调用点核验结论（死代码判定）

**方法**：对每个后端 LLM 视图的 urlpattern，在前端 `frontend/src`（views / composables / stores）grep 其 URL 片段 / 函数名，确认是否有实际调用。以下为已核验确凿事实：

| # | 后端 LLM 视图 | 判定 | 证据 |
|---|---|---|---|
| 1 | `ApiWorldviewFactionExtractView`（`worldview_faction_extract`） | **❌ 死代码** | `factions/extract` 全前端仅出现在 `api/worldview.js:32` 定义处，**无组件/视图调用** |
| 2 | `ApiCharacterGenerateFromOutlineView` **BACKEND** | ✅ 活跃 | `CharacterCandidateModal.vue:473` 手写 URL 直接调用（虽未用 `api/character.js` 封装） |
| 3 | `ApiCharacterGenerateFromVolumeView` **BACKEND** | ✅ 活跃 | `CharacterCandidateModal.vue:470` 手写 URL 直接调用 |
| 4 | `characterApi.generateFromOutline/generateFromVolume` **前端封装** | ❌ 死封装（非后端死代码） | 前端走手写 URL，绕开了这两个封装函数 |
| 5 | `worldviewApi.extractFactions` **前端封装** | ❌ 死封装（对应后端 true 死） | 见 #1 |
| 6 | 卷/章/时间线/大纲/note/project 等其余 LLM 视图 | ✅ 全部活跃 | 均有对应 `.vue` 调用（见第 2 节前端列）|
| 7 | `character_state_extract`（chapter，内嵌） | ⚠️ 无独立 URL | 需在下游确认是否仍被某章节/角色接口复用，否则删除 |

**核心结论**：
1. **唯一确认的后端 LLM 死代码 = `worldview_faction_extract`**（非伪 TEXT 需保留，而是整体无前端入口 → 应删除视图 + 提示词 + scene 登记 + 前端死封装，而非"改真 JSON"）。
2. 角色抽取后端**不是**死代码（前端虽绕过封装，但视图被真实调用）；**改判（2026-09-26）**：两个前端封装 `characterApi.generateFromOutline/generateFromVolume` 判为死封装，按软删除重命名为 `remove*`（放弃原「改用封装」方案，`CharacterCandidateModal.vue` 手写 URL 维持不动）。
3. 本次改造兼顾「text 不引入 schema」与「死代码优先清理」，避免给一个"前端根本不触发"的场景补 schema（那会白费）。

## 4. 结论：text 要不要用 schema？

**不要。** 理由：
1. `json_schema` 语义 = JSON 结构强约束，`_apply_output_constraint` 只在 `response_format==JSON` 时注入；text 走 `TextResponseParser`，不解析 JSON，挂 schema 既不生效又误导。
2. 强制 JSON 外壳会破坏正文类业务（正文 / 修复文 / 变体），造成转义膨胀与截断，纯负优化。
3. 真正该修的是"外壳类型"而不是 schema：唯一伪 TEXT 的 `worldview_faction_extract`，已核验为**死代码**，应删除而非改造。

## 5. 改造原则（每条 JSON 场景补 schema 的统一落地方式）

参照 `volume_structure_analyze` 的既有组合，每补一个场景固定四件套：
1. **schema 就近定义**：各 app `schemas.py`，strict 形态（对象 `additionalProperties: False` + 属性全 `required`；数组带 `items`；枚举/布尔字段显式约束）。
2. **调用时显式传入**：`get_llm_client(json_schema=<SCHEMA>, ...)`；不动 `llm_scenes`。
3. **`post_validate` 只补跨字段约束**：schema 管字段/类型，`post_validate` 管业务自洽（卷号连续、章号越界、patch path 合法）。
4. **守护单测**：`apps/<app>/tests/test_schemas.py` —— strict 形态、字段一致性、post_validate 全分支、provider 降级。

## 6. 分批改造清单（按收益 / 影响面，一批一个 PR）

### 批次 0 —— 死代码清理（✅ 已执行，2026-09-26；采用「软删除」而非真删）
> **软删除约定**：定义处（方法 / 类 / 常量 / 函数）加 `Remove`（Python）/ `remove`（JS）前缀重命名；调用点（url 路由 / dict 登记 / 引用）直接注释掉并写明原因；统一标记 `# remove: 死代码（原因），2026-09-26 软删除标记`。为保测试覆盖，个别被测试当夹具的登记项「只加注释不改结构」。
| # | 动作 | 状态 |
|---|---|---|
| 0a | **`worldview_faction_extract` 软删除**：`ApiWorldviewFactionExtractView`→`RemoveApiWorldviewFactionExtractView`；常量 `WORLDVIEW_FACTION_EXTRACT_PROMPT`→`REMOVE_*`；`urls.py` import + `factions/extract/` 路由注释；`scenes.py` SceneSpec、`samples.py` builder（`_remove_build_*`）+ BUILDERS 登记注释；`registry.py` / `test_registry.py` 引用同步改名；前端 `worldviewApi.extractFactions`→`removeExtractFactions` | ✅ |
| 0b | **改判**：`characterApi.generateFromOutline/generateFromVolume` 为死封装，按软删除处理为 `removeGenerateFromOutline/removeGenerateFromVolume`（**放弃**「改用封装」方案，故 `CharacterCandidateModal.vue` 手写 URL 维持不动） | ✅ 改判 |
| 0c | `character_state_extract` **确认为活跃**（章节内容生成后内嵌调用，非死代码），不删除；其 JSON 已补 `CHAPTER_STATE_EXTRACT_SCHEMA` | ✅ 作废删除动作 |
| — | **额外**：`JSON_SCENES` / `llm_scenes.py` / `config.py` 中的遗留场景（`worldview_deepen`/`worldview_consistency`/`worldview_doc_build`/`worldview_doc_chat`/`volume_detail_expand`/`volume_chat_merge`）已加 `# remove:` 注释标记（只标注不改结构，避免破坏守护测试） | ✅ |

### 批次 A —— 高影响、结构固定（优先）
| # | app | 场景 | 落点 | 说明 |
|---|---|---|---|---|
| A1 | outline | `outline_conflict_check` | `outline/schemas.py` + `validate_patch_data` | 同 `outline_build` `patch_list` 协议，可复用/派生 |
| A2 | chapter | `chapter_outline_generate`（幕概述） | `chapter/schemas.py` + 章号连续校验 | 越界重试主因 |
| A3 | chapter | `chapter_verify`（审核） | `chapter/schemas.py` + 审核规范化 | 布尔/评分字段类型错高发 |
| A4 | chapter | `chapter_scoring`（批量/审阅） | 同上 | 评分/审阅结构稳定 |
| A5 | characters | `character_generate/polish/check/optimize` | `characters/schemas.py` | 布尔字段类型错高发 |

> **批次 A 进度（2026-09-25）**：A1（outline_conflict_check）、A2（chapter 幕概述）、A3（chapter_verify 审核 + 评分）、A4（chapter_scoring 批量/审阅）+ `chapter_split`、A5（角色 generate/polish/check/optimize）已全部补 schema 并接入 `json_schema`（**均不传思考**），章节 294 测试 + 角色 230 测试 + `check_prompts` 通过。拆分 & 批量修复提示词契约已从裸数组改为 `{"chapters": [...]}` 对象包裹。见第 9 节遗留：`_OPTIMIZE_PARAM_SCHEMA` 联合类型。

### 批次 B —— 结构中等，动态较大
| # | app | 场景 | 落点 | 说明 |
|---|---|---|---|---|
| B1 | volume | `volume_single_generate/optimize/chat` | `volume/schemas.py` + `validate_plan_patch_data` | plan patch 协议已有 |
| B2 | volume | `volume_quality_eval` | `volume/schemas.py` | 评分对象数组 |
| B3 | chapter | `chapter_split` | `chapter/schemas.py` | 拆分结果数组 |
| B4 | timeline | `timeline_generate` 系列 | `timeline/schemas.py` | 事件对象数组 |
| B5 | timeline | `timeline_merge / timeline_check` | 同上 | 合并/检查结构 |
| B6 | chapter | 章节对话 `chapter_chat` | `chapter/schemas.py` | 改写协议 |

### 批次 C —— 低影响 / 内部接口
| # | app | 场景 | 落点 | 说明 |
|---|---|---|---|---|
| C1 | chapter | `character_state_extract` | 待定（与 0c 联动，若保留才补） | — |
| C2 | project | 书名候选 / 简介完善 | `project/schemas.py` | 输出小，可后置 |
| C3 | note | `note_polish` | `note/schemas.py` | 简单结构 |
| C4 | prompt | `prompt_optimize_score/judge` | `prompt/schemas.py` | 内部接口，影响隔离 |

### 批次 D —— 收尾
| # | 动作 | 说明 |
|---|---|---|
| D1 | 清理 `JSON_SCENES` / `llm_scenes.py` 配置遗留 | ✅ 已标注 dead（2026-09-26）：`worldview_deepen/consistency/doc_build/doc_chat/volume_detail_expand/volume_chat_merge` 均为 `# remove:` 注释，未改结构（守护测试依赖） |
| D2 | `test_prompt_json_guard.py` 补守护 | 新增场景若 JSON 必须带 schema（或显式豁免并注释） |
| D3 | 前端核对 | 确保所有后端 LLM 视图都有前端 api 封装调用（批次 0b 统一后） |

### 明确不做（text）
- `chapter_content_generate`（正文 / 重写）、`chapter_verify_fix`（修复文）——保持 TEXT + `ThinkStripper`，不挂 schema。
- **更正**：`prompt_optimize_generate`（变体 / 进化变体）**实际返回 JSON**（此前误记为 TEXT），已完成 schema 迁移，见下方「全量收尾」。
- `apps/prompt/management/commands/generate_test_set.py`：开发/评测用管理命令，产出样例结构随被优化提示词的 variable 而变，**无法用固定 schema 表达**，显式豁免（非业务调用点）。

### 全量收尾（2026-09-26）：所有业务 JSON 调用已 100% 挂 schema
在批次 A/B/C 之后，对全站 `ResponseFormat.JSON` / `response_format='json'` 调用点做穷尽复查，补齐此前遗漏的 3 处，至此**所有业务 JSON 调用均显式传入 `json_schema`（均不传思考）**：
| # | app | 场景 | schema | 说明 |
|---|---|---|---|---|
| 1 | chapter | `chapter_verify`（**服务层**审核，`chapter/services.py`） | `CHAPTER_AUDIT_SCHEMA` | 与视图层审核同一契约，直接复用 |
| 2 | chapter | `character_state_extract`（角色动态状态） | `CHAPTER_STATE_EXTRACT_SCHEMA` | 契约微调为 strict 合规：9 维状态**全必填**（无变化填 `""` / `[]`）；`current_story_time` 由「可 null」改为必填对象、未知用 `year=0,month=0` 哨兵；后端过滤空值 |
| 3 | prompt | `prompt_optimize_generate`（变体 / 进化变体） | `PROMPT_VARIANT_GENERATE_SCHEMA` / `PROMPT_EVOLUTION_GENERATE_SCHEMA` | 此前误记为 TEXT；按 `use_evolution` 分支传不同 schema（evolution 无 `recommended_indices`） |

> **复查口径**：`grep 'ResponseFormat\.JSON|response_format=['\''"]json'` 全仓扫源文件，逐点确认邻近 `get_llm_client(..., json_schema=...)`；`llm_sse_response(...)` 包装层的 `response_format=ResponseFormat.JSON` 属同一 client 链路，其 schema 在建 client 处已传，无需重复。
> 测试：章节 303 + prompt 290（含 schema 守护）通过；`check_prompts` 通过。

## 7. 验证标准

每个批次合并前：
1. 单测：`docker compose exec django python manage.py test apps.<app>.tests --keepdb`；`test_schemas.py` 覆盖 strict / 字段一致 / post_validate 全分支 / provider 降级。
2. `docker compose exec django python manage.py check_prompts` 通过。
3. 覆盖率：单文件 ≥ 90%。
4. 行为回归（浏览器可验）：JSON 场景流式正常，坏输出能 repair/regen；text 场景无变化；批次 0 删除 `worldview_faction_extract` 后页面无报错、角色下拉数据来源无恙（确认没有别处依赖其返回值）。

## 8. 风险与注意
- chain 风格调用（`prompt | client.runnable`）schema 注入须确认 `_constraint_kwargs` 内生效。
- 补 schema 场景若同时想开思考，须按 `volume_structure_analyze` 的 A/B 实测再定档，本期默认不开。
- **死代码清理前先全局搜返回值依赖**：删除 `worldview_faction_extract` 前确认无任何前端/后端消费其"阵营提取"结果（如角色候选的参考列表）。

## 9. 未决事项
- ~~`character_state_extract` 是否复用下游（决定 C1 保留与否）~~ ✅ 已确认活跃（章节内容生成后内嵌调用），保留并已补 schema。
- ~~`JSON_SCENES` 遗留场景删除 or 标注~~ ✅ 已标注 dead（2026-09-26，见批次 0 / D1）；**真删**仍待与历史 `TokenUsageLog` 数据交叉确认。
- **残留待决（2026-09-26 新发现）**：`worldview_doc_build` 虽无运行时 `scene=` 调用，但仍在 `apps/prompt/scenes.py`（SceneSpec）+ `apps/prompt/registry.py`（`worldview.doc_build`）+ `samples.py` 作为**提示词优化工作台**的目标登记，且被多处守护测试当夹具。属「优化层活性、运行层死」的中间态，本次未动，需单独定夺（保留 / 标注 / 移除）。
- 各 JSON schema 补完后是否顺带开思考（逐场景 A/B 后定）。
- **`_OPTIMIZE_PARAM_SCHEMA` 联合类型超标（A5/A 批次遗留，后续再商讨）**：角色优化 `optimize` 的 `params[].origin/new` 是透传值，可承载 数字/字符串/数组（relationships）等任意形态，当前用 `type: ['string','number','boolean','array','object']` 联合类型表达，超出 OpenAI strict 子集。运行时默认 DeepSeek 走 `json_object` 档忽略 schema，不触发校验；但**若切到 xiaomi/openai（强制 json_schema）会因联合类型校验失败**。候选解决方向：
  - 改优化契约，把 `origin/new` 统一字符串化（前端展示层再还原），牺牲数组形态；
  - 拆 `operations` 按 `type` 分细化 schema（modify/add 无 relationships，仅特定 type 允许数组），用 `if` / `then` 条件语法（需确认 provider 是否支持）；
  - 该场景保持「外层对象包裹保证 root 合法 + 内层联合类型仅在 strict provider 下告警」的现状，接受 DeepSeek 主环境下的静态守卫不足。
- **`VOLUME_CHAT_SCHEMA` 的 `value` 联合类型超标（B1 批次遗留，同一类问题）**：`volume_chat` patch 协议的 `patch_list[].value` 是可承载任意 JSON 的透传动态值，用 `type: [...]` 联合类型表达（不含 null）。与 `_OPTIMIZE_PARAM_SCHEMA` 同域同对策——统一字符串化 or 条件语法 or 保持现状（DeepSeek 忽略 schema）。**待上述 `_OPTIMIZE_PARAM_SCHEMA` 定案后，两者一并处理。**

> **批次 B/C 进度（2026-09-25）**：B1 volume（generate/optimize/chat + `VOLUME_PLAN_SCHEMA`/`VOLUME_CHAT_SCHEMA`/`VOLUME_QUALITY_EVAL_SCHEMA`）、B2 volume_quality_eval、B4/B5 timeline 全 7 场景（事件/对话/条目优化/字段/合并/检查/检查修复，4 处裸数组→对象包裹）、B6 chapter_chat，C2 project（书名候选裸数组→`{"titles"}`）、C3 note_polish、C4 prompt（score/judge）均补 schema 并接入 `json_schema`（**均不传思考**）。章节 297 + 卷 322 + 时间线 82 + note/project/prompt 439 + 其余 ≈843 测试通过，`check_prompts` 通过。C1 `character_state_extract` 未改（含 null 联合，见第 9 节，随 0c 联动）。