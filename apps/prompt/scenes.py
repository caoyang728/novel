"""场景注册表 - 定义「可被优化」的场景及其提示词来源

只登记可优化场景：即「输入样本 → 生成产出 → 可评分」的生成类场景。
非生成类场景（如各类校验/评分场景）不在此登记，前端会标记为不可优化。

提示词本体**不在本文件**：经 `prompt_key` 从 `apps.prompt` 的注册表拿到
（注册表引用各 app `prompts.py` 的**代码常量**，是唯一运行时真源），
避免同一常量在注册表与这里两处引用。

新增场景只需：
1. 在 `apps/prompt/registry.py` 登记 key（含 variables 声明）
2. 在 samples.py 中补充对应的样本构建器
3. 在此处登记 SceneSpec，并填写对应的 `prompt_key`
"""
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class SceneSpec:
    """可优化场景的静态定义"""

    key: str
    name: str
    response_format: str = 'text'
    description: str = ''
    #: 字数目标所在变量名（如 min_words_per_chapter），用于程序化字数检查
    word_count_field: Optional[str] = None
    #: 字数容差（相对目标值的上下浮动比例）
    word_count_tolerance: float = 0.5
    #: 无字数目标时的最小有效字数
    min_length: int = 0
    #: 提示词注册表 key（如 'chapter.content_generate'，见 apps/prompt/registry.py）。
    #: 未登记的 key 留空 —— 表示该场景暂无注册表映射，取词一律走代码常量。
    prompt_key: str = ''
    #: JSON 场景输出必须包含的顶层字段。优化评测的格式守卫按此校验，
    #: 缺失即判该样本 0 分，防止「提示词把输出协议改坏」在评测里被静默放行。
    required_json_fields: tuple = ()


