"""
提示词注册表（代码侧唯一清单）

作用：
- 声明「代码里有哪些可管理的提示词」，是 `get_prompt()` 的兜底真源，也是占位符校验依据；
- 只**引用**各 app `prompts.py` 的常量，不复制文本，避免双真源。

依赖红线：
- 本模块可 import `apps/*/prompts.py`（纯字符串常量，无反向依赖）；
- **禁止**任何 `apps/*/prompts.py` import 本模块（会成环）；
- **禁止**本 app 内的优化模块被反向 import（反向依赖）。
"""
from dataclasses import dataclass

from apps.chapter.prompts import (
    CHAPTER_AUDIT_SYSTEM_PROMPT,
    CHAPTER_AUDIT_USER_PROMPT,
    CHAPTER_BATCH_CHECK_SYSTEM_PROMPT,
    CHAPTER_BATCH_CHECK_USER_PROMPT,
    CHAPTER_BATCH_FIX_SYSTEM_PROMPT,
    CHAPTER_BATCH_FIX_USER_PROMPT,
    CHAPTER_CHAT_WRITE_SYSTEM_PROMPT,
    CHAPTER_CHAT_WRITE_USER_PROMPT,
    CHAPTER_CONTENT_SYSTEM_PROMPT,
    CHAPTER_CONTENT_USER_PROMPT,
    CHAPTER_OUTLINE_SYSTEM_PROMPT,
    CHAPTER_OUTLINE_USER_PROMPT,
    CHAPTER_SPLIT_BY_PLOT_USER_PROMPT,
    CHAPTER_SPLIT_SYSTEM_PROMPT,
    CHAPTER_SPLIT_USER_PROMPT,
    CHAPTER_VERIFY_FIX_SYSTEM_PROMPT,
    CHAPTER_VERIFY_FIX_USER_PROMPT,
    CHARACTER_STATE_EXTRACT_SYSTEM_PROMPT,
    CHARACTER_STATE_EXTRACT_USER_PROMPT,
    READER_REVIEW_SYSTEM_PROMPT,
    READER_REVIEW_USER_PROMPT,
)
from apps.characters.prompts import (
    CHARACTER_CHECK_SYSTEM_PROMPT,
    CHARACTER_CHECK_USER_PROMPT,
    CHARACTER_FROM_OUTLINE_SYSTEM_PROMPT,
    CHARACTER_FROM_OUTLINE_USER_PROMPT,
    CHARACTER_FROM_VOLUME_SYSTEM_PROMPT,
    CHARACTER_FROM_VOLUME_USER_PROMPT,
    CHARACTER_GENERATE_SYSTEM_PROMPT,
    CHARACTER_GENERATE_USER_PROMPT,
    CHARACTER_OPTIMIZE_SYSTEM_PROMPT,
    CHARACTER_OPTIMIZE_USER_PROMPT,
    CHARACTER_POLISH_SYSTEM_PROMPT,
    CHARACTER_POLISH_USER_PROMPT,
)
from apps.note.prompts import (
    NOTE_POLISH_SYSTEM_PROMPT,
    NOTE_POLISH_USER_PROMPT,
)
from apps.outline.prompts import (
    OUTLINE_BUILD_SYSTEM_PROMPT,
    OUTLINE_BUILD_USER_PROMPT,
    OUTLINE_CONFLICT_CHECK_SYSTEM_PROMPT,
    OUTLINE_CONFLICT_CHECK_USER_PROMPT,
    OUTLINE_FIXED_SUFFIX_TEMPLATE,
)
from apps.project.prompts import (
    PROJECT_INFO_OPTIMIZE_SYSTEM_PROMPT,
    PROJECT_INFO_OPTIMIZE_USER_PROMPT,
    PROJECT_TITLE_SUGGEST_SYSTEM_PROMPT,
    PROJECT_TITLE_SUGGEST_USER_PROMPT,
)
from apps.timeline.prompts import (
    SINGLE_ITEM_OPTIMIZE_PROMPT,
    TIMELINE_CHECK_OPTIMIZE_PROMPT,
    TIMELINE_CHECK_PROMPT,
    TIMELINE_GENERATE_FIELDS_PROMPT,
    TIMELINE_GENERATION_PROMPT,
    TIMELINE_INCREMENTAL_PROMPT,
    TIMELINE_MERGE_PROMPT,
)
from apps.volume.prompts import (
    VOLUME_CHAT_PROTOCOL_LAYER,
    VOLUME_CHAT_SYSTEM_PROMPT,
    VOLUME_CHAT_USER_PROMPT,
    VOLUME_DETAIL_SYSTEM_PROMPT,
    VOLUME_DETAIL_USER_PROMPT,
    VOLUME_QUALITY_EVAL_SYSTEM_PROMPT,
    VOLUME_QUALITY_EVAL_USER_PROMPT,
    VOLUME_SINGLE_OPTIMIZE_SYSTEM_PROMPT,
    VOLUME_SINGLE_OPTIMIZE_USER_PROMPT,
    VOLUME_STRUCTURE_SYSTEM_PROMPT,
    VOLUME_STRUCTURE_USER_PROMPT,
    VOLUME_SPLIT_SYSTEM_PROMPT,
    VOLUME_SPLIT_USER_PROMPT,
)
from apps.worldview.prompts import (
    WORLDVIEW_BUILD_USER_PROMPT,
    # remove: 死代码（前端无入口），2026-09-26 软删除标记
    REMOVE_WORLDVIEW_FACTION_EXTRACT_PROMPT,
    WORLDVIEW_FIXED_SUFFIX_TEMPLATE,
    WORLDVIEW_BUILD_SYSTEM_PROMPT,
)


@dataclass(frozen=True)
class PromptVariable:
    """提示词占位符元数据（供前端展示 / 一键填充示例值）"""

    name: str            # 占位符名，如 'worldview'
    label: str           # 中文名，如 '世界观设定'
    description: str = ''
    sample: str = ''     # 试渲染时的示例值


@dataclass(frozen=True)
class PromptDef:
    """一条提示词的定义（system + user 两条模板）

    注意：`variables` 是 system 与 user **两条模板占位符的并集**（D-26）——
    `chapter.content_generate` 的 system / user 变量集完全不相交，
    `note.polish` 的 system 甚至零变量，因此校验按并集执行、不要求单模板含全部变量。
    """

    key: str                                  # 稳定唯一键：'<app>.<purpose>'
    app: str                                  # 'chapter'
    name: str                                 # 中文名，如 '章节正文生成'
    group: str                                # 分组名，如 '章节'
    system_prompt: str                        # 代码常量引用（唯一运行时真源）
    user_prompt_template: str                 # 代码常量引用（唯一运行时真源）
    variables: tuple = ()                     # tuple[PromptVariable, ...]
    llm_scene: str = ''                       # 关联 agent.llm_scenes.LLM_SCENES 的 key
    response_format: str = 'text'             # 'text' | 'json'
    editable: bool = True                     # 题材子模板 / 评分类提示词必须 False
    description: str = ''
    system_prompt_suffix: str = ''            # 固定段（不参与优化），仅用于评估拼接


