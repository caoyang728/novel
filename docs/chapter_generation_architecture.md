# 章节生成逻辑架构

> 当前实现：**两阶段生成 + 逐章正文生成 + 自动质量闭环 + 角色动态状态追踪**。
> 改造记录见 [.plan/plan-chapter.md](../.plan/plan-chapter.md)（Phase 2 由批次生成改为逐章生成，2026-09-13 落地）。
> 代码位置：`apps/chapter/views.py::ApiChapterGenerateView`。

```mermaid
flowchart TD
    %% ========== 卷级初始化 ==========
    subgraph 卷级初始化["📦 卷级初始化（复用现有 VOLUME_ANALYSIS + VOLUME_GENERATION）"]
        A["输入：世界观\n/全局大纲\n/角色初始设定"] --> B["锁定世界规则全集\n（不变）"]
        A --> C["从全局大纲提取当前卷详细大纲\n（现有 VOLUME_GENERATION）"]
        C --> D["锁定当前卷大纲\n（生成期间禁止编辑）"]
        B & D --> E["拼接基石上下文\n→ 写入 Redis 缓存锚点\n→ System Prompt 命中 LLM Cache"]
        E --> F["基础角色静态属性\n（现有 Character 模型）"]
    end

    E --> G
    F --> G

    %% ========== 阶段1：章节概述 ==========
    G0["阶段1：生成章节标题+概述\n（CHAPTER_OUTLINE_*，JSON 数组输出）"]
    G["进入卷生成流程"] --> G0

    %% ========== 阶段2：逐章生成 ==========
    G0 --> H["阶段2：逐章生成正文\n（每章独立一次 LLM 调用）"]
    H --> I{"本卷所有章节\n是否完成？"}
    I -- 否 --> J["取出下一章\n例如第 12 章"]

    subgraph 动态组装["🧩 动态上下文组装（每章变化）"]
        J --> K1["K1 本章标题 + 概述"]
        J --> K2["K2 前 3 章内容末尾 + 后 3 章概述\n（get_enhanced_adjacent_context）"]
        J --> K3["K3 本章相关角色动态状态\n（Character.dynamic_states）"]
        J --> K4["K4 角色轨迹 + 关系子图\n（CharacterTrajectory / GraphService）"]
        J --> K5["K5 故事时间线 + 重要地点\n（TimelineEvent / 地点上下文）"]
        J --> K6["K6 向量语义检索\n取最相关历史片段\n（KnowledgeRetriever）"]
        K1 & K2 & K3 & K4 & K5 & K6 --> L["拼接动态上下文 → User Prompt"]
    end

    %% 最终请求拼接
    L --> M["最终请求拼接：\nSystem = 基石（可缓存）\nUser = 动态上下文"]
    M --> N["📝 LLM 流式生成初稿\n（统一封装层，纯文本输出）\nchunk 事件实时推送前端"]

    %% 反思与修复
    N --> O["🔍 一致性反思\n（复用现有 CHAPTER_VERIFY，自动化）"]
    O --> P{"检测到矛盾？\n且修复次数 ≤ 2 次？"}
    P -- 是 --> Q["🛠️ 修复矛盾段落\n（复用现有 CHAPTER_VERIFY_FIX，自动化）"]
    Q --> O
    P -- 否 --> R["📊 多维度评分\n（连续性/逻辑/人设/情节/文笔 5 维度）"]

    %% 评分与重写
    R --> S{"平均分 ≥ 75？\n且重写次数 ≤ 1 次？"}
    S -- 否 --> T["📋 提取低分维度意见\n定向重写"]
    T --> N
    S -- 是 --> U["✅ 单章定稿\n（STATUS_DRAFT）"]

    %% 状态更新
    subgraph 更新["💾 定稿与记忆更新"]
        U --> V["正文变更 → 重建向量索引\n（sync_chapter_index）"]
        U --> W["提取本章角色状态变化\n→ 更新 Character.dynamic_states\n（含新角色 / 剧情事件 / 故事时间）"]
    end

    W --> Y["推送 chapter 事件\n（含 current / total 进度）"]
    Y --> I
    I -- 是 --> Z["📘 本卷定稿，人工通读审阅"]
```