SCENE_SPECS = {
    'chapter_content_generate': SceneSpec(
        key='chapter_content_generate',
        name='章节正文生成',
        description='根据卷大纲、章节概述与上下文创作单章正文（纯文本输出）',
        response_format='text',
        word_count_field='min_words_per_chapter',
        word_count_tolerance=0.5,
        prompt_key='chapter.content_generate',
    ),
    'volume_single_generate': SceneSpec(
        key='volume_single_generate',
        name='单卷生成',
        description='将卷概述扩展为完整的卷大纲（Markdown 输出）',
        response_format='text',
        min_length=500,
        prompt_key='volume.single_generate',
    ),
    'note_polish': SceneSpec(
        key='note_polish',
        name='随手记润色',
        description='把零散剧情草稿整理为规范的小说片段（JSON 输出）',
        response_format='json',
        min_length=50,
        prompt_key='note.polish',
    ),

    # ── chapter ──────────────────────────────────────────────
    'chapter_outline_generate': SceneSpec(
        key='chapter_outline_generate',
        name='章节大纲生成',
        prompt_key='chapter.outline_generate',
        response_format='json',
    ),
    'chapter_split': SceneSpec(
        key='chapter_split',
        name='章节拆分',
        prompt_key='chapter.split',
        response_format='text',
    ),
    'chapter_split_by_plot': SceneSpec(
        key='chapter_split_by_plot',
        name='按剧情拆分章节',
        prompt_key='chapter.split_by_plot',
        response_format='text',
    ),
    'chapter_verify': SceneSpec(
        key='chapter_verify',
        name='章节校验',
        prompt_key='chapter.verify',
        response_format='json',
    ),
    'chapter_verify_fix': SceneSpec(
        key='chapter_verify_fix',
        name='章节校验修复',
        prompt_key='chapter.verify_fix',
        response_format='text',
    ),
    'chapter_chat_write': SceneSpec(
        key='chapter_chat_write',
        name='聊天写作',
        prompt_key='chapter.chat_write',
        response_format='text',
    ),
    'chapter_state_extract': SceneSpec(
        key='chapter_state_extract',
        name='章节状态提取',
        prompt_key='chapter.state_extract',
        response_format='json',
    ),
    'chapter_reader_review': SceneSpec(
        key='chapter_reader_review',
        name='读者视角评审',
        prompt_key='chapter.reader_review',
        response_format='json',
    ),
    'chapter_batch_check': SceneSpec(
        key='chapter_batch_check',
        name='批量章节校验',
        prompt_key='chapter.batch_check',
        response_format='json',
    ),
    'chapter_batch_fix': SceneSpec(
        key='chapter_batch_fix',
        name='批量章节修复',
        prompt_key='chapter.batch_fix',
        response_format='text',
    ),

    # ── volume ───────────────────────────────────────────────
    'volume_structure_analyze': SceneSpec(
        key='volume_structure_analyze',
        name='卷结构分析',
        prompt_key='volume.structure_analyze',
        response_format='text',
    ),
    'volume_single_optimize': SceneSpec(
        key='volume_single_optimize',
        name='单卷优化',
        prompt_key='volume.single_optimize',
        response_format='text',
    ),
    'volume_chat': SceneSpec(
        key='volume_chat',
        name='卷聊天',
        prompt_key='volume.chat',
        response_format='text',
    ),
    'volume_quality_eval': SceneSpec(
        key='volume_quality_eval',
        name='卷质量评估',
        prompt_key='volume.quality_eval',
        response_format='json',
    ),

    # ── worldview ────────────────────────────────────────────
    'worldview_doc_build': SceneSpec(
        key='worldview_doc_build',
        name='世界观文档构建',
        prompt_key='worldview.doc_build',
        response_format='json',
        required_json_fields=('patch_list', 'reply', 'question', 'options'),
    ),
    # remove: 死代码（前端无入口），2026-09-26 软删除标记
    # 'worldview_faction_extract': SceneSpec(
    #     key='worldview_faction_extract',
    #     name='势力提取',
    #     prompt_key='worldview.faction_extract',
    #     response_format='json',
    # ),

    # ── outline ──────────────────────────────────────────────
    'outline_build': SceneSpec(
        key='outline_build',
        name='大纲构建',
        prompt_key='outline.build',
        response_format='json',
        required_json_fields=('patch_list', 'reply', 'question', 'options'),
    ),
    'outline_conflict_check': SceneSpec(
        key='outline_conflict_check',
        name='大纲冲突检查',
        description='把存量大纲迁移到新的世界观锁定版本时，逐条比对并输出修复补丁（JSON 输出）',
        prompt_key='outline.conflict_check',
        response_format='json',
        required_json_fields=('patch_list',),
    ),

    # ── project ──────────────────────────────────────────────
    'project_description_enhance': SceneSpec(
        key='project_description_enhance',
        name='项目信息优化',
        prompt_key='project.description_enhance',
        response_format='text',
    ),
    'project_title_candidates': SceneSpec(
        key='project_title_candidates',
        name='书名候选',
        prompt_key='project.title_candidates',
        response_format='json',
    ),

    # ── timeline ─────────────────────────────────────────────
    'timeline_generate': SceneSpec(
        key='timeline_generate',
        name='时间线生成',
        prompt_key='timeline.generate',
        response_format='json',
    ),
    'timeline_incremental': SceneSpec(
        key='timeline_incremental',
        name='时间线增量更新',
        prompt_key='timeline.incremental',
        response_format='json',
    ),
    'timeline_single_optimize': SceneSpec(
        key='timeline_single_optimize',
        name='单条时间线优化',
        prompt_key='timeline.single_optimize',
        response_format='json',
    ),
    'timeline_generate_fields': SceneSpec(
        key='timeline_generate_fields',
        name='时间线字段生成',
        prompt_key='timeline.generate_fields',
        response_format='json',
    ),
    'timeline_merge': SceneSpec(
        key='timeline_merge',
        name='时间线合并',
        prompt_key='timeline.merge',
        response_format='json',
    ),
    'timeline_check': SceneSpec(
        key='timeline_check',
        name='时间线校验',
        prompt_key='timeline.check',
        response_format='json',
    ),
    'timeline_check_optimize': SceneSpec(
        key='timeline_check_optimize',
        name='时间线校验优化',
        prompt_key='timeline.check_optimize',
        response_format='json',
    ),

    # ── characters ───────────────────────────────────────────
    'characters_generate': SceneSpec(
        key='characters_generate',
        name='角色生成',
        prompt_key='characters.generate',
        response_format='json',
    ),
    'characters_polish': SceneSpec(
        key='characters_polish',
        name='角色润色',
        prompt_key='characters.polish',
        response_format='text',
    ),
    'characters_check': SceneSpec(
        key='characters_check',
        name='角色校验',
        prompt_key='characters.check',
        response_format='json',
    ),
    'characters_optimize': SceneSpec(
        key='characters_optimize',
        name='角色优化',
        prompt_key='characters.optimize',
        response_format='text',
    ),
    'characters_from_outline': SceneSpec(
        key='characters_from_outline',
        name='从大纲提取角色',
        prompt_key='characters.from_outline',
        response_format='json',
    ),
    'characters_from_volume': SceneSpec(
        key='characters_from_volume',
        name='从卷提取角色',
        prompt_key='characters.from_volume',
        response_format='json',
    ),
}


def get_scene_spec(scene_key):
    """获取场景规格，未登记返回 None"""
    return SCENE_SPECS.get(scene_key)


def is_supported(scene_key):
    """该场景是否可优化"""
    return scene_key in SCENE_SPECS


def supported_scene_keys():
    return list(SCENE_SPECS.keys())