# ==================== 第一批登记（3 个可优化场景） ====================

_NOTE_POLISH = PromptDef(
    key='note.polish',
    app='note',
    name='随手记润色',
    group='随手记',
    system_prompt=NOTE_POLISH_SYSTEM_PROMPT,
    user_prompt_template=NOTE_POLISH_USER_PROMPT,
    variables=(
        PromptVariable(
            name='title_section',
            label='标题区段',
            description='有标题时为「原标题：X」整行，无标题时为空串',
            sample='原标题：开局退婚\n',
        ),
        PromptVariable(
            name='content',
            label='原文内容',
            description='随手记的原始剧情草稿',
            sample='主角被退婚，当场反手亮出底牌。',
        ),
    ),
    llm_scene='note_polish',
    response_format='json',
    description='随手记 AI 润色（LangChain 渲染；模板内 JSON 示例用双花括号转义，不要改成单括号）',
)

_CHAPTER_CONTENT_GENERATE = PromptDef(
    key='chapter.content_generate',
    app='chapter',
    name='章节正文生成',
    group='章节',
    system_prompt=CHAPTER_CONTENT_SYSTEM_PROMPT,
    user_prompt_template=CHAPTER_CONTENT_USER_PROMPT,
    variables=(
        # ---- system 模板（基石上下文，可命中厂商缓存） ----
        PromptVariable(name='worldview', label='世界观设定', sample='【示例】现代都市，灵气复苏。'),
        PromptVariable(name='characters', label='人物设定', sample='【示例】主角：林川，冷静果决。'),
        PromptVariable(name='volume_outline', label='卷大纲', sample='【示例】第一卷：觉醒与立足。'),
        PromptVariable(name='min_words_per_chapter', label='本章最少字数', sample='3000'),
        # ---- user 模板（动态上下文） ----
        PromptVariable(name='chapter_number', label='章节号', sample='1'),
        PromptVariable(name='volume_number', label='卷号', sample='1'),
        PromptVariable(name='volume_title', label='卷标题', sample='觉醒与立足'),
        PromptVariable(name='volume_summary', label='卷摘要', sample='【示例】主角觉醒能力并站稳脚跟。'),
        PromptVariable(name='chapter_title', label='章节标题', sample='退婚风波'),
        PromptVariable(name='chapter_summary', label='章节概述', sample='【示例】主角在退婚现场展露实力。'),
        PromptVariable(name='prev_chapter_tail', label='上一章结尾', sample='（第一章无上一章）'),
        PromptVariable(name='prev_chapters_context', label='已生成前几章结尾', sample='（暂无）'),
        PromptVariable(name='next_chapters_context', label='后续章节概述', sample='【示例】第2章：初次交锋。'),
        PromptVariable(name='character_dynamic_states', label='角色当前动态状态', sample='【示例】林川：觉醒初期。'),
        PromptVariable(name='character_trajectories', label='角色轨迹', sample='【示例】林川：平凡→觉醒。'),
        PromptVariable(name='relationship_subgraph', label='角色关系网络', sample='【示例】林川—未婚妻：敌对。'),
        PromptVariable(name='timeline_context', label='故事时间线', sample='【示例】第1天：退婚现场。'),
        PromptVariable(name='location_context', label='重要地点及最近事件', sample='【示例】林家大厅：退婚发生地。'),
        PromptVariable(name='relevant_history', label='相关历史片段', sample='（暂无）'),
    ),
    llm_scene='chapter_content_generate',
    response_format='text',
    description='逐章生成小说正文（system 为基石上下文，user 为动态上下文）',
)

_VOLUME_SINGLE_GENERATE = PromptDef(
    key='volume.single_generate',
    app='volume',
    name='单卷生成',
    group='卷',
    system_prompt=VOLUME_DETAIL_SYSTEM_PROMPT,
    user_prompt_template=VOLUME_DETAIL_USER_PROMPT,
    variables=(
        PromptVariable(name='worldview', label='世界观设定', sample='【示例】现代都市，灵气复苏。'),
        PromptVariable(name='outline', label='小说大纲', sample='【示例】全书大纲……'),
        PromptVariable(name='characters', label='人物设定', sample='【示例】主角：林川，冷静果决。'),
        PromptVariable(name='volume_outline', label='卷概述', sample='【示例】主角觉醒能力并站稳脚跟。'),
        PromptVariable(name='previous_volume_context', label='前卷上下文', sample='（第一卷无前卷）'),
        PromptVariable(name='volume_number', label='卷号', sample='1'),
        PromptVariable(name='title', label='卷名', sample='觉醒与立足'),
        PromptVariable(name='start_chapter', label='起始章节号', sample='1'),
        PromptVariable(name='chapter_count', label='章节数量（预估）', sample='50'),
        PromptVariable(name='chapter_budget', label='章数定稿说明', sample='可在 40~60 章之间按剧情定稿（预估 50 章）'),
    ),
    llm_scene='volume_single_generate',
    response_format='json',
    description='把卷概述扩展为完整的卷大纲（结构化 JSON）',
)

# ==================== 第二批登记：volume ====================

_VOLUME_STRUCTURE_ANALYZE = PromptDef(
    key='volume.structure_analyze',
    app='volume',
    name='卷结构分析',
    group='卷',
    system_prompt=VOLUME_STRUCTURE_SYSTEM_PROMPT,
    user_prompt_template=VOLUME_STRUCTURE_USER_PROMPT,
    variables=(
        PromptVariable(name='worldview', label='世界观设定', sample='【示例】现代都市，灵气复苏。'),
        PromptVariable(name='outline', label='小说大纲', sample='【示例】全书大纲……'),
        PromptVariable(name='characters', label='人物设定', sample='【示例】主角：林川，冷静果决。'),
        PromptVariable(
            name='length_target', label='篇幅目标',
            description='由项目「计划字数 ÷ 每章最低字数」换算出的全书体量参考；未指定字数时为「自行决定」',
            sample='作者已指定全书计划约 100 万字；按每章最低 3000 字估算，全书约 333 章。',
        ),
    ),
    llm_scene='volume_structure_analyze',
    response_format='json',
    description='从大纲分析全书卷结构（卷数 / 各卷章节数）',
)

_VOLUME_SPLIT = PromptDef(
    key='volume.split',
    app='volume',
    name='超限卷拆分',
    group='卷',
    system_prompt=VOLUME_SPLIT_SYSTEM_PROMPT,
    user_prompt_template=VOLUME_SPLIT_USER_PROMPT,
    variables=(
        PromptVariable(name='worldview', label='世界观设定', sample='【示例】现代都市，灵气复苏。'),
        PromptVariable(name='outline', label='小说大纲', sample='【示例】全书大纲……'),
        PromptVariable(name='characters', label='人物设定', sample='【示例】主角：林川，冷静果决。'),
        PromptVariable(name='volume_number', label='卷号', sample='3'),
        PromptVariable(name='title', label='卷名', sample='北境争锋'),
        PromptVariable(name='chapter_count', label='本卷章数', sample='200'),
        PromptVariable(name='start_chapter', label='起始章节号', sample='161'),
        PromptVariable(name='end_chapter', label='结束章节号', sample='360'),
        PromptVariable(name='volume_outline', label='卷概述', sample='【示例】主角在北境立足并统一北境。'),
    ),
    llm_scene='volume_split',
    response_format='json',
    description='把超过单卷上限的卷按剧情断点拆成最少数量的连续子卷（每份 ≤120 章）',
)

_VOLUME_SINGLE_OPTIMIZE = PromptDef(
    key='volume.single_optimize',
    app='volume',
    name='单卷优化',
    group='卷',
    system_prompt=VOLUME_SINGLE_OPTIMIZE_SYSTEM_PROMPT,
    user_prompt_template=VOLUME_SINGLE_OPTIMIZE_USER_PROMPT,
    variables=(
        PromptVariable(name='worldview', label='世界观设定', sample='【示例】现代都市，灵气复苏。'),
        PromptVariable(name='outline', label='小说大纲', sample='【示例】全书大纲……'),
        PromptVariable(name='characters', label='人物设定', sample='【示例】主角：林川，冷静果决。'),
        PromptVariable(name='volume_number', label='卷号', sample='1'),
        PromptVariable(name='volume_title', label='卷标题', sample='觉醒与立足'),
        PromptVariable(name='volume_summary', label='卷摘要', sample='【示例】主角觉醒能力并站稳脚跟。'),
        PromptVariable(name='start_chapter', label='起始章节号', sample='1'),
        PromptVariable(name='chapter_count', label='章节数量（预估）', sample='50'),
        PromptVariable(name='chapter_budget', label='章数定稿说明', sample='可在 40~60 章之间按剧情定稿（预估 50 章）'),
        PromptVariable(name='current_plan', label='当前卷大纲（JSON）', sample='【示例】{"volume_number": 1, "acts": [...]}'),
        PromptVariable(name='user_feedback', label='用户反馈', sample='【示例】补充感情线。'),
    ),
    llm_scene='volume_single_optimize',
    response_format='json',
    description='按用户反馈优化单卷的卷大纲结构化数据',
)

_VOLUME_CHAT = PromptDef(
    key='volume.chat',
    app='volume',
    name='卷对话写作',
    group='卷',
    system_prompt=VOLUME_CHAT_SYSTEM_PROMPT,
    # 层2 字段级 patch 协议（固定段，不参与优化）：改坏会直接导致 patch 应用失败（R8）
    system_prompt_suffix=VOLUME_CHAT_PROTOCOL_LAYER,
    user_prompt_template=VOLUME_CHAT_USER_PROMPT,
    variables=(
        PromptVariable(name='worldview', label='世界观设定', sample='【示例】现代都市，灵气复苏。'),
        PromptVariable(name='outline', label='小说大纲', sample='【示例】全书大纲……'),
        PromptVariable(name='characters', label='人物设定', sample='【示例】主角：林川，冷静果决。'),
        PromptVariable(name='current_volume_number', label='当前卷号', sample='1'),
        PromptVariable(name='current_volume_title', label='当前卷标题', sample='觉醒与立足'),
        PromptVariable(name='current_volume_summary', label='当前卷摘要', sample='【示例】主角觉醒能力。'),
        PromptVariable(name='current_plan', label='当前卷大纲（JSON）', sample='【示例】{"volume_number": 1, "acts": [...]}'),
        PromptVariable(name='volumes_list', label='卷列表', sample='【示例】第1卷：觉醒与立足。'),
        PromptVariable(name='history', label='历史对话', sample='历史对话：\n（暂无）'),
        PromptVariable(name='message', label='作者消息', sample='【示例】把第二卷节奏改快一点。'),
    ),
    llm_scene='volume_chat',
    response_format='json',
    description='聊天式修改卷大纲结构化数据（字段级 patch）',
)

_VOLUME_QUALITY_EVAL = PromptDef(
    key='volume.quality_eval',
    app='volume',
    name='卷质量评分',
    group='卷',
    system_prompt=VOLUME_QUALITY_EVAL_SYSTEM_PROMPT,
    user_prompt_template=VOLUME_QUALITY_EVAL_USER_PROMPT,
    variables=(
        PromptVariable(name='volumes_json', label='卷数据（JSON）', sample='【示例】[{"volume_number": 1, ...}]'),
        PromptVariable(name='outline', label='小说大纲', sample='【示例】全书大纲……'),
    ),
    llm_scene='volume_quality_eval',
    response_format='json',
    editable=False,
    description='对全书卷结构做质量评分',
)

# ==================== 第二批登记：worldview ====================

_WORLDVIEW_DOC_BUILD = PromptDef(
    key='worldview.doc_build',
    app='worldview',
    name='世界观文档构建',
    group='世界观',
    system_prompt=WORLDVIEW_BUILD_SYSTEM_PROMPT,  # 层1 基础约束层（可优化目标，不含占位符）
    user_prompt_template=WORLDVIEW_BUILD_USER_PROMPT,
    variables=(
        PromptVariable(name='current_doc', label='当前世界观文档', sample='（空，首次生成）'),
        PromptVariable(
            name='genre_guide',
            label='题材指引（自动注入）',
            description='层3 题材约束层：按项目题材查表注入的固定段，通常无需手填；改动它不会进入优化存档',
            sample='本世界观为【玄幻/仙侠】题材，构建时重点关注：天地法则、修炼体系、势力阵营……',
        ),
        PromptVariable(name='novel_name', label='小说名', sample='灵气复苏'),
        PromptVariable(name='user_input', label='用户指令', sample='【示例】补充修炼境界体系。'),
    ),
    llm_scene='worldview_build',
    response_format='json',
    description='聊天式构建世界观文档。线上 system prompt = 层1 基础约束层（可优化）+ 层2 协议约束层 + 层3 题材约束层 + 层4 上下文层（后三层固定）；system_prompt_suffix 为层2+层3+层4',
    system_prompt_suffix=WORLDVIEW_FIXED_SUFFIX_TEMPLATE,  # 层2 + 层3 + 层4：协议 + 题材骨架 + 运行时上下文（固定，不优化）
)

_WORLDVIEW_FACTION_EXTRACT = PromptDef(
    key='worldview.faction_extract',
    app='worldview',
    name='阵营索引提取',
    group='世界观',
    system_prompt='',
    user_prompt_template=REMOVE_WORLDVIEW_FACTION_EXTRACT_PROMPT,
    variables=(
        PromptVariable(name='doc_content', label='世界观文档', sample='【示例】# 世界观\n## 势力……'),
    ),
    llm_scene='worldview_chat',
    response_format='json',
    description='从世界观文档提取阵营索引（供角色表单下拉框使用）',
)

# ==================== 第二批登记：outline ====================

_OUTLINE_BUILD = PromptDef(
    key='outline.build',
    app='outline',
    name='大纲构建',
    group='大纲',
    system_prompt=OUTLINE_BUILD_SYSTEM_PROMPT,  # 层1 基础约束层（可优化目标，不含占位符）
    user_prompt_template=OUTLINE_BUILD_USER_PROMPT,
    variables=(
        PromptVariable(
            name='worldview_context', label='世界观上下文', sample='（暂无世界观设定）',
        ),
        PromptVariable(
            name='characters_context', label='人物清单上下文', sample='（暂无人物清单）',
        ),
        PromptVariable(name='current_outline', label='当前大纲内容', sample='（空，首次生成）'),
        PromptVariable(
            name='genre_guide',
            label='题材指引（自动注入）',
            description='层3 题材约束层：按项目题材查表注入的固定段，通常无需手填；改动它不会进入优化存档',
            sample='本题材为【玄幻/仙侠】，构建大纲时重点关注：修炼体系、金手指设计、地图跃迁……',
        ),
        PromptVariable(name='novel_name', label='小说名', sample='灵气复苏'),
        PromptVariable(
            name='length_target', label='篇幅目标',
            description='由项目「计划字数 ÷ 每章最低字数」换算出的全书体量参考；未指定字数时为「向作者提问确认篇幅」',
            sample='作者已指定全书计划约 100 万字；按每章最低 3000 字估算，全书约 333 章。',
        ),
        PromptVariable(name='user_input', label='用户指令', sample='【示例】补充主线冲突。'),
    ),
    llm_scene='outline_build',
    response_format='json',
    description='聊天式构建大纲。线上 system prompt = 层1 基础约束层（可优化）+ 层2 协议约束层 + 层3 题材约束层 + 层4 上下文层（后三层固定）；system_prompt_suffix 为层2+层3+层4',
    system_prompt_suffix=OUTLINE_FIXED_SUFFIX_TEMPLATE,  # 层2 + 层3 + 层4：协议 + 题材骨架 + 运行时上下文（固定，不优化）
)

_OUTLINE_CONFLICT_CHECK = PromptDef(
    key='outline.conflict_check',
    app='outline',
    name='大纲冲突检查',
    group='大纲',
    system_prompt=OUTLINE_CONFLICT_CHECK_SYSTEM_PROMPT,
    user_prompt_template=OUTLINE_CONFLICT_CHECK_USER_PROMPT,
    variables=(
        PromptVariable(name='genre_name', label='题材名', sample='玄幻'),
        PromptVariable(
            name='source_outline', label='源大纲全文', sample='# 大纲\n\n## 主角\n- 林风，青云宗弟子……',
        ),
        PromptVariable(
            name='target_worldview', label='目标世界观全文', sample='# 世界观\n\n## 力量体系\n- 炼气 / 筑基 / 金丹……',
        ),
    ),
    llm_scene='outline_conflict_check',
    response_format='json',
    description='把存量大纲迁移到新的世界观锁定版本时，逐条比对并输出修复补丁（不落库，用户逐条确认后应用）',
)

# ==================== 第二批登记：project ====================
# 说明：本组多为「user 模板 + 调用点内联 system」，system_prompt 留空表示 system 消息由代码固定。

_PROJECT_INFO_OPTIMIZE = PromptDef(
    key='project.description_enhance',
    app='project',
    name='项目信息优化',
    group='项目',
    system_prompt=PROJECT_INFO_OPTIMIZE_SYSTEM_PROMPT,
    user_prompt_template=PROJECT_INFO_OPTIMIZE_USER_PROMPT,
    variables=(
        PromptVariable(name='optimize_instruction', label='本次优化目标', sample='同时优化书名与简介。'),
        PromptVariable(name='title', label='书名', sample='未命名小说'),
        PromptVariable(name='description', label='当前简介', sample='【示例】少年逆境崛起。'),
        PromptVariable(name='worldview', label='世界观设定', sample='【示例】现代都市，灵气复苏。'),
        PromptVariable(name='outline', label='小说大纲', sample='【示例】全书大纲……'),
    ),
    llm_scene='default',
    response_format='json',
    description='按优化目标（书名 / 简介）结合世界观与大纲优化项目信息',
)

_PROJECT_TITLE_SUGGEST = PromptDef(
    key='project.title_candidates',
    app='project',
    name='书名候选',
    group='项目',
    system_prompt=PROJECT_TITLE_SUGGEST_SYSTEM_PROMPT,
    user_prompt_template=PROJECT_TITLE_SUGGEST_USER_PROMPT,
    variables=(
        PromptVariable(name='reference', label='参考信息', sample='当前书名：退婚之后\n请保留原名的立意与关键词，改写得更抓人。'),
    ),
    llm_scene='default',
    response_format='json',
    description='给出 5 个书名候选：有书名时改写、无书名时从大纲提炼',
)

# ==================== 第二批登记：chapter ====================
# 说明：本组为章节全流程提示词（大纲拆章 / 拆分 / 校验 / 对话写作 / 评分 / 批量校验修复 / 状态提取）。
# 评分与校验类仅用于章节质量闭环，不参与提示词优化流水线，故仍允许编辑（见 plan 3.3 强制清单）。

_CHAPTER_OUTLINE_GENERATE = PromptDef(
    key='chapter.outline_generate',
    app='chapter',
    name='章节标题与概述生成',
    group='章节',
    system_prompt=CHAPTER_OUTLINE_SYSTEM_PROMPT,
    user_prompt_template=CHAPTER_OUTLINE_USER_PROMPT,
    variables=(
        PromptVariable(name='worldview', label='世界观设定', sample='【示例】现代都市，灵气复苏。'),
        PromptVariable(name='characters', label='人物清单', sample='【示例】林辰：主角，冷静克制。'),
        PromptVariable(name='project_outline', label='项目大纲', sample='【示例】全书大纲……'),
        PromptVariable(name='volume_number', label='卷号', sample='1'),
        PromptVariable(name='volume_title', label='卷标题', sample='觉醒与立足'),
        PromptVariable(name='volume_summary', label='卷摘要', sample='【示例】主角觉醒能力并站稳脚跟。'),
        PromptVariable(name='chapter_count_section', label='本次章节数区段', sample='本次生成章节数：50章\n'),
        PromptVariable(
            name='volume_constraints', label='卷级约束',
            description='从卷 plan 提取 goal / conflict / arc / end_state 后前置；存量 Markdown 卷为空串',
            sample='【本卷约束（本幕必须与之对齐）】\n- 本卷核心目标：觉醒能力并站稳脚跟\n',
        ),
        PromptVariable(name='volume_outline', label='卷大纲', sample='【示例】第一卷：觉醒与立足。'),
        PromptVariable(name='chapter_count_requirement', label='章节数要求', sample='请严格按照本次生成章节数生成章节，\n'),
        PromptVariable(name='existing_chapters_info', label='已有章节信息', description='补全模式下注入，非补全时为空串', sample=''),
        PromptVariable(name='gap_instruction', label='补全指令', description='补全模式下注入，非补全时为空串', sample=''),
        PromptVariable(
            name='chapter_count_rule', label='章节数规则',
            description='按「本次调用范围」计数（幕 / 缺口），不能用卷总数，否则与生成范围约束冲突',
            sample='本次章节数量必须为50章，不能多也不能少',
        ),
    ),
    llm_scene='chapter_outline_generate',
    response_format='json',
    description='根据卷大纲规划指定范围内（幕 / 缺口）章节的标题与概述',
)

_CHAPTER_SPLIT = PromptDef(
    key='chapter.split',
    app='chapter',
    name='章节拆分（按字数）',
    group='章节',
    system_prompt=CHAPTER_SPLIT_SYSTEM_PROMPT,
    user_prompt_template=CHAPTER_SPLIT_USER_PROMPT,
    variables=(
        PromptVariable(name='volume_title', label='卷标题', sample='觉醒与立足'),
        PromptVariable(name='volume_summary', label='卷摘要', sample='【示例】主角觉醒能力并站稳脚跟。'),
        PromptVariable(name='volume_outline', label='卷大纲', sample='【示例】第一卷：觉醒与立足。'),
        PromptVariable(name='chapter_number', label='原章节号', sample='12'),
        PromptVariable(name='chapter_title', label='原章节标题', sample='退婚风波'),
        PromptVariable(name='chapter_content', label='原章节内容', sample='【示例】章节正文……'),
        PromptVariable(name='next_chapter_number', label='新章节号', sample='13'),
    ),
    llm_scene='chapter_split',
    response_format='json',
    description='把过长章节按字数拆分为两章',
)

_CHAPTER_SPLIT_BY_PLOT = PromptDef(
    key='chapter.split_by_plot',
    app='chapter',
    name='章节拆分（按情节）',
    group='章节',
    system_prompt=CHAPTER_SPLIT_SYSTEM_PROMPT,
    user_prompt_template=CHAPTER_SPLIT_BY_PLOT_USER_PROMPT,
    variables=(
        PromptVariable(name='volume_title', label='卷标题', sample='觉醒与立足'),
        PromptVariable(name='volume_summary', label='卷摘要', sample='【示例】主角觉醒能力并站稳脚跟。'),
        PromptVariable(name='volume_outline', label='卷大纲', sample='【示例】第一卷：觉醒与立足。'),
        PromptVariable(name='chapter_number', label='原章节号', sample='12'),
        PromptVariable(name='chapter_title', label='原章节标题', sample='退婚风波'),
        PromptVariable(name='chapter_content', label='原章节内容', sample='【示例】章节正文……'),
        PromptVariable(name='next_chapter_number', label='新章节号', sample='13'),
    ),
    llm_scene='chapter_split',
    response_format='json',
    description='按情节 / 场景边界把过长章节拆分为两章',
)

_CHAPTER_VERIFY = PromptDef(
    key='chapter.verify',
    app='chapter',
    name='章节审核',
    group='章节',
    system_prompt=CHAPTER_AUDIT_SYSTEM_PROMPT,
    user_prompt_template=CHAPTER_AUDIT_USER_PROMPT,
    variables=(
        PromptVariable(name='volume_title', label='卷标题', sample='觉醒与立足'),
        PromptVariable(name='volume_summary', label='卷摘要', sample='【示例】主角觉醒能力并站稳脚跟。'),
        PromptVariable(name='volume_outline', label='卷大纲', sample='【示例】第一卷：觉醒与立足。'),
        PromptVariable(name='prev_chapter_content', label='上一章内容', sample='（第一章无上一章）'),
        PromptVariable(name='next_chapter_summary', label='下一章概述', sample='【示例】第13章：初次交锋。'),
        PromptVariable(name='related_characters', label='相关角色设定', sample='- 林昭: 冲动易怒的将门之子'),
        PromptVariable(name='chapter_number', label='章节号', sample='12'),
        PromptVariable(name='chapter_title', label='章节标题', sample='退婚风波'),
        PromptVariable(name='chapter_content', label='章节内容', sample='【示例】章节正文……'),
    ),
    llm_scene='chapter_verify',
    response_format='json',
    editable=False,
    description='一次调用同时产出问题清单 + 五维评分 + 扣分原因（审核合并校验与评分）',
)

_CHAPTER_VERIFY_FIX = PromptDef(
    key='chapter.verify_fix',
    app='chapter',
    name='章节校验修复',
    group='章节',
    system_prompt=CHAPTER_VERIFY_FIX_SYSTEM_PROMPT,
    user_prompt_template=CHAPTER_VERIFY_FIX_USER_PROMPT,
    variables=(
        PromptVariable(name='volume_title', label='卷标题', sample='觉醒与立足'),
        PromptVariable(name='volume_summary', label='卷摘要', sample='【示例】主角觉醒能力并站稳脚跟。'),
        PromptVariable(name='chapter_number', label='章节号', sample='12'),
        PromptVariable(name='chapter_title', label='章节标题', sample='退婚风波'),
        PromptVariable(name='chapter_content', label='章节内容', sample='【示例】章节正文……'),
        PromptVariable(name='issues_text', label='校验问题及用户意见', sample='【示例】第3段与上一章时间线矛盾。'),
    ),
    llm_scene='chapter_verify',
    response_format='text',
    description='根据校验问题与用户意见针对性修改章节内容',
)

_CHAPTER_CHAT_WRITE = PromptDef(
    key='chapter.chat_write',
    app='chapter',
    name='章节对话写作',
    group='章节',
    system_prompt=CHAPTER_CHAT_WRITE_SYSTEM_PROMPT,
    user_prompt_template=CHAPTER_CHAT_WRITE_USER_PROMPT,
    variables=(
        PromptVariable(name='volume_title', label='卷标题', sample='觉醒与立足'),
        PromptVariable(name='volume_summary', label='卷摘要', sample='【示例】主角觉醒能力并站稳脚跟。'),
        PromptVariable(name='volume_outline', label='卷大纲', sample='【示例】第一卷：觉醒与立足。'),
        PromptVariable(name='chapter_number', label='章节号', sample='12'),
        PromptVariable(name='chapter_title', label='章节标题', sample='退婚风波'),
        PromptVariable(name='chapter_summary', label='章节概述', sample='【示例】主角在退婚现场展露实力。'),
        PromptVariable(name='chapter_content', label='章节内容', sample='【示例】章节正文……'),
        PromptVariable(name='prev_chapter_tail', label='上一章衔接', sample='（第一章无上一章）'),
        PromptVariable(name='next_chapter_summary', label='下一章预告', sample='【示例】第13章：初次交锋。'),
        PromptVariable(name='history', label='历史对话', sample='历史对话：\n（暂无）'),
        PromptVariable(name='user_message', label='用户指令', sample='【示例】把结尾改得更有悬念。'),
    ),
    llm_scene='default',
    response_format='json',
    description='聊天式创作 / 修改当前章节内容',
)

_CHAPTER_STATE_EXTRACT = PromptDef(
    key='chapter.state_extract',
    app='chapter',
    name='角色状态与剧情事件提取',
    group='章节',
    system_prompt=CHARACTER_STATE_EXTRACT_SYSTEM_PROMPT,
    user_prompt_template=CHARACTER_STATE_EXTRACT_USER_PROMPT,
    variables=(
        PromptVariable(name='character_output_schema', label='角色输出结构说明', description='取自 apps.characters.prompts.CHARACTER_OUTPUT_SCHEMA', sample='【示例】- name: 角色名……'),
        PromptVariable(name='timeline_event_output_schema', label='事件输出结构说明', description='取自 apps.timeline.prompts.TIMELINE_EVENT_OUTPUT_SCHEMA', sample='【示例】- title: 事件标题……'),
        PromptVariable(name='characters_with_states', label='项目角色列表（含当前状态）', sample='- 林川（主角）：当前状态={}'),
        PromptVariable(name='chapter_content', label='本章正文', sample='【示例】章节正文……'),
    ),
    llm_scene='character_state_extract',
    response_format='json',
    description='一次调用提取角色状态更新 / 新角色 / 剧情事件 / 故事时间',
)

_CHAPTER_READER_REVIEW = PromptDef(
    key='chapter.reader_review',
    app='chapter',
    name='读者视角批量审阅',
    group='章节',
    system_prompt=READER_REVIEW_SYSTEM_PROMPT,
    user_prompt_template=READER_REVIEW_USER_PROMPT,
    variables=(
        PromptVariable(name='total_chapters', label='审阅章节数', sample='5'),
        PromptVariable(name='overlap_count', label='重叠章节数', sample='1'),
        PromptVariable(name='volume_title', label='卷标题', sample='觉醒与立足'),
        PromptVariable(name='volume_summary', label='卷摘要', sample='【示例】主角觉醒能力并站稳脚跟。'),
        PromptVariable(name='chapters_text', label='章节正文合集', sample='=== 第12章 退婚风波 ===\n【示例】正文……'),
    ),
    llm_scene='chapter_scoring',
    response_format='json',
    editable=False,
    description='以读者视角对连续章节做整体审阅与打分',
)

_CHAPTER_BATCH_CHECK = PromptDef(
    key='chapter.batch_check',
    app='chapter',
    name='批量章节校验',
    group='章节',
    system_prompt=CHAPTER_BATCH_CHECK_SYSTEM_PROMPT,
    user_prompt_template=CHAPTER_BATCH_CHECK_USER_PROMPT,
    variables=(
        PromptVariable(name='volume_title', label='卷标题', sample='觉醒与立足'),
        PromptVariable(name='volume_summary', label='卷摘要', sample='【示例】主角觉醒能力并站稳脚跟。'),
        PromptVariable(name='context_before_count', label='前文参考章数', sample='2'),
        PromptVariable(name='context_before_start', label='前文参考起始章', sample='10'),
        PromptVariable(name='context_before_end', label='前文参考结束章', sample='11'),
        PromptVariable(name='main_count', label='主要校验章数', sample='5'),
        PromptVariable(name='main_start', label='主要校验起始章', sample='12'),
        PromptVariable(name='main_end', label='主要校验结束章', sample='16'),
        PromptVariable(name='context_after_count', label='后文参考章数', sample='1'),
        PromptVariable(name='context_after_start', label='后文参考起始章', sample='17'),
        PromptVariable(name='context_after_end', label='后文参考结束章', sample='17'),
        PromptVariable(name='chapters_text', label='章节正文合集', sample='=== 第12章 退婚风波 ===\n【示例】正文……'),
    ),
    llm_scene='chapter_scoring',
    response_format='json',
    editable=False,
    description='对连续章节做七维度质量校验并输出问题清单',
)

_CHAPTER_BATCH_FIX = PromptDef(
    key='chapter.batch_fix',
    app='chapter',
    name='批量章节修复',
    group='章节',
    system_prompt=CHAPTER_BATCH_FIX_SYSTEM_PROMPT,
    user_prompt_template=CHAPTER_BATCH_FIX_USER_PROMPT,
    variables=(
        PromptVariable(name='volume_title', label='卷标题', sample='觉醒与立足'),
        PromptVariable(name='volume_summary', label='卷摘要', sample='【示例】主角觉醒能力并站稳脚跟。'),
        PromptVariable(name='chapters_text', label='章节正文合集', sample='=== 第12章 退婚风波 ===\n【示例】正文……'),
        PromptVariable(name='issues_text', label='待修复问题及用户意见', sample='【示例】第12章第3段转折生硬。'),
    ),
    llm_scene='chapter_scoring',
    response_format='json',
    description='根据批量校验问题精准修改相关章节',
)

# ==================== 第二批登记：timeline ====================
# 说明：仅登记有实际调用点的提示词。`TIMELINE_INCREMENTAL_PROMPT_BAK`（历史备份常量）与
# 时间线版 `DESCRIPTION_OPTIMIZE_PROMPT`（全仓无引用，功能已由 `timeline.single_optimize` 取代）
# 不作为可管理提示词 —— 注册表只登记代码中真实在用的提示词，登记无调用点的提示词会让
# 「提示词管理」页展示出永远不会被采纳的条目，产生误导。
# 另：`TIMELINE_EVENT_OUTPUT_SCHEMA` 是注入 `chapter.state_extract` 的变量值，非提示词本体，故不单独登记。

_TIMELINE_GENERATE = PromptDef(
    key='timeline.generate',
    app='timeline',
    name='时间线生成',
    group='时间线',
    system_prompt=TIMELINE_GENERATION_PROMPT,
    user_prompt_template='',
    variables=(
        PromptVariable(name='project_title', label='小说标题', sample='灵气复苏'),
        PromptVariable(name='worldview_setting', label='世界观基础设定', sample='【示例】现代都市，灵气复苏。'),
        PromptVariable(name='worldview_history', label='世界历史背景', description='无历史背景时为空串', sample=''),
        PromptVariable(name='worldview_foundation', label='世界基础信息', description='无基础信息时为空串', sample=''),
        PromptVariable(name='extra_prompt', label='用户额外要求', description='无要求时为空串', sample=''),
    ),
    llm_scene='timeline_generate',
    response_format='json',
    description='根据世界观设定生成宏观时间线事件（整段模板作为 system 消息）',
)