## 方案与现有架构的映射关系

| 图中节点 | 现有实现 | 代码位置 |
|---|---|---|
| B / C / D | 世界观、卷大纲生成（生成期间写保护 + 缓存失效键） | `apps/volume/` |
| E 基石缓存锚点 | `get_cornerstone_context()`，Redis 缓存 24h（`REDIS_KEY_CORNERSTONE_CTX`） | `apps/chapter/views.py` |
| F 基础角色静态属性 | `Character` 模型 + `dynamic_states` JSONField | `apps/characters/models.py` |
| G0 阶段1概述生成 | `ApiChapterGenerateView` Phase 1，场景 `chapter_outline_generate` | `apps/chapter/views.py` |
| K1 / K2 前后章上下文 | `get_enhanced_adjacent_context()`（前 3 章末尾 + 后 3 章概述，常量 `BATCH_PREV/NEXT_CHAPTERS_COUNT`） | `apps/chapter/views.py` |
| K2 上一章末尾 | `_get_prev_chapter_tail()`（`PREV_CHAPTER_TAIL_LENGTH`） | `apps/chapter/views.py` |
| K3 角色动态状态 | `get_character_dynamic_states_context()` 读取 + LLM 提取写入 | `apps/chapter/views.py` + `CHARACTER_STATE_EXTRACT_*` |
| K4 轨迹 / 关系子图 | `get_character_trajectories_context()` / `get_relationship_subgraph_context()` | `apps/chapter/views.py` |
| K5 时间线 / 地点 | `get_timeline_context()` / `get_location_context()` | `apps/chapter/views.py` |
| K6 语义检索历史 | `_get_vector_retrieval_context()`（pgvector + cosine 相似度） | `apps/knowledge/retriever.py` |
| N 流式生成 | 场景 `chapter_content_generate`，`ResponseFormat.TEXT` + `ThinkStripper` | `apps/chapter/views.py` |
| O / Q 反思修复 | `_auto_verify_fix_loop()`（≤2 轮，`MAX_VERIFY_FIX_LOOPS`） | `apps/chapter/views.py` |
| R / S / T 评分重写 | `_score_chapter()` + `_auto_rewrite_loop()`（阈值 75，≤1 轮，`MAX_REWRITE_LOOPS`） | `apps/chapter/views.py` |
| V 章节入记忆库 | `sync_chapter_index()` 显式重建向量索引 | `apps/knowledge/` |
| W 角色状态更新 | `extract_and_update_character_states()`（一次调用输出四类结果） | `apps/chapter/views.py` |

## 与旧设计的差异（已下线）

| 旧设计 | 现状 |
|---|---|
| Phase 2 批次生成 `BATCH_SIZE=2` | 改为逐章生成，每章独享 LLM 注意力，无后半段质量衰减 |
| 批次输出 JSON + 4 级降级解析（JSON块→正则→LLM修复→重生成） | 单章直接输出纯文本，解析复杂度归零 |
| `get_previous_batch_context()` / `batch_chapters` 批次概念 | 已删除 |
| 后续章节概述微调（`CHAPTER_OUTLINE_ADJUST_*`） | 已删除，概述在 Phase 1 一次定稿 |
| `CHAPTER_BATCH_CONTENT_*` 常量 | 重命名为 `CHAPTER_CONTENT_SYSTEM_PROMPT` / `CHAPTER_CONTENT_USER_PROMPT` |

## 独立的事后批量能力（与生成流程无关）

以下功能仍按「批」为单位处理已定稿章节，保留各自独立的 `BATCH_SIZE`（=10，指每批处理的章节数，与生成批次无关）：

- `ApiChapterBatchCheckView` / `ApiChapterBatchFixView` — 批量校验与修复
- `ApiReaderReviewView` — 读者视角连续章节审阅