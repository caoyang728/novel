# 方案：章节数由「精确计划」改为「预估区间 + 生成前定稿」

> 决策定稿（2026-09-26）：
> - **背景**：章节数目前是**精确值**，从卷结构分析一路硬约束到章节概述生成，
>   容易把「为凑满数字水剧情 / 为压缩而砍剧情」的压力传导给模型；
>   同时 `mimo-v2.6-flash` 在「一次要 10 章」时会退化（只回 1~2 章、summary 截断，
>   见 [services.py](file:///d:/Develop/novel/apps/chapter/services.py#L2171-L2237) 的分批修复记录
>   `MAX_CHAPTERS_PER_CALL = 3`），强行凑固定章数是最主要的触发场景。
> - **用户诉求**：章节数只是预估，允许 ±20%（计划 50 章 → 40~60），
>   按幕动态（本幕预估 10 章 → 8~12），避免水剧情 / 过度压缩。
> - **本期只出文档，不改代码**。
> - **方向已对齐（用户已确认）**：弹性属于「分配」而非「生成」——
>   **章数在「本卷章节开始生成之前一次性定稿」**，生成阶段仍按定稿章数强约束。
>   不采用「逐幕生成时自由决定章数」。
> - **卷体量约束重构（2026-09-26 补定，用户已拍板）**：「每卷 ≥50」的死板规则作废——
>   真实小说的卷有长有短（短卷 30 多章、核心卷 200 多章）。改为
>   「卷叙事体量 20~300 章、拆分阈值 120 章、单故事弧上限 300 章」，
>   **删除卷数区间公式**；拆分后只要每份 20~120 章即可，**不要求均分**。详见第 9 节。
> - **彻底重构原则**（沿用）：改契约 / 改 schema / 改测试都可以，不写兼容 shim。

## 1. 目标

1. 卷结构分析（Phase 1）只产出**预估**：每卷预估章数（区间）+ 全书 `total_chapters`（估算）。
2. 单卷卷大纲（Phase 2）在**预估区间内、看着剧情定稿**该卷实际章数与各幕区间。
3. 章节概述生成（Phase 3）**沿用现有强约束机制**，只把数据源从「结构分析给的数字」
   换成「Phase 2 定稿的数字」。
4. 明确「已生成正文的卷不可再改章数」这一硬边界，避免下游重编号。

## 2. 现状：章数从哪来、被谁消费

### 2.1 三个环节

| 环节 | 产物 | 章数相关信息 | 代码位置 |
|---|---|---|---|
| Phase 1 卷结构分析 | `volumes[]`（`volume_number` / `title` / `chapter_count` / …）+ `total_chapters` | **精确**：`validate_volume_structure` 强制 `Σ chapter_count == total_chapters` | [services.py](file:///d:/Develop/novel/apps/volume/services.py#L106-L132)、[schemas.py](file:///d:/Develop/novel/apps/volume/schemas.py#L20-L50)、[prompts.py](file:///d:/Develop/novel/apps/volume/prompts.py#L22-L64) |
| Phase 2 单卷卷大纲 | `plan`（`chapter_count` + `acts[]{start_chapter_number,end_chapter_number,…}`） | **看着剧情定幕区间**（已具备"按剧情分配"的性质），但必须落在卷章数内 | [schemas.py](file:///d:/Develop/novel/apps/volume/schemas.py#L91-L156)、[views.py](file:///d:/Develop/novel/apps/volume/views.py#L54-L63) `calc_chapter_range` |
| Phase 3 章节概述生成 | `ChapterList` | **按幕强约束**：`_validate_range` 越界重试、`build_range_instruction` 写死输出条数、`pending_chapters` 按区间算缺口 | [services.py](file:///d:/Develop/novel/apps/chapter/services.py#L2108-L2125)、[services.py](file:///d:/Develop/novel/apps/chapter/services.py#L2374-L2401) |

### 2.2 关键既有机制（可直接复用）

- **全局章号游标已存在**：`split_oversized_volumes` 用 `cursor` 顺序累加 + `_rebase_volume(vol, cursor)`
  重写每卷章节区间（[services.py](file:///d:/Develop/novel/apps/volume/services.py#L1062-L1140)）。
  即「改前卷章数 → 重排后续卷区间」的能力**已经写好**，只是目前只服务于超限拆分。
- **幕体量建议区间已存在**：`MIN_CHAPTERS_PER_ACT = 5` / `MAX_CHAPTERS_PER_ACT = 15`
  （[services.py](file:///d:/Develop/novel/apps/volume/services.py#L57-L58)），只告警不拦截。
  用户举例的「10 章 ±20% → 8~12」天然落在该区间内。
- **运行时章号推导已存在**：`calc_chapter_range` 按前序卷 `chapter_count` 之和推导本卷起止
  （[views.py](file:///d:/Develop/novel/apps/volume/views.py#L54-L63)）。

### 2.3 弹性为什么不能放在「生成时」

1. **`chapter_number` 是跨模块主键**：时间线（[views.py](file:///d:/Develop/novel/apps/timeline/views.py)）、
   角色轨迹（[rebuild_trajectories.py](file:///d:/Develop/novel/apps/characters/management/commands/rebuild_trajectories.py)）、
   知识库索引（[indexer.py](file:///d:/Develop/novel/apps/knowledge/indexer.py)）都按章号引用；
   `apps/` 下 36 个文件 615 处出现该字段。生成后再定章号 = 引入连锁重编号。
2. **模型有系统性偏短倾向**：±20% 一旦下沉到生成时，会变成「合法少生成」通道
   （实测该模型在 9~10 章请求下会稳定只回 1~2 章）。
3. **续跑口径会被迫重做**：`pending_chapters` 现在按 `start/end` 算缺口，动态章号后需改为
   「幕内未完成章」，且续跑时要重算幕边界。

## 3. 目标设计

### 3.1 三个口径（术语定型）

| 口径 | 含义 | 存放 | 谁消费 |
|---|---|---|---|
| **预估区间** | Phase 1 的估算：本卷 50 → `[40, 60]` | 新增字段（见 3.3） | Phase 2 的约束边界、前端展示、Phase 1 校验 |
| **定稿章数** | Phase 2 在预估区间内敲定，**此后不再变** | 现有 `plan.chapter_count` + `acts[].start/end_chapter_number` | Phase 3 强约束、`calc_chapter_range`、时间线等下游 |
| **实际产出** | Phase 3 落库的章节数 | `ChapterList`（`volume.chapter_count` 可作统计口径） | 展示、缺口续跑 |

**要点：定稿后回到今日的「精确」语义**，即「弹性只在分配阶段体现，不在生成阶段体现」。

### 3.2 定稿时机与位置

**定稿点 = Phase 2（单卷卷大纲生成 / 优化）**，理由：

- Phase 2 本来就输出 `acts[]` 的起止章号，是**唯一同时握着剧情（goal / conflict / arc /
  turning_points）与章数**的环节，天然就是「按剧情分配章数」的地方；
- 它发生在章节概述生成**之前**，且卷是按顺序推进的（D3 门禁：卷 N 概述完成才启动卷 N+1），
  因此前卷定稿后重排后卷区间不会伤及已生成数据；
- 生成阶段（Phase 3）零改动，`_validate_range` / `pending_chapters` / 续跑口径全部保留。

> 备选（不推荐）：在章节概述任务开头加一次独立的「幕级分配」调用。多一次调用且仍要回写
> `plan`，与 Phase 2 职责重叠；除非 Phase 2 想完全不碰章数，否则没必要多一步。

### 3.3 数据结构与校验

- **Phase 1 输出**：`chapter_count` 语义改为「预估均值」，上下界由**后端派生**
  （**实施采纳方案 ii**，2026-09-26）：`min = ceil(count*0.8)`、`max = floor(count*1.2)`
  （`utils/constants.py::CHAPTER_ELASTICITY_RATIO = 0.2` → `services.py::derive_chapter_budget`）。
  **不进 schema / 不进提示词**：让模型自己算边界既不可信，也要在两处提示词里多背一份契约；
  方案 i（`chapter_count_min/max` 三字段）作废。
- **Phase 1 校验**（[validate_volume_structure](file:///d:/Develop/novel/apps/volume/services.py#L130-L165)）：
  由 `Σ chapter_count == total_chapters` 改为 `Σmin ≤ total_chapters ≤ Σmax`；
  卷号仍从 1 连续、`chapter_count` 为正整数。
  > 注意与第 8 节 #2 的区别：#2 作废的是**下游定稿后的「全书总量硬闸门」**
  > （比较定稿章数与 Phase 1 `total_chapters`）；这里的区间校验是 Phase 1 **单次 LLM 输出
  > 的自洽兜底**（拦住「各卷合计 360 却写 total=100」这类量级错乱），仍在实施范围内。
  > 每卷 20 下限**不在此处硬拒**——Stage 1 体量是软建议，仍由 views 的 `out_of_range` 只告警。
- **存放**：预估区间落到 `Volume` 的两个显式字段 `chapter_budget_min` / `chapter_budget_max`
  （**已实施**，`null=True` 表示「无预估区间」，如手工新建的空白卷），
  与「定稿章数」（`plan.chapter_count` / `Volume.chapter_count`）分开放，不混在同一层 JSON 里；
  字段只在「AI 生成卷」路径写入，定稿写回 `chapter_count` 后**不重算**（重算即自证无约束）。
- **Phase 2 校验**：定稿 `chapter_count` 必须落在 `[budget_min, budget_max]`；各幕区间首尾相接、
  覆盖全卷；Σ 幕章数 == 定稿章数。越界走**重试**（复用 `stream_structured` 三轮容错 +
  现有重试口径），不静默落库。
  **幕级不做章数区间校验**（2026-09-26 定，见第 8 节 #5）：幕是与卷同性质、力度更小的
  **剧情划分**，不按章节数划分，`10/12/12/11/5` 这类不均衡属正常；
  `_warn_acts` 的 `[MIN_CHAPTERS_PER_ACT, MAX_CHAPTERS_PER_ACT]` **维持只告警**。
- **定稿后重排**：定稿写回时调用（抽出为通用的）`reindex_volume_ranges`，把前序卷已定稿章数
  累加为游标，重写本卷及**后续未定稿卷**的区间；复用 `split_oversized_volumes` 的
  `cursor` + `_rebase_volume` 实现，不新写一套。

### 3.4 硬边界：正文保护

**已生成正文（`ChapterList.content` 非空）的卷禁止再改章数**——改号会让正文、时间线、
角色轨迹、向量索引全部错位（`split_oversized_volumes` 目前是结构阶段重排，尚未涉及正文，
所以在卷结构阶段是安全的；一旦进入章节生成就必须上锁）。

- 触发点：Phase 2 的重新生成 / 优化、卷编辑保存（`VolumeSerializer.update` 写入
  `chapter_count`）、`volume_chat` 的 `chapter_count` patch。
- 口径（**2026-09-26 定稿：完全拒绝**，见第 8 节 #1）：该卷存在正文时一律返回明确错误
  （如「该卷已有正文章节，章数已定稿，无法再调整」），**不做**「在已生成章数以内收缩」
  的中间路径——中间路径仍会移动后续章号，与「改号即错位」的初衷相悖，
  且要多维护一套口径。

## 4. 与现有硬约束的冲突清单（必须先解决）

| # | 现有硬约束 | 冲突 | 建议 |
|---|---|---|---|
| 1 | 每卷 `chapter_count` **必须 ≥ 50**（[prompts.py](file:///d:/Develop/novel/apps/volume/prompts.py#L22)） | 用户例子「50 章 ±20% → 40」直接撞 50 下限：50 章卷只能向上浮动到 50~60，向下弹性被吃光 | 把「每卷 ≥50」改为**均值下限**（预估均值 ≥50、弹性下限可到 40），或显式接受「50 章卷只向上浮动」。**推荐前者**：50 是「生成单元 / 故事弧」体量规则，不是剧情规则 |
| 2 | 各卷 `chapter_count` 之和**严格等于** `total_chapters` | 区间化后不再是等式 | 改区间包含（见 3.3） |
| 3 | 卷数区间 `[ceil(total/300), ceil(total/50)]`（[prompts.py](file:///d:/Develop/novel/apps/volume/prompts.py#L24)） | 依赖精确 total | 按 total 区间重算上下界（`ceil(total_min/300)` ~ `ceil(total_max/50)`），或改为按每卷区间推导 |
| 4 | `MAX_CHAPTERS_PER_VOLUME = 100` 拆分兜底（生成单元上限） | 该上限的立论是「一次 LLM 调用产出全部章节概述」，**分批修复后已不成立**（现为每批 ≤3 章） | 语义改判：它现在的真实作用是「幕结构体积安全线」，须对齐拆分阈值 **120**（见第 9 节）；否则会把拆完的 100~120 章子卷拒掉 |

> 上表 #1 / #3 / #4 的最终结论已由第 9 节（卷体量约束重构）覆盖并**取代**：
> 下限取 **20**（不是「均值下限 50」）、卷数区间公式**删除**、`MAX_CHAPTERS_PER_VOLUME`
> 对齐 **120**。以第 9 节为准。

## 5. 改动清单（实施期使用，本期不执行）

1. **卷提示词**（[prompts.py](file:///d:/Develop/novel/apps/volume/prompts.py)）：
   Phase 1 段把「精确章数」表述改为「预估 + ±20% 区间」；体量数字改 **20~300**、
   **删除卷数区间公式段及其自检项**（只留「卷数 ≥ 大纲剧情阶段数」）、
   **并删除全部与拆分 / 120 /「（上）（中）（下）」相关的指令与自检项**
   （拆分整体移交 Stage 2，Stage 1 提示词只谈叙事）；
   Phase 2 段显式声明「在预估区间内按剧情定稿，不要为凑数注水 / 不要为压缩砍剧情」，
   并声明「**幕是与卷同性质、力度更小的剧情划分**，按剧情段落切，不按章节数均分，
   幕章数不均衡属正常」（见第 8 节 #5）。
2. **卷 schema**（[schemas.py](file:///d:/Develop/novel/apps/volume/schemas.py)）：
   **字段不变**（实施采纳方案 ii，±20% 边界由后端派生，不进 schema）；仅在模块 docstring
   记录区间口径与校验位置。为 Phase 2 定稿区间加守护单测（P2）。
3. **卷 services**（[services.py](file:///d:/Develop/novel/apps/volume/services.py)）：
   新增 `derive_chapter_budget(count)`（±20% 区间派生，`CHAPTER_ELASTICITY_RATIO`）；
   `validate_volume_structure` 改区间校验；`_rebase_volume` / `cursor` 抽为通用重排函数
   （**实施为 `reindex_volume_ranges` + `_rebase_range_text`**）；
   定稿写回 + 后卷重排入口；`_warn_acts` **维持只告警**（幕级不设章数硬约束，见第 8 节 #5）。
   配套：`Volume.chapter_budget_min/max` 两个字段 + 迁移 0011（P1 已完成）、
   `VolumeSerializer` 加字段、views 的 Phase 1 落库循环写区间、
   **`volume_to_dict` 透出 `chapter_budget_min/max`**（前端区分预估 / 定稿语义）。
   P3 正文保护（`has_generated_content` / `check_chapter_count_changeable`）
   **落在本层**而非 `VolumeSerializer.update`：`update_volume` 的唯一调用方是
   `save_version_overwrite`，护栏放这里可保持既有 `(ok, err_msg)` 契约、不破坏 409 口径。
4. **卷 views**：`calc_chapter_range` 口径确认（继续用前序卷定稿章数累加，等价于游标）；
   Phase 2 生成/优化的请求与回写链路接入定稿校验。
5. **章节 services**：`_check_outline_count_limit` 的阈值随常量自动对齐到 **120**，
   仅需同步错误文案（不再提「（上）（中）（下）三个生成单元」）；其余**无逻辑改动**，
   确认数据源为定稿区间；`pending_chapters` / `_validate_range` **不改**
   （「幕内即时浮动」已取消，见第 8 节 #5 与第 6 节 P4）。
6. **前端**：**无新增交互**（2026-09-26 定，见第 8 节 #3）——卷 / 拆分 / 幕是一次性、
   按顺序生成的，既有「AI 生成卷」入口即定稿时刻。
   仅补一处**文案语义**：`chapter_count` 在 Phase 1 是预估、Phase 2 定稿后被改写，
   故 `VolumeView.vue` 新增 `chapterCountLabel`（有有效区间且 `plan` 为空才显示
   「预估 N 章」，否则「N 章」）；编辑弹窗标签 `editCountLabel` 同理（「预估章节数」/
   「定稿章节数」）；清空 / 删除弹窗的「预估章节数保留」改为「章节数保留」。
   generate / optimize 的 `complete` 事件补 `chapter_count`，供列表即时刷新。
7. **提示词注册表**（`apps/prompt/registry.py`）：新增/修改的提示词按约定登记
   （`key` 点号格式、`variables` 声明、评分类标 `editable=False`），并过 `check_prompts`。
8. **新增 Stage 2 拆分提示词 + schema**：Stage 2 专用提示词（输入 = 单卷概述 +
   全书大纲上下文 + 该卷全局章号区间；输出 = `{"volumes": [...]}`，每项
   `{title, chapter_count, description, summary}`，明确「每份 20~120、按叙事断点、
   不要求均分、禁止数字后缀、不要自行写章节范围」）；新增 `VOLUME_SPLIT_SCHEMA`（strict）
   + `post_validate` 校验（份数 2~3 / 每份 20~120 / 份数和 == 原章数 / 卷名唯一）+ 守护单测；
   按上一条约定登记进 `registry.py`。
   （**输出用 root 对象而非裸数组**：strict 模式要求 root 为 object；且可复用
   `parse_analysis_json` 的 `.get('volumes')` 与 `preferred_keys`。）
9. **`split_oversized_volumes` 重构**（[services.py](file:///d:/Develop/novel/apps/volume/services.py#L1060-L1140)）：
   改为「Stage 2 LLM 拆分（主）→ 失败降级 `_compute_split_counts` 均分 → 统一
   `_rebase_volume` 重排章号」；`_split_suffixes` 仅 fallback 路径使用；
   >300 章硬拒前移到 Stage 1 校验；逐卷发 `status` 事件报告拆分进度。

## 6. 分期实施步骤

| 期 | 内容 | 验证标准 |
|---|---|---|
| **P0** ✅ | 卷体量约束落地：常量（120 / 300 / 20）+ Stage 1 提示词瘦身（20~300、删拆分与卷数公式）+ `_check_outline_count_limit` 文案对齐 + >300 硬拒 | 单测覆盖 >300 硬拒与 20 下限告警；`volume_structure_analyze` 真实跑一次，卷数 ≥ 剧情阶段数、无 >300 章卷。**已完成**：978 例全绿、真实跑通 5 卷 / 300 章 |
| **P0b** ✅ | Stage 2 LLM 拆分：拆分提示词 + `VOLUME_SPLIT_SCHEMA` + `split_oversized_volumes` 接入 `splits` + 三层降级 + registry 登记 | 三层降级各有一条单测；一份 200 章真实卷拆出的子卷每份 20~120、份数和 == 200、章号首尾相接。**已完成**：真实拆出 70+70+60 |
| **P1** ✅ | Phase 1 区间化：常量 + `derive_chapter_budget` + 区间校验 + 预估区间落库（模型 + 迁移 0011 + serializer + views）+ 提示词「预估」口径 | 单测覆盖区间校验全分支；真实项目跑一次卷结构，`Σmin ≤ total ≤ Σmax` 成立。**已完成**：volume 388 例全绿（volume+chapter+prompt 共 987 例）；services 98% / views 94% / schemas 100%；真实跑（项目 67、大纲 89、mimo-v2.6-flash）得 5 卷 `[50,60,65,65,60]`、`total=300`、`Σmin=240 ≤ 300 ≤ Σmax=360`，0 轮修复，无越界卷 |
| **P2** ✅ | Phase 2 定稿：定稿校验 + 写回 + 后卷重排（复用游标） | 定稿章数必落区间；按顺序推进 N 卷后，各卷区间首尾相接无重叠无遗漏。**已完成**：`validate_finalized_plan` 作 `post_validate`（generate 闭包携带 `start_chapter` + 区间；optimize 由 `chain` 改 `messages + structured=True`）；`reindex_volume_ranges` 按 cursor 重写本卷 + 后继未定稿卷的 `summary` 区间（已定稿后继卷 skipped、无声明不补写、幂等） |
| **P3** ✅ | 正文保护（**完全拒绝**）+ 文案 | 有正文的卷改 `chapter_count` 一律被拒（含卷编辑保存、Phase 2 重生成/优化、`volume_chat` patch 三条入口），有明确错误文案。**无前端改动**。**已完成**：新增 `has_generated_content` / `check_chapter_count_changeable`（`ChapterList.content` 非空且未软删即视为已有正文）；`save_version_overwrite` 落库前整版拒绝（未提交 `chapter_count` / 提交同值不算「改」）；generate / optimize 入口 400；`volume_chat` 在 `_apply_plan_response` 内按组丢弃改章数的 patch（其余 patch 照常生效、丢弃数计入 `edits_total`）。`has_generated_content` 落在 services 层（而非 §5 写的 `VolumeSerializer.update`），以保持既有 `(ok, err_msg)` 契约（`update_volume` 唯一调用方即 `save_version_overwrite`） |
| **P4** ❌ **取消** | ~~幕内即时浮动（折中方案）~~ | 2026-09-26 定：幕级不均衡属正常、不做幕级约束（第 8 节 #5），且卷/拆分/幕一次性顺序生成（#3），无需幕内即时浮动 |
| **收尾** ✅ | 三项遗留完善：① 删掉 generate 外层**不可达**的「结构不完整」重试分支；② 前端「预估 N 章」按定稿态改文案 + complete 补 `chapter_count`；③ P3 护栏落点与 §5 对齐 | ① 覆盖率缺口收敛（该分支原为唯一未覆盖点之一）；② `chapter_budget_min/max` 随 `volume_to_dict` 下发，列表 / 详情 / 编辑弹窗三处文案随 `plan` 是否为空切换「预估 / 定稿」；③ §5 已更正实施落点。**已完成**：432 例全绿，services 99% / views 94% / schemas 100%，`vite build` 通过 |

## 7. 测试与覆盖率要求

- 单接口 / 单方法 ≥ 80%，单文件 ≥ 90%（沿用项目规范）。
- 必补守护单测：
  - `validate_volume_structure` 区间校验全分支（含 `total` 恰好落在 min / max 边界）；
  - Phase 2 定稿越界 → 触发重试而非落库；
  - 重排幂等性：同一份定稿数据重复执行重排结果不变；
  - 正文保护：有 `content` 的卷改章数被拒；
  - 提示词守护：区间口径文案存在（对齐现有 `test_prompts.py` 风格）。
- 端到端：选一个真实项目，确认「预估区间 → 定稿 → 全卷章节数落在定稿值内、无缺号无截断」。

## 8. 风险与待定项（2026-09-26 用户已全部拍板）

| # | 议题 | 结论 | 对后续实施的影响 |
|---|---|---|---|
| 1 | 正文保护的边界 | **完全拒绝**：卷内存在正文（`ChapterList.content` 非空）时，禁止再改该卷 `chapter_count`，返回明确错误 | P3 只实现「拒绝」一条路径，不做「在已生成章数以内收缩」 |
| 2 | 全书总量硬闸门 | **不做**：不校验全书合计是否落在 `total_chapters ±20%` 内 | 本文件所有「总量校验」条目作废 |
| 3 | Phase 2 与乱序生成 | **无此场景**：卷 / 拆分 / 幕是**一次性、按顺序生成**的，前端不提供乱序生成或单独定稿入口 | 不做「后卷定稿前置检查」；重排只需按顺序游标推进；**本期无前端改动** |
| 4 | `MAX_CHAPTERS_PER_VOLUME` 语义过期 | **更新，不删除**（见下方依据） | 语义改判为「Stage 2 拆分阈值 / 幕结构体积安全线」，6 处活引用全部保留 |
| 5 | ±20% 的粒度 | **只在卷级**：卷级 `chapter_count` 受 ±20% 约束；**幕级不均衡属正常**——幕是与卷同性质、力度更小的**剧情划分**，不按章节数划分、不做幕级区间校验 | 删除幕级 `[MIN_CHAPTERS_PER_ACT, MAX_CHAPTERS_PER_ACT]` 硬校验（`_warn_acts` 维持只告警）；P4「幕内即时浮动」**取消** |

### 8.1 #4 依据：`MAX_CHAPTERS_PER_VOLUME` 的 6 处活引用（删除即链路瘫痪）

| 引用点 | 作用 |
|---|---|
| [services.py](file:///d:/Develop/novel/apps/volume/services.py#L1128) `oversized_volume_indexes` | Stage 2 **触发判定**（>120 才拆） |
| [services.py](file:///d:/Develop/novel/apps/volume/services.py#L166) `validate_volume_split` | 子卷**每份上限**（否则会拆出仍需再拆的卷） |
| [services.py](file:///d:/Develop/novel/apps/volume/services.py#L1055-L1062) `_compute_split_counts` | 兜底均分的**份数推导** |
| [services.py](file:///d:/Develop/novel/apps/volume/services.py#L1216) `split_oversized_volumes` | 逐卷拆分入口判定 |
| [views.py](file:///d:/Develop/novel/apps/volume/views.py#L144) Stage 2 进度文案 | 用户可见提示 |
| [chapter/services.py](file:///d:/Develop/novel/apps/chapter/services.py#L1448) `_check_outline_count_limit` | 存量数据 / 手改章数的兜底拦截 |

它原立论（「一次 LLM 调用产出全部章节概述的生成单元上限」）已随概述分批化
（`MAX_CHAPTERS_PER_CALL = 3`）失效，现语义是「**Stage 2 拆分阈值 + 幕结构体积安全线**」
（幕结构至今仍是单次调用产出全卷 `acts[]`，见 9.1）。

## 9. 卷体量约束重构（2026-09-26 补定，用户已拍板）

### 9.1 实测依据：截断发生在「卷大纲」，不在「章节概述」

查库实测 `plan`（卷大纲）体积：

| 卷章数 | 幕数 | plan JSON 体积 | 密度 |
|---|---|---|---|
| 50 | 5 | 5.6k ~ 8.5k 字符 | ~150 字符/章，~1.5k 字符/幕 |
| 84 | 7 | **11,758 字符** | 140 字符/章，1,680 字符/幕 |
| 8 | 3 | 3,255 字符 | ~1,085 字符/幕 |

按 ~150 字符/章线性外推（`max_tokens = 32768`）：

| 卷章数 | 幕数（≈12 章/幕） | plan 体积 | 判定 |
|---|---|---|---|
| 100 | 9 | ~15k | 安全 |
| **120** | 10 | ~17k | 安全（新拆分阈值） |
| 150 | 13 | ~22k | 临界 |
| 200 | 17 | ~30k | 危险 |
| 300 | 25 | ~45k | 必然截断 |

**结论**：章节概述侧已按 3 章/批解耦（200 章 = 67 批，能跑完），
`MAX_CHAPTERS_PER_VOLUME = 100` 的原始立论（「一次调用产出全部概述」）**已过期**；
唯一仍未解耦的是 **Phase 2 卷大纲（幕结构）**——它至今仍是一次调用产出全卷 `acts[]`，
体积与卷章数线性相关。**「上/中/下」当前真正保护的就是这一环。**

### 9.2 决策表

| 项 | 原值 | 新值 | 说明 |
|---|---|---|---|
| 卷叙事体量下限（Stage 1，**软建议**） | 50 | **20** | 覆盖「30 多章的短卷」；**只告警不硬拒**，避免把略不完美的划分升级为生成失败 |
| 拆分后子卷下限（Stage 2，**硬校验**） | 50 | **20** | 拆分是纯工程操作，无叙事理由产出 3~5 章的块 |
| 拆分触发阈值 | 100 | **120** | 凡 >120 章的卷**必经 Stage 2**（不是「兜漏网」） |
| 拆分后每份体量 | 均分且每份 ≥50 | **20 ~ 120，不要求均分** | 分工见 9.3：非均拆由 AI 在 **Stage 2** 按叙事断点完成（Stage 1 不碰拆分） |
| 单故事弧上限 `MAX_CHAPTERS_PER_STORY_ARC` | 300 | **300（不变）** | 300 × 3000 字 ≈ 90 万字；**>300 章直接要求重新生成卷结构** |
| 卷数区间公式 `[ceil(total/300), ceil(total/50)]` | 有 | **删除** | 只留「卷数 ≥ 大纲剧情阶段数」；体量只作软约束 |
| 拆分均分下限 `MIN_CHAPTERS_PER_VOLUME` | 50 | **20** | 兜底均分路径同步放宽（原 50 会否决用户接受的 30/31 章子卷） |

### 9.3 拆分分工：LLM 按剧情拆（主）→ 代码均分（兜底）

「不要求均分」的落地方式——**LLM 决定怎么切，代码只重排章号**：

- **LLM 侧（Stage 2，主力）**：对每个 >120 章的卷**各调用一次**，输入该卷概述 +
  全书大纲上下文 + 该卷全局章号区间，输出 2~3 个子卷，**每份 20~120 章、按叙事断点、
  不要求均分**——用户举的「120+30 / 80+70 / 100+50 / 110+90 / 119+31」由此产生。
- **Stage 1 完全不提拆分**（2026-09-26 翻转定稿）：Stage 1 只负责「按剧情阶段划分卷 +
  概估章数（20~300）」，提示词里**不出现 120、不出现拆分、不出现（上）（中）（下）**。
  理由：一旦 Stage 1 看到 120 这个工程数字，LLM 大概率会遵照执行，
  **为凑 ≤120 而压缩或强行切断剧情**——这与「为凑章数水剧情」是同一种病。
  叙事划分不应被工程数字污染。
- **代码侧（`split_oversized_volumes`，Stage 2 失败后的 fallback）**：仅当 Stage 2 的 LLM
  重试后仍不合规时触发。
  此时没有剧情断点信息，只能均分（`_compute_split_counts`）——均分天然满足 ≤120
  （`parts = ceil(n/120)`，每份为 `n/parts` 或其 +1）。**保留均分作为 fallback，不删除。**

**两个下限的语义仍必须分开**（数值本轮都取 20，但引用位置不同）：

- [views.py](file:///d:/Develop/novel/apps/volume/views.py#L899-L905) 的 `out_of_range`：判**卷叙事体量**是否越界 → 用新下限 **20**；
- [services.py](file:///d:/Develop/novel/apps/volume/services.py#L1020) 的 `_compute_split_counts`：判**兜底均分每份**是否够大 → **50 → 20**。
  （原 50 会否决用户明确接受的 30/31 章子卷；且在 MAX=120 下均分结果最小为 60，
  该检查本就不可达。）

**提示词里现有的一条要删**（[prompts.py](file:///d:/Develop/novel/apps/volume/prompts.py#L36)）：
Stage 1 的「禁止『100 章 + 3 章』这类不均衡拆分」**整条删除**——Stage 1 不再谈拆分。
「每份 20~120 章、可按叙事断点非均分（如 120+30、80+70）、放弃『必须均衡』」这句
写进**新增的 Stage 2 拆分提示词**，把「不均衡」的否决权交给「**每份 ≥20**」这条硬下限。

### 9.4 连带一致性（必改，否则互相打脸）

1. **`_check_outline_count_limit` 必须同步**（[chapter/services.py](file:///d:/Develop/novel/apps/chapter/services.py#L1440-L1452)）：
   它用 `MAX_CHAPTERS_PER_VOLUME = 100` 拦截「待生成 >100 章」。拆分阈值定为 120 后，
   **这个 100 会把拆完的 100~120 章子卷直接拒掉**。须对齐到 **120**，或直接删除该拦截
   （其立论已被分批修复推翻）。
2. **`MAX_SPLIT_PARTS = 3` 与新限值相容**：`ceil(300/120) = 3` 份，每份 100 章 ✓，
   正好用满「（上）（中）（下）」且不溢出。**>300 章在 Stage 2 之前硬拒**
   （提示「该段剧情超 300 章，请重新生成卷结构」）——所以进入 Stage 2 的卷必然 ≤300 章，
   `ceil(n/120) ≤ 3` 恒成立，`_compute_split_counts` 的「返回 `None`」分支**不可达**。
   该分支**保留作防御**（删掉后 `_split_suffixes(4)` 会返回空列表、静默丢掉整卷，代价不对称），
   `_compute_split_counts` / `_split_suffixes` 也**保留**（降级为 Stage 2 的 fallback）。
3. **提示词数字分两处同步**（Stage 1 与 Stage 2 的提示词是**两份**，不要混）：
   - **Stage 1**（[prompts.py](file:///d:/Develop/novel/apps/volume/prompts.py#L21-L67)）：只同步「每卷 **20~300**」、
     **删除卷数区间公式段与自检第 4 项**；并**删除全部拆分相关内容**
     （120、均分要求、「（上）（中）（下）」、自检第 3 项里的拆卷表述）——
     见 §5 第 1 项。
   - **Stage 2**（新增 `VOLUME_SPLIT_*_PROMPT`）：「每份 **20~120**、可按叙事断点非均分、
     份数和 == 原章数、卷名唯一」——见 §5 第 8 项。
4. 常量注释需更新：`MAX_CHAPTERS_PER_VOLUME` 的「一次 LLM 调用产出全部概述」语义
   已失效，应改写为「幕结构体积安全线」。
5. **`MAX_CHAPTERS_PER_STORY_ARC` 必须与 `MAX_CHAPTERS_PER_VOLUME` 解耦**（**推导陷阱**）：
   现状是 `MAX_CHAPTERS_PER_STORY_ARC = MAX_CHAPTERS_PER_VOLUME * 3`（= 300）。若只把
   `MAX_CHAPTERS_PER_VOLUME` 改成 120，弧上限会**被动变成 360**，与「300 不变」的决策冲突，
   且 `ceil(360/120) = 3` 会掩盖问题直到有人真的生成 360 章卷。两处取值各自独立声明，
   不再用乘 3 推导（「3 个生成单元」的立论已随 `MAX_CHAPTERS_PER_CALL = 3` 的分批修复失效）。

### 9.5 流程：三段式（Stage 2 是 Phase 1 的后处理，不是用户手动步骤）

> 用户方案（2026-09-26 定稿）：把「拆分」从 Phase 1 提示词里剥离，改为独立的 LLM 调用。

| 阶段 | 触发 | 调用次数 | 职责 | 产物 |
|---|---|---|---|---|
| **Stage 1** 卷结构 | 用户点「AI 生成卷」 | **1 次** | 读全书大纲，**纯粹按剧情**划分故事弧 + 概估章节数（每弧 20~300）；**不涉及拆分、不提 120** | `volumes[]`（叙事单位） |
| **Stage 2** 超限拆分 | **凡 >120 章的卷（必经路径）** | **每个超限卷 1 次** | 读该卷概述 + **全书大纲上下文** + 全局章号区间，按叙事断点切成 2~3 个生成单元 | 子卷列表（每份 20~120 章） |
| **Stage 3** 幕结构 | 用户逐卷点「AI 生成卷大纲」 | **每卷 1 次** | 把该卷展开为「幕 → 关键事件 → 人物动态 → 伏笔」 | `plan` |

> **术语对照**：本节 Stage 1/2/3 是「卷结构产出的三步」，与第 2 节的
> Phase 1/2/3（卷结构分析 / 单卷卷大纲 / 章节概述生成）**不是同一套编号**——
> **Stage 1 = Phase 1**、**Stage 3 = Phase 2**，**Stage 2 是本轮新增、插在两者之间**的拆分步骤。
> 全文其余各节仍沿用 Phase 1/2/3。

**Stage 2 的三层降级**（保证一定成功）：

1. **LLM 拆分（主）**：Stage 2 专用提示词 + `VOLUME_SPLIT_SCHEMA`（strict），
   输出 `[{title, chapter_count, description, summary}]`；`post_validate` 校验
   「**份数 == 最少份数**（`ceil(原章数 / 120)`，155 章只能是 2 份）、每份 20~120、
   份数和 == 原章数、卷名唯一」；不合规则重试（复用 `stream_structured` 三轮容错）。
2. **代码均分兜底**：LLM 重试后仍不合规 → 退化为 `_compute_split_counts` 均分
   （≤300 章时均分必然满足 ≤120，如 250 → 84/83/83）。**故该函数不删除，降级为 fallback。**
3. **硬拒**：Stage 1 产出单弧 >300 章 → 在 Stage 2 **之前**直接报错
   「该段剧情超 300 章，请重新生成卷结构」。

**职责边界**：LLM 只决定「怎么切、各叫什么、各多少章」；**章号重排始终是代码职责**
（`_rebase_volume` + 全局 cursor）。所有超限卷的拆分方案确定后**统一重排一次**，
避免逐卷重排时游标错位。

**Stage 2 不引入新的用户交互**：它在 Stage 1 的**同一个 SSE 流内、落库之前**跑完
（[views.py](file:///d:/Develop/novel/apps/volume/views.py#L909-L933)），
逐卷发 `status` 事件报告进度（如「卷《北境争锋》200 章超限，正在按剧情拆分…」）。
这样既不加一步操作，也保住「落库前定稿」与 Stage 3 的安全性。

**已知代价（用户已接受）**：核心卷 200 章在卷列表中会显示为「（上）（中）」等子卷；
要让它在列表里保持单卷，就必须把 Stage 2 延后到「点 AI 生成卷大纲」时，
那会引入「生成时偷偷改卷结构 + 重排章节号」并动到已生成数据，故不做。

### 9.6 遗留风险

- **Stage 2 几乎每次都会被触发**（凡有核心长卷就调一次）——这是「叙事划分不被工程数字污染」
  的代价，属既定分工而非缺陷；单卷聚焦反而让拆分质量更可控。
- **演进路径**：若 Stage 3 后续也做分批（幕骨架 → 逐幕扩写），
  「卷 = 故事弧」与「生成单元」将不再需要区分，**Stage 2 可整体删除**，
  卷直接按幕分批生成。
- 120 是「一次生成幕结构」的体积上限，取 120 而非 150 是更保守的选择
  （120 章 plan ≈17k 字符，150 章 ≈22k 已属临界）。若 Phase 2 后续也做分批
  （幕骨架 → 逐幕扩写），该阈值可再放宽，甚至取消拆分（见第 6 节 P4 同类思路）。
- 实测样本量小（库中仅 8 个卷有 `plan`），密度是按 84 章样本线性外推；
  实施前建议先用一个真实大卷实测幕结构体积，再最终敲定 120。

## 10. 状态跟踪

| 项 | 状态 |
|---|---|
| 方向对齐（生成前定稿 / 不做逐幕自由决定） | ✅ 已完成（2026-09-26） |
| 卷体量约束重构决策（20 / 120 / 300、删卷数公式、拆分不要求均分） | ✅ 已定稿（2026-09-26，见第 9 节） |
| 本设计文档 | ✅ 已完成（2026-09-26） |
| P0 卷体量约束落地（常量 + 提示词 + `_check_outline_count_limit` 一致性 + >300 硬拒） | ✅ 已完成（2026-09-26） |
| P0b Stage 2 LLM 拆分（拆分提示词 + `VOLUME_SPLIT_SCHEMA` + `split_oversized_volumes` 重构 + 三层降级） | ✅ 已完成（2026-09-26） |
| P1 Phase 1 区间化 | ✅ 已完成（2026-09-26，迁移 0011 已应用） |
| P2 Phase 2 定稿 + 后卷重排 | ✅ 已完成（2026-09-26，419 + 290 例全绿，services 99% / views 94% / schemas 100%） |
| P3 正文保护（完全拒绝） | ✅ 已完成（2026-09-26，431 例全绿，services 99% / views 94% / schemas 100%） |
| P4 幕内即时浮动（可选） | ❌ 已取消（2026-09-26） |
| 收尾：三项遗留完善 | ✅ 已完成（2026-09-27，432 例全绿，services 99% / views 94% / schemas 100%，`vite build` 通过） |
| 修正：Stage 2「份数取最少」 | ✅ 已完成（2026-09-27）——用户口径「155 章拆上中下不合适，拆上下才对；尽量按剧情进行拆分」。提示词加硬约束「份数取最少，切分点尽量按剧情（121~240 章拆 2 份、241~300 章才拆 3 份），**切分不等于均分**（2 份、3 份都一样）」；`validate_volume_split` 加 `len(volumes) != ceil(n/120) → False` 硬护栏；**命名规则恢复原样**（2 份「上/下」、3 份「上/中/下」） |