_TIMELINE_INCREMENTAL = PromptDef(
    key='timeline.incremental',
    app='timeline',
    name='时间线增量修改',
    group='时间线',
    system_prompt=TIMELINE_INCREMENTAL_PROMPT,
    user_prompt_template='',
    variables=(
        PromptVariable(name='project_title', label='小说标题', sample='灵气复苏'),
        PromptVariable(name='outline', label='世界观摘要', sample='【示例】灵气复苏，宗门林立。'),
        PromptVariable(name='current_timeline', label='当前时间线', sample='（当前无时间线事件）'),
        PromptVariable(name='user_input', label='用户需求', sample='【示例】把诸神之战拆成两个事件。'),
    ),
    llm_scene='timeline_generate',
    response_format='json',
    description='按用户需求对时间线事件增删改（human / ai 消息由调用点内联）',
)

_TIMELINE_SINGLE_OPTIMIZE = PromptDef(
    key='timeline.single_optimize',
    app='timeline',
    name='单个事件优化',
    group='时间线',
    system_prompt='',
    user_prompt_template=SINGLE_ITEM_OPTIMIZE_PROMPT,
    variables=(
        PromptVariable(name='project_title', label='小说标题', sample='灵气复苏'),
        PromptVariable(name='outline', label='世界观摘要', sample='【示例】灵气复苏，宗门林立。'),
        PromptVariable(name='title', label='事件标题', sample='诸神之战'),
        PromptVariable(name='time_range', label='时间范围', sample='纪元 101 年 - 纪元 300 年'),
        PromptVariable(name='content', label='事件描述', sample='【示例】诸神因信仰与领地爆发全面战争。'),
        PromptVariable(name='context_section', label='相邻事件上下文', sample='（无相邻事件上下文）'),
    ),
    llm_scene='timeline_generate',
    response_format='json',
    description='润色优化单个时间线事件的标题 / 时间 / 描述（system 由调用点内联）',
)

_TIMELINE_GENERATE_FIELDS = PromptDef(
    key='timeline.generate_fields',
    app='timeline',
    name='事件字段生成',
    group='时间线',
    system_prompt='',
    user_prompt_template=TIMELINE_GENERATE_FIELDS_PROMPT,
    variables=(
        PromptVariable(name='project_title', label='小说标题', sample='灵气复苏'),
        PromptVariable(name='outline', label='世界观摘要', sample='【示例】灵气复苏，宗门林立。'),
        PromptVariable(name='description', label='用户输入的事件描述', sample='【示例】主角在青云山遭遇伏击。'),
        PromptVariable(name='context_section', label='相邻事件上下文', sample='（无相邻事件上下文）'),
    ),
    llm_scene='timeline_generate',
    response_format='json',
    description='根据用户描述补全事件标题 / 纪年 / 时间范围 / 描述（system 由调用点内联）',
)

_TIMELINE_MERGE = PromptDef(
    key='timeline.merge',
    app='timeline',
    name='事件合并',
    group='时间线',
    system_prompt=TIMELINE_MERGE_PROMPT,
    user_prompt_template='',
    variables=(
        PromptVariable(name='project_title', label='小说标题', sample='灵气复苏'),
        PromptVariable(name='outline', label='世界观摘要', sample='【示例】灵气复苏，宗门林立。'),
        PromptVariable(name='events_to_merge', label='待合并事件', sample='纪元 101 年 - 纪元 300 年: 诸神之战\n……'),
    ),
    llm_scene='timeline_merge',
    response_format='json',
    description='把多个时间线事件合并为一个（整段模板作为 system 消息）',
)

_TIMELINE_CHECK = PromptDef(
    key='timeline.check',
    app='timeline',
    name='时间线检查',
    group='时间线',
    system_prompt='',
    user_prompt_template=TIMELINE_CHECK_PROMPT,
    variables=(
        PromptVariable(name='project_title', label='小说标题', sample='灵气复苏'),
        PromptVariable(name='outline', label='世界观摘要', sample='【示例】灵气复苏，宗门林立。'),
        PromptVariable(name='current_timeline', label='当前时间线事件列表', sample='[ID:1] 诸神之战（纪元=纪元, 起始年=101...）：……'),
    ),
    llm_scene='timeline_check',
    response_format='json',
    editable=False,
    description='检查时间线的时间范围 / 冲突 / 矛盾 / 重复问题（system 由调用点内联）',
)

_TIMELINE_CHECK_OPTIMIZE = PromptDef(
    key='timeline.check_optimize',
    app='timeline',
    name='时间线问题修复',
    group='时间线',
    system_prompt='',
    user_prompt_template=TIMELINE_CHECK_OPTIMIZE_PROMPT,
    variables=(
        PromptVariable(name='project_title', label='小说标题', sample='灵气复苏'),
        PromptVariable(name='outline', label='世界观摘要', sample='【示例】灵气复苏，宗门林立。'),
        PromptVariable(name='events_section', label='涉及的事件及问题', sample='事件1：诸神之战（……）\n描述：……\n存在问题：时间冲突'),
        PromptVariable(name='user_solution', label='用户解决方案', description='用户未提供时为空串', sample=''),
    ),
    llm_scene='timeline_check',
    response_format='json',
    description='按问题与用户方案调整多个时间线事件（system 由调用点内联）',
)

# ==================== 第二批登记：characters ====================
# 说明：本组为角色全流程提示词（生成 / 润色 / 检测 / 优化 / 从大纲提取 / 从卷提取）。
# `characters.check` 虽属校验类，但只服务角色质量闭环、不参与提示词优化流水线
# （`apps.prompt` 的优化场景仅登记 chapter / volume / note 三个场景），
# 故与 chapter 的评分 / 校验类同样按可编辑处理。
# 另：`CHARACTER_OUTPUT_SCHEMA` 是注入 `chapter.state_extract` 与 from_outline / from_volume
# 的变量值，非提示词本体，故不单独登记。

_CHARACTERS_GENERATE = PromptDef(
    key='characters.generate',
    app='characters',
    name='角色生成',
    group='角色',
    system_prompt=CHARACTER_GENERATE_SYSTEM_PROMPT,
    user_prompt_template=CHARACTER_GENERATE_USER_PROMPT,
    variables=(
        PromptVariable(name='genre_name', label='题材名称', sample='玄幻/仙侠'),
        PromptVariable(name='genre_guide', label='题材构建指引', description='取自 apps.characters.prompts.get_genre_guide()', sample='【示例】题材专属的角色构建指引……'),
        PromptVariable(name='worldview', label='世界观设定', sample='【示例】灵气复苏，宗门林立。'),
        PromptVariable(name='existing_characters', label='已有角色列表', description='无已有角色时为「暂无其他角色」', sample='暂无其他角色'),
        PromptVariable(name='count', label='生成数量描述', sample='合适数量的'),
        PromptVariable(name='requirement', label='用户需求描述', sample='【示例】生成几个与主角对立的反派。'),
        PromptVariable(name='extra_requirements', label='补充要求', sample='请生成一个符合用户描述的角色。'),
    ),
    llm_scene='character_design',
    response_format='json',
    description='按用户需求生成单个 / 批量角色',
)

_CHARACTERS_POLISH = PromptDef(
    key='characters.polish',
    app='characters',
    name='角色润色',
    group='角色',
    system_prompt=CHARACTER_POLISH_SYSTEM_PROMPT,
    user_prompt_template=CHARACTER_POLISH_USER_PROMPT,
    variables=(
        PromptVariable(name='genre_name', label='题材名称', sample='玄幻/仙侠'),
        PromptVariable(name='genre_guide', label='题材构建指引', description='取自 apps.characters.prompts.get_genre_guide()', sample='【示例】题材专属的角色构建指引……'),
        PromptVariable(name='worldview', label='世界观设定', sample='【示例】灵气复苏，宗门林立。'),
        PromptVariable(name='existing_characters', label='已有角色列表', description='无已有角色时为「暂无其他角色」', sample='暂无其他角色'),
        PromptVariable(name='character_data', label='待润色角色 JSON', sample='{"name": "林川", "role_type": "主角"}'),
    ),
    llm_scene='character_polish',
    response_format='json',
    description='在不改变核心设定的前提下深化单个角色',
)

_CHARACTERS_CHECK = PromptDef(
    key='characters.check',
    app='characters',
    name='角色设定检测',
    group='角色',
    system_prompt=CHARACTER_CHECK_SYSTEM_PROMPT,
    user_prompt_template=CHARACTER_CHECK_USER_PROMPT,
    variables=(
        PromptVariable(name='worldview', label='世界观设定', sample='【示例】灵气复苏，宗门林立。'),
        PromptVariable(name='characters_data', label='全部角色数据', sample='【示例】角色数据列表……'),
    ),
    llm_scene='character_check',
    response_format='json',
    editable=False,
    description='排查全部角色的逻辑矛盾 / 设定冲突 / 内容缺失',
)

_CHARACTERS_OPTIMIZE = PromptDef(
    key='characters.optimize',
    app='characters',
    name='角色问题修复',
    group='角色',
    system_prompt=CHARACTER_OPTIMIZE_SYSTEM_PROMPT,
    user_prompt_template=CHARACTER_OPTIMIZE_USER_PROMPT,
    variables=(
        PromptVariable(name='worldview', label='世界观设定', sample='【示例】灵气复苏，宗门林立。'),
        PromptVariable(name='characters_data', label='涉及角色数据', sample='【示例】角色数据列表……'),
        PromptVariable(name='issues_with_instructions', label='问题列表与优化指示', sample='问题1：\n  类型：设定冲突\n  涉及角色：林川\n  问题描述：……\n  用户指示：请自动优化'),
    ),
    llm_scene='character_polish',
    response_format='json',
    description='按检测结果与用户指示批量修正角色设定',
)

_CHARACTERS_FROM_OUTLINE = PromptDef(
    key='characters.from_outline',
    app='characters',
    name='从大纲提取角色',
    group='角色',
    system_prompt=CHARACTER_FROM_OUTLINE_SYSTEM_PROMPT,
    user_prompt_template=CHARACTER_FROM_OUTLINE_USER_PROMPT,
    variables=(
        PromptVariable(name='character_output_schema', label='角色输出结构说明', description='取自 apps.characters.prompts.CHARACTER_OUTPUT_SCHEMA', sample='【示例】- name: 角色名……'),
        PromptVariable(name='worldview', label='世界观设定', sample='【示例】灵气复苏，宗门林立。'),
        PromptVariable(name='existing_characters', label='已有角色列表', description='无已有角色时为「暂无已有角色」', sample='暂无已有角色'),
        PromptVariable(name='outline_content', label='小说大纲', sample='【示例】大纲正文……'),
    ),
    llm_scene='character_design',
    response_format='json',
    description='从定稿大纲中识别并提取全部出场角色（SSE 流式）',
)

_CHARACTERS_FROM_VOLUME = PromptDef(
    key='characters.from_volume',
    app='characters',
    name='从卷提取角色',
    group='角色',
    system_prompt=CHARACTER_FROM_VOLUME_SYSTEM_PROMPT,
    user_prompt_template=CHARACTER_FROM_VOLUME_USER_PROMPT,
    variables=(
        PromptVariable(name='character_output_schema', label='角色输出结构说明', description='取自 apps.characters.prompts.CHARACTER_OUTPUT_SCHEMA', sample='【示例】- name: 角色名……'),
        PromptVariable(name='worldview', label='世界观设定', sample='【示例】灵气复苏，宗门林立。'),
        PromptVariable(name='existing_characters', label='已有角色列表', description='无已有角色时为「暂无已有角色」', sample='暂无已有角色'),
        PromptVariable(name='volume_content', label='卷内容', description='卷标题 + 卷摘要 + 卷大纲拼接', sample='卷标题：觉醒与立足\n卷摘要：……\n卷大纲：……'),
    ),
    llm_scene='character_design',
    response_format='json',
    description='从指定卷大纲中提取本卷新增角色（SSE 流式）',
)

#: 全部已登记提示词（按登记顺序）
_ALL_PROMPTS = (
    _NOTE_POLISH,
    _CHAPTER_CONTENT_GENERATE,
    _VOLUME_SINGLE_GENERATE,
    _VOLUME_STRUCTURE_ANALYZE,
    _VOLUME_SPLIT,
    _VOLUME_SINGLE_OPTIMIZE,
    _VOLUME_CHAT,
    _VOLUME_QUALITY_EVAL,
    _WORLDVIEW_DOC_BUILD,
    _WORLDVIEW_FACTION_EXTRACT,
    _OUTLINE_BUILD,
    _OUTLINE_CONFLICT_CHECK,
    _PROJECT_INFO_OPTIMIZE,
    _PROJECT_TITLE_SUGGEST,
    _CHAPTER_OUTLINE_GENERATE,
    _CHAPTER_SPLIT,
    _CHAPTER_SPLIT_BY_PLOT,
    _CHAPTER_VERIFY,
    _CHAPTER_VERIFY_FIX,
    _CHAPTER_CHAT_WRITE,
    _CHAPTER_STATE_EXTRACT,
    _CHAPTER_READER_REVIEW,
    _CHAPTER_BATCH_CHECK,
    _CHAPTER_BATCH_FIX,
    _TIMELINE_GENERATE,
    _TIMELINE_INCREMENTAL,
    _TIMELINE_SINGLE_OPTIMIZE,
    _TIMELINE_GENERATE_FIELDS,
    _TIMELINE_MERGE,
    _TIMELINE_CHECK,
    _TIMELINE_CHECK_OPTIMIZE,
    _CHARACTERS_GENERATE,
    _CHARACTERS_POLISH,
    _CHARACTERS_CHECK,
    _CHARACTERS_OPTIMIZE,
    _CHARACTERS_FROM_OUTLINE,
    _CHARACTERS_FROM_VOLUME,
)

#: key → PromptDef
PROMPT_REGISTRY: dict = {d.key: d for d in _ALL_PROMPTS}


def get_prompt_def(key: str) -> PromptDef:
    """按 key 取注册表定义；不存在直接抛 KeyError（fail fast，D-17）"""
    return PROMPT_REGISTRY[key]
