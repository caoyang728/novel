"""样本抽取 - 从项目数据中抽取用于优化的代表性样本

样本结构：
    {
        "label": "第3章 觉醒",          # 便于前端展示
        "variables": {...},              # 渲染提示词模板的变量（必须可 JSON 序列化）
    }

抽取策略：
- 开篇、30%、50%、70% 位置、以及收尾样本，覆盖不同阶段
- 由 `select_samples` 统一做均匀抽样，保证每轮使用同一批样本（公平对比）
"""
from loguru import logger


def evenly_pick(items, count):
    """从有序列表中均匀抽取 count 个元素（保持原顺序，数量不足时全量返回）"""
    if count <= 0 or not items:
        return []
    if len(items) <= count:
        return list(items)
    step = len(items) / count
    picked = []
    for i in range(count):
        idx = min(int(round(i * step)), len(items) - 1)
        if idx not in picked:
            picked.append(idx)
    # 补足（去重后可能不足）
    idx = 0
    while len(picked) < count and idx < len(items):
        if idx not in picked:
            picked.append(idx)
        idx += 1
    return [items[i] for i in sorted(picked)]


def select_samples(candidates, count):
    """从候选样本中均匀抽取 count 个"""
    return evenly_pick(list(candidates or []), count)


def _truncate(text, limit):
    text = text or ''
    return text if len(text) <= limit else text[-limit:]


def _safe_call(fn, project, default=None):
    """样本构建容错：任一场景数据缺失时不影响整体流程"""
    try:
        return fn(project)
    except Exception as e:  # pragma: no cover - 依赖真实数据的兜底分支
        logger.warning(f'[apps.prompt] 构建样本失败: {e}')
        return default if default is not None else []


# ==================== 共享辅助函数 ====================


def _get_latest_outline(project):
    """获取项目最新版本的大纲内容"""
    from apps.outline.models import Outline
    outline = Outline.objects.filter(project=project, is_deleted=False).order_by('-version').first()
    return outline.content if outline else ''


def _volume_outline_text(volume):
    """卷大纲文本视图（统一取词入口，5.1c）：有 plan 派生 markdown，无 plan 回落 content / summary

    试渲染取样属「展示」类消费，固定 markdown；截断场景（如 5000 字）**必须**
    markdown，JSON 被截断会产出半截非法结构。
    """
    from apps.volume.services import VolumeService
    return VolumeService.outline_text(volume)


def _get_latest_volume_version(project):
    """获取项目「最新未删除卷版本」——提示词样本的版本锚点（D8：软删版本不参与）"""
    from apps.volume.models import VolumeVersion
    return (
        VolumeVersion.objects.filter(project=project, is_deleted=False)
        .order_by('-version')
        .first()
    )


def _get_latest_volumes(project):
    """获取项目最新卷版本的所有卷（按卷号排序）"""
    from apps.volume.models import Volume
    volume_version = _get_latest_volume_version(project)
    if volume_version is None:
        return []
    return list(
        Volume.objects.filter(volume_version=volume_version)
        .select_related('volume_version__outline')
        .order_by('volume_number')
    )


def _get_latest_worldview(project):
    """获取项目最新版本的世界观内容"""
    from apps.worldview.models import WorldView
    wv = WorldView.objects.filter(project=project, is_deleted=False).order_by('-version').first()
    return wv.content if wv else ''


def _get_characters(project, volume_version=None):
    """获取项目未删除的角色（传入卷版本时按版本收窄）"""
    from apps.characters.models import Character
    qs = Character.objects.filter(project=project, is_deleted=False)
    if volume_version is not None:
        qs = qs.filter(volume_version=volume_version)
    return list(qs.order_by('role_type', 'name'))


def _format_characters_list(characters):
    """格式化角色列表为可读文本"""
    if not characters:
        return '暂无其他角色'
    lines = []
    for c in characters:
        parts = [f'- {c.name}（{c.role_type or "未知"}）']
        if c.faction:
            parts[0] += f'，{c.faction}'
        if c.identity:
            parts.append(f'  身份：{c.identity}')
        lines.append('\n'.join(parts))
    return '\n'.join(lines)


def _format_events(events):
    """格式化时间线事件列表"""
    lines = []
    for e in events:
        time_str = e.format_time_range()
        lines.append(f'【{e.title}】{time_str}\n{e.description or "（暂无描述）"}')
    return '\n\n'.join(lines)


# ==================== chapter_content_generate ====================


def _build_chapter_content(project):
    from apps.chapter.models import ChapterList
    from utils.helpers import (
        format_characters_context,
        format_timeline_context,
        format_worldview_context,
    )

    worldview = format_worldview_context(project)
    characters = format_characters_context(project)
    timeline = format_timeline_context(project)
    min_words = project.min_words_per_chapter or 3000

    chapters = list(
        ChapterList.objects.filter(volume__project=project)
        .select_related('volume')
        .order_by('volume__volume_version__version', 'chapter_number')
    )

    candidates = []
    for chapter in chapters:
        if not (chapter.summary or '').strip():
            # 章节正文生成依赖章节概述，无概述的章节不作为样本
            continue
        volume = chapter.volume

        prev_chapter = (
            ChapterList.objects.filter(volume=volume, chapter_number=chapter.chapter_number - 1)
            .only('content')
            .first()
        )
        prev_tail = _truncate(prev_chapter.content if prev_chapter else '', 800) or '（本章为开篇，无上一章内容）'

        next_chapters = list(
            ChapterList.objects.filter(volume=volume, chapter_number__gt=chapter.chapter_number)
            .order_by('chapter_number')[:3]
        )
        if next_chapters:
            next_ctx = '\n'.join(
                f'第{c.chapter_number}章 {c.title}：{c.summary}' for c in next_chapters
            )
        else:
            next_ctx = '（本章为卷末，无后续章节）'

        candidates.append({
            'label': f'第{chapter.chapter_number}章 {chapter.title or ""}'.strip(),
            'variables': {
                'worldview': worldview,
                'characters': characters,
                'volume_outline': _volume_outline_text(volume) or '（暂无卷大纲）',
                'min_words_per_chapter': min_words,
                'chapter_number': chapter.chapter_number,
                'volume_number': volume.volume_number,
                'volume_title': volume.title,
                'volume_summary': volume.summary or '',
                'chapter_title': chapter.title,
                'chapter_summary': chapter.summary,
                'prev_chapter_tail': prev_tail,
                'prev_chapters_context': '（暂无）',
                'next_chapters_context': next_ctx,
                'character_dynamic_states': '（暂无）',
                'character_trajectories': '（暂无）',
                'relationship_subgraph': '（暂无）',
                'timeline_context': timeline,
                'location_context': '（暂无）',
                'relevant_history': '（暂无）',
            },
        })
    return candidates


# ==================== volume_single_generate ====================


def _build_volume_single(project):
    from apps.volume.models import Volume
    from utils.helpers import (
        format_characters_context,
        format_timeline_context,
        format_worldview_context,
    )

    volume_version = _get_latest_volume_version(project)
    if volume_version is None:
        return []

    volumes = list(
        Volume.objects.filter(volume_version=volume_version)
        .select_related('volume_version__outline')
        .order_by('volume_number')
    )
    if not volumes:
        return []

    worldview = format_worldview_context(project)
    characters = format_characters_context(project, volume_version)
    timeline = format_timeline_context(project, volume_version)

    candidates = []
    start_chapter = 1
    for volume in volumes:
        chapter_count = volume.chapter_count or 10
        end_chapter = start_chapter + chapter_count - 1

        prev = None
        if volume.volume_number > 1:
            prev = next((v for v in volumes if v.volume_number == volume.volume_number - 1), None)
        previous_volume_context = ''
        if prev:
            previous_volume_context = (
                f'【上一卷】第{prev.volume_number}卷 {prev.title}\n'
                f'摘要：{prev.summary}\n'
                f'卷大纲：{_volume_outline_text(prev)[:2000]}'
            )

        candidates.append({
            'label': f'第{volume.volume_number}卷 {volume.title}',
            'variables': {
                'outline': (volume.volume_version.outline.content if volume.volume_version.outline else '') or '（暂无大纲）',
                'worldview': worldview,
                'characters': characters,
                'timeline': timeline,
                'volume_outline': volume.summary or '',
                'volume_number': volume.volume_number,
                'title': volume.title,
                'chapter_count': chapter_count,
                'start_chapter': start_chapter,
                'end_chapter': end_chapter,
                'previous_volume_context': previous_volume_context or '（本卷为第一卷，无上一卷内容）',
            },
        })
        start_chapter = end_chapter + 1

    return candidates


# ==================== chapter_outline_generate ====================


def _build_chapter_outline_generate(project):
    from apps.volume.models import Volume
    volume_version = _get_latest_volume_version(project)
    if volume_version is None:
        return []
    volumes = list(
        Volume.objects.filter(volume_version=volume_version)
        .select_related('volume_version__outline').order_by('volume_number')
    )
    if not volumes:
        return []
    outline_content = volumes[0].volume_version.outline.content if volumes[0].volume_version.outline else ''
    characters = _format_characters_list(_get_characters(project, volume_version))
    # 与生产同源：卷级约束 / 卷大纲（结构化 plan 优先）直接复用任务层装配方法，避免双实现漂移
    from apps.chapter.services import ChapterSummaryTaskService

    candidates = []
    for vol in volumes:
        chapters_in_vol = list(
            vol.chapter_list.order_by('chapter_number')
        )
        existing = '\n'.join(
            f'第{c.chapter_number}章 {c.title}：{c.summary}' for c in chapters_in_vol if c.summary
        ) or '暂无'
        candidates.append({
            'label': f'第{vol.volume_number}卷 {vol.title}',
            'variables': {
                'volume_number': vol.volume_number,
                'volume_title': vol.title,
                'volume_summary': vol.summary or '',
                'characters': characters,
                'volume_constraints': ChapterSummaryTaskService.build_volume_constraints(vol),
                'chapter_count_section': f'本次生成章节数：{vol.chapter_count or 10}章',
                'volume_outline': ChapterSummaryTaskService.build_volume_outline(vol)
                or '（暂无卷大纲）',
                'chapter_count_requirement': '请严格按照本次生成章节数生成章节，',
                'existing_chapters_info': existing,
                'gap_instruction': '根据卷大纲的内容，为每个章节生成标题和概述',
                'chapter_count_rule': (f'本次章节数量必须为{vol.chapter_count or 10}章，不能多也不能少'),
            },
        })
    return candidates


# ==================== chapter_split ====================


def _build_chapter_split(project):
    from apps.chapter.models import ChapterList
    chapters = list(
        ChapterList.objects.filter(volume__project=project, status='draft')
        .select_related('volume')
        .order_by('volume__volume_version__version', 'chapter_number')
    )
    candidates = []
    for chapter in chapters:
        if not (chapter.content or '').strip():
            continue
        volume = chapter.volume
        next_ch = ChapterList.objects.filter(
            volume=volume, chapter_number=chapter.chapter_number + 1
        ).only('chapter_number').first()
        next_num = next_ch.chapter_number if next_ch else chapter.chapter_number + 1
        candidates.append({
            'label': f'第{chapter.chapter_number}章 {chapter.title}',
            'variables': {
                'volume_title': volume.title,
                'volume_summary': volume.summary or '',
                'volume_outline': _volume_outline_text(volume) or '',
                'chapter_number': chapter.chapter_number,
                'chapter_title': chapter.title,
                'chapter_content': chapter.content,
                'next_chapter_number': next_num,
            },
        })
    return candidates


# ==================== chapter_split_by_plot ====================


def _build_chapter_split_by_plot(project):
    return _build_chapter_split(project)


# ==================== chapter_verify ====================


def _build_chapter_verify(project):
    from apps.chapter.models import ChapterList
    chapters = list(
        ChapterList.objects.filter(volume__project=project, status='draft')
        .select_related('volume')
        .order_by('volume__volume_version__version', 'chapter_number')
    )
    candidates = []
    for chapter in chapters:
        if not (chapter.content or '').strip():
            continue
        volume = chapter.volume
        prev_ch = ChapterList.objects.filter(
            volume=volume, chapter_number=chapter.chapter_number - 1
        ).only('content').first()
        prev_content = prev_ch.content if prev_ch else ''
        next_ch = ChapterList.objects.filter(
            volume=volume, chapter_number=chapter.chapter_number + 1
        ).only('summary').first()
        next_summary = (next_ch.summary if next_ch else '') or ''
        candidates.append({
            'label': f'第{chapter.chapter_number}章 {chapter.title}',
            'variables': {
                'volume_title': volume.title,
                'volume_summary': volume.summary or '',
                'volume_outline': _volume_outline_text(volume) or '',
                'prev_chapter_content': _truncate(prev_content, 2000) or '（本章为开篇，无上一章内容）',
                'next_chapter_summary': next_summary or '（本章为卷末，无下一章）',
                'related_characters': _format_characters_list(_get_characters(project)),
                'chapter_number': chapter.chapter_number,
                'chapter_title': chapter.title,
                'chapter_content': chapter.content,
            },
        })
    return candidates


# ==================== chapter_verify_fix ====================


def _build_chapter_verify_fix(project):
    from apps.chapter.models import ChapterList
    chapters = list(
        ChapterList.objects.filter(volume__project=project, status='draft')
        .select_related('volume')
        .order_by('volume__volume_version__version', 'chapter_number')
    )
    candidates = []
    for chapter in chapters:
        if not (chapter.content or '').strip():
            continue
        volume = chapter.volume
        candidates.append({
            'label': f'第{chapter.chapter_number}章 {chapter.title}',
            'variables': {
                'volume_title': volume.title,
                'volume_summary': volume.summary or '',
                'chapter_number': chapter.chapter_number,
                'chapter_title': chapter.title,
                'chapter_content': chapter.content,
                'issues_text': '（请根据校验结果填写具体问题）',
            },
        })
    return candidates


# ==================== chapter_chat_write ====================


def _build_chapter_chat_write(project):
    """对话写作 —— 需要交互历史，仅提供项目上下文 + 占位消息"""
    from apps.chapter.models import ChapterList
    chapters = list(
        ChapterList.objects.filter(volume__project=project, status='draft')
        .select_related('volume')
        .order_by('volume__volume_version__version', 'chapter_number')
    )
    if not chapters:
        return []
    # 取第一个有内容的章节作为样本
    ch = next((c for c in chapters if c.content), chapters[0])
    volume = ch.volume
    return [{
        'label': f'第{ch.chapter_number}章 {ch.title}（对话写作样本）',
        'variables': {
            'volume_title': volume.title,
            'volume_summary': volume.summary or '',
            'volume_outline': _volume_outline_text(volume) or '',
            'chapter_number': ch.chapter_number,
            'chapter_title': ch.title,
            'chapter_summary': ch.summary or '',
            'chapter_content': ch.content or '（本章暂无内容）',
            'prev_chapter_tail': '（暂无）',
            'next_chapter_summary': '（暂无）',
            'history': '（首次对话，无历史记录）',
            'user_message': '请继续写下去',
        },
    }]


# ==================== chapter_state_extract ====================


def _build_chapter_state_extract(project):
    """角色状态提取 —— 需要 characters_with_states（从 dynamic_states 获取）"""
    from apps.chapter.models import ChapterList
    characters = _get_characters(project)
    if not characters:
        return []
    # 构造带状态的角色信息
    states_parts = []
    for c in characters:
        state_info = c.name
        if c.dynamic_states:
            state_info += '：' + ', '.join(f'{k}={v}' for k, v in c.dynamic_states.items())
        states_parts.append(state_info)
    characters_with_states = '\n'.join(states_parts)

    chapters = list(
        ChapterList.objects.filter(volume__project=project, status='draft')
        .order_by('volume__volume_version__version', 'chapter_number')
    )
    if not chapters:
        return []
    ch = next((c for c in chapters if c.content), chapters[0])
    return [{
        'label': f'第{ch.chapter_number}章 {ch.title}（状态提取样本）',
        'variables': {
            'character_output_schema': '请按照角色输出格式提取',
            'timeline_event_output_schema': '请按照事件输出格式提取',
            'characters_with_states': characters_with_states,
            'chapter_content': ch.content,
        },
    }]


# ==================== chapter_batch_fix ====================


def _build_chapter_batch_fix(project):
    """批量修复 —— 需要 issues_text，仅提供章节内容 + 占位"""
    from apps.chapter.models import ChapterList
    chapters = list(
        ChapterList.objects.filter(volume__project=project, status='draft')
        .select_related('volume')
        .order_by('volume__volume_version__version', 'chapter_number')
    )
    if not chapters:
        return []
    chapters_text = '\n\n'.join(
        f'=== 第{c.chapter_number}章 {c.title} ===\n{c.content[:3000]}'
        for c in chapters[:5] if c.content
    )
    volume = chapters[0].volume
    return [{
        'label': f'{volume.title} 前{min(len(chapters), 5)}章批量修复',
        'variables': {
            'volume_title': volume.title,
            'volume_summary': volume.summary or '',
            'chapters_text': chapters_text or '（暂无章节内容）',
            'issues_text': '（请根据校验报告填写具体问题）',
        },
    }]


# ==================== volume_structure_analyze ====================


def _build_volume_structure_analyze(project):
    worldview = _get_latest_worldview(project)
    outline = _get_latest_outline(project)
    characters = _format_characters_list(_get_characters(project))
    if not worldview and not outline:
        return []
    from apps.project.utils import build_length_target_hint
    return [{
        'label': f'{project.title} 卷结构分析',
        'variables': {
            'worldview': worldview or '（暂无世界观）',
            'outline': outline or '（暂无大纲）',
            'characters': characters,
            'length_target': build_length_target_hint(
                project.planned_words, project.min_words_per_chapter,
                ask_when_missing=False,
            ),
        },
    }]


# ==================== volume_single_optimize ====================


def _build_volume_single_optimize(project):
    volumes = _get_latest_volumes(project)
    if not volumes:
        return []
    worldview = _get_latest_worldview(project)
    outline = _get_latest_outline(project)
    characters = _format_characters_list(_get_characters(project))
    candidates = []
    for vol in volumes:
        content = _volume_outline_text(vol)
        if not content.strip():
            continue
        candidates.append({
            'label': f'第{vol.volume_number}卷 {vol.title}',
            'variables': {
                'worldview': worldview or '（暂无世界观）',
                'outline': outline or '（暂无大纲）',
                'characters': characters,
                'volume_number': vol.volume_number,
                'volume_title': vol.title,
                'volume_summary': vol.summary or '',
                'current_content': content,
                'user_feedback': '请优化本卷内容的一致性和可读性',
            },
        })
    return candidates


# ==================== volume_chat ====================


def _build_volume_chat(project):
    """卷对话写作 —— 需要交互历史，仅提供上下文 + 占位消息"""
    volumes = _get_latest_volumes(project)
    if not volumes:
        return []
    worldview = _get_latest_worldview(project)
    outline = _get_latest_outline(project)
    characters = _format_characters_list(_get_characters(project))
    vol = volumes[-1]
    volumes_list = '\n'.join(
        f'第{v.volume_number}卷 {v.title}' for v in volumes
    )
    return [{
        'label': f'第{vol.volume_number}卷 {vol.title}（对话写作样本）',
        'variables': {
            'worldview': worldview or '（暂无世界观）',
            'outline': outline or '（暂无大纲）',
            'characters': characters,
            'current_volume_number': vol.volume_number,
            'current_volume_title': vol.title,
            'current_volume_summary': vol.summary or '',
            'current_content': _volume_outline_text(vol) or '（本卷暂无详细内容）',
            'volumes_list': volumes_list,
            'history': '（首次对话，无历史记录）',
            'message': '请继续写下去',
        },
    }]


# ==================== worldview_doc_build ====================


def _build_worldview_doc_build(project):
    from apps.worldview.models import WorldView
    from apps.worldview.prompts import build_worldview_genre_guide

    wv = WorldView.objects.filter(project=project, is_deleted=False).order_by('-version').first()

    # 变量与注册表 `worldview.doc_build` 声明保持一致：
    # current_doc / genre_guide / novel_name / user_input
    return [{
        'label': f'{project.title} 世界观构建',
        'variables': {
            'current_doc': wv.content if wv else '（首次构建，暂无现有文档）',
            'genre_guide': build_worldview_genre_guide(getattr(project, 'genre', '') or 'general'),
            'novel_name': project.title,
            'user_input': '请为这部小说构建完整的世界观设定',
        },
    }]


# ==================== worldview_faction_extract ====================
# remove: 死代码（前端无入口），2026-09-26 软删除标记


def _remove_build_worldview_faction_extract(project):
    worldview = _get_latest_worldview(project)
    if not worldview:
        return []
    return [{
        'label': f'{project.title} 阵营索引提取',
        'variables': {
            'doc_content': worldview,
        },
    }]


# ==================== outline_build ====================


def _build_outline_build(project):
    from apps.outline.prompts import build_outline_genre_guide
    from apps.project.utils import build_length_target_hint

    worldview = _get_latest_worldview(project)
    characters = _format_characters_list(_get_characters(project))
    from apps.outline.models import Outline
    outline = Outline.objects.filter(project=project, is_deleted=False).order_by('-version').first()

    # 变量与注册表 `outline.build` 声明保持一致：
    # worldview_context / characters_context / current_outline / genre_guide / novel_name / length_target / user_input
    return [{
        'label': f'{project.title} 大纲构建',
        'variables': {
            'worldview_context': worldview or '（暂无世界观）',
            'characters_context': characters,
            'current_outline': outline.content if outline else '（首次构建，暂无现有大纲）',
            'genre_guide': build_outline_genre_guide(getattr(project, 'genre', '') or 'general'),
            'novel_name': project.title,
            # 试渲染与线上一致：未指定字数时走「向作者提问」分支
            'length_target': build_length_target_hint(
                project.planned_words, project.min_words_per_chapter,
                ask_when_missing=True,
            ),
            'user_input': '请为这部小说构建完整的故事大纲',
        },
    }]


# ==================== project_description_enhance ====================


def _build_project_description_enhance(project):
    worldview = _get_latest_worldview(project)
    outline = _get_latest_outline(project)
    return [{
        'label': f'{project.title} 项目信息优化',
        'variables': {
            'optimize_instruction': '同时优化书名与简介。',
            'title': project.title,
            'description': project.description or '（暂无简介）',
            'worldview': worldview or '（暂无世界观）',
            'outline': outline or '（暂无大纲）',
        },
    }]


# ==================== project_title_candidates ====================


def _build_project_title_candidates(project):
    outline = _get_latest_outline(project)
    if (project.title or '').strip():
        reference = f'当前书名：{project.title}\n请保留原名的立意与关键词，改写得更抓人。'
    elif outline:
        reference = f'小说大纲：\n{outline}\n当前还没有书名，请从大纲中提炼。'
    else:
        return []
    return [{
        'label': f'{project.title or "未命名"} 书名候选',
        'variables': {
            'reference': reference,
        },
    }]


# ==================== timeline_generate ====================


def _build_timeline_generate(project):
    worldview = _get_latest_worldview(project)
    if not worldview:
        return []
    # 世界观分段
    lines = worldview.split('\n')
    setting = '\n'.join(lines[:len(lines) // 3]) or '（暂无设定）'
    history = '\n'.join(lines[len(lines) // 3:2 * len(lines) // 3]) or '（暂无历史）'
    foundation = '\n'.join(lines[2 * len(lines) // 3:]) or '（暂无基础）'
    return [{
        'label': f'{project.title} 时间线生成',
        'variables': {
            'project_title': project.title,
            'worldview_setting': setting,
            'worldview_history': history,
            'worldview_foundation': foundation,
            'extra_prompt': '请根据世界观设定生成完整的故事时间线',
        },
    }]


# ==================== timeline_incremental ====================


def _build_timeline_incremental(project):
    from apps.timeline.models import TimelineEvent
    outline = _get_latest_outline(project)
    events = list(TimelineEvent.objects.filter(project=project, is_active=True))
    if not events:
        return []
    return [{
        'label': f'{project.title} 时间线增量修改',
        'variables': {
            'project_title': project.title,
            'outline': outline or '（暂无大纲）',
            'current_timeline': _format_events(events),
            'user_input': '请根据最新剧情调整时间线',
        },
    }]


# ==================== timeline_single_optimize ====================


def _build_timeline_single_optimize(project):
    from apps.timeline.models import TimelineEvent
    outline = _get_latest_outline(project)
    events = list(TimelineEvent.objects.filter(project=project, is_active=True))
    candidates = []
    for event in events[:10]:
        time_range = event.format_time_range_for_llm()
        candidates.append({
            'label': f'{event.title}',
            'variables': {
                'project_title': project.title,
                'outline': outline or '（暂无大纲）',
                'title': event.title,
                'time_range': time_range,
                'content': event.description or '',
                'context_section': f'发生地点：{event.location or "未知"}',
            },
        })
    return candidates


# ==================== timeline_generate_fields ====================


def _build_timeline_generate_fields(project):
    from apps.timeline.models import TimelineEvent
    outline = _get_latest_outline(project)
    events = list(TimelineEvent.objects.filter(project=project, is_active=True))
    candidates = []
    for event in events[:10]:
        candidates.append({
            'label': f'{event.title} 字段生成',
            'variables': {
                'project_title': project.title,
                'outline': outline or '（暂无大纲）',
                'description': f'事件：{event.title}\n{event.description or ""}',
                'context_section': f'发生地点：{event.location or "未知"}，类型：{event.get_event_type_display()}',
            },
        })
    return candidates


# ==================== timeline_merge ====================


def _build_timeline_merge(project):
    """事件合并 —— 需要前端选择待合并的事件，不提供静态样本"""
    return []


# ==================== timeline_check ====================


def _build_timeline_check(project):
    from apps.timeline.models import TimelineEvent
    outline = _get_latest_outline(project)
    events = list(TimelineEvent.objects.filter(project=project, is_active=True))
    if not events:
        return []
    return [{
            'label': f'{project.title} 时间线检查',
            'variables': {
                'project_title': project.title,
                'outline': outline or '（暂无大纲）',
                'current_timeline': _format_events(events),
            },
    }]


# ==================== timeline_check_optimize ====================


def _build_timeline_check_optimize(project):
    """时间线修复 —— 需要检查结果 + 用户解决方案，不提供静态样本"""
    return []


# ==================== characters_generate ====================


def _build_characters_generate(project):
    worldview = _get_latest_worldview(project)
    characters = _get_characters(project)
    if not worldview:
        return []
    existing = _format_characters_list(characters) if characters else '暂无已有角色'
    genre_map = {'xuanhuan': '玄幻', 'urban': '都市', 'sci_fi': '科幻', 'fantasy': '奇幻', 'romance': '言情', 'general': '通用'}
    genre_name = genre_map.get(project.genre, project.genre)
    return [{
        'label': f'{project.title} 角色生成（{genre_name}）',
        'variables': {
            'genre_name': genre_name,
            'genre_guide': f'请按照{genre_name}题材的风格创作角色',
            'worldview': worldview,
            'existing_characters': existing,
            'count': '3',
            'requirement': '请为这部小说生成3个主要角色',
            'extra_requirements': '角色需要有鲜明的性格特点和成长弧线',
        },
    }]


# ==================== characters_polish ====================


def _build_characters_polish(project):
    worldview = _get_latest_worldview(project)
    characters = _get_characters(project)
    if not characters:
        return []
    genre_map = {'xuanhuan': '玄幻', 'urban': '都市', 'sci_fi': '科幻', 'fantasy': '奇幻', 'romance': '言情', 'general': '通用'}
    genre_name = genre_map.get(project.genre, project.genre)
    existing = _format_characters_list(characters)
    candidates = []
    for c in characters[:5]:
        char_data = f'姓名：{c.name}\n类型：{c.role_type}\n'
        if c.identity:
            char_data += f'身份：{c.identity}\n'
        if c.content:
            char_data += c.content[:2000]
        candidates.append({
            'label': f'润色 {c.name}',
            'variables': {
                'genre_name': genre_name,
                'genre_guide': f'请按照{genre_name}题材的风格润色角色',
                'worldview': worldview or '（暂无世界观）',
                'existing_characters': existing,
                'character_data': char_data,
            },
        })
    return candidates


# ==================== characters_optimize ====================


def _build_characters_optimize(project):
    worldview = _get_latest_worldview(project)
    characters = _get_characters(project)
    if not characters:
        return []
    chars_data = '\n\n'.join(
        f'=== {c.name}（{c.role_type}） ===\n{(c.content or "")[:1500]}'
        for c in characters[:5]
    )
    return [{
        'label': f'{project.title} 角色修复',
        'variables': {
            'worldview': worldview or '（暂无世界观）',
            'characters_data': chars_data,
            'issues_with_instructions': '（请根据校验报告填写具体问题和修复指令）',
        },
    }]


# ==================== characters_from_outline ====================


def _build_characters_from_outline(project):
    worldview = _get_latest_worldview(project)
    outline = _get_latest_outline(project)
    characters = _get_characters(project)
    if not outline:
        return []
    existing = _format_characters_list(characters) if characters else '暂无已有角色'
    return [{
        'label': f'{project.title} 从大纲提取角色',
        'variables': {
            'character_output_schema': '请按照角色输出格式提取',
            'worldview': worldview or '（暂无世界观）',
            'existing_characters': existing,
            'outline_content': outline[:5000],
        },
    }]


# ==================== characters_from_volume ====================


def _build_characters_from_volume(project):
    worldview = _get_latest_worldview(project)
    volumes = _get_latest_volumes(project)
    characters = _get_characters(project)
    if not volumes:
        return []
    existing = _format_characters_list(characters) if characters else '暂无已有角色'
    vol = volumes[0]
    return [{
        'label': f'从{vol.title}提取角色',
        'variables': {
            'character_output_schema': '请按照角色输出格式提取',
            'worldview': worldview or '（暂无世界观）',
            'existing_characters': existing,
            'volume_content': _volume_outline_text(vol)[:5000],
        },
    }]


# ==================== note_polish ====================


def _build_note_polish(project):
    from apps.note.models import Note

    notes = Note.objects.filter(project=project).order_by('created_at')
    candidates = []
    for note in notes:
        if not (note.content or '').strip():
            continue
        candidates.append({
            'label': note.title or f'随手记 #{note.pk}',
            'variables': {
                'title_section': f'原标题：{note.title}\n' if note.title else '',
                'content': note.content,
            },
        })
    return candidates


# ==================== judgment / scoring（无静态样本） ====================


def _stub_no_sample(project):
    """评分类 / 校验类提示词无法从项目数据中自动构建静态优化样本"""
    return []


BUILDERS = {
    # chapter
    'chapter_content_generate': _build_chapter_content,
    'chapter_outline_generate': _build_chapter_outline_generate,
    'chapter_split': _build_chapter_split,
    'chapter_split_by_plot': _build_chapter_split_by_plot,
    'chapter_verify': _build_chapter_verify,
    'chapter_verify_fix': _build_chapter_verify_fix,
    'chapter_chat_write': _build_chapter_chat_write,
    'chapter_state_extract': _build_chapter_state_extract,
    'chapter_batch_fix': _build_chapter_batch_fix,
    # volume
    'volume_single_generate': _build_volume_single,
    'volume_structure_analyze': _build_volume_structure_analyze,
    'volume_single_optimize': _build_volume_single_optimize,
    'volume_chat': _build_volume_chat,
    # note
    'note_polish': _build_note_polish,
    # worldview
    'worldview_doc_build': _build_worldview_doc_build,
    # remove: 死代码（前端无入口），2026-09-26 软删除标记
    # 'worldview_faction_extract': _build_worldview_faction_extract,
    # outline
    'outline_build': _build_outline_build,
    # project
    'project_description_enhance': _build_project_description_enhance,
    'project_title_candidates': _build_project_title_candidates,
    # timeline
    'timeline_generate': _build_timeline_generate,
    'timeline_incremental': _build_timeline_incremental,
    'timeline_single_optimize': _build_timeline_single_optimize,
    'timeline_generate_fields': _build_timeline_generate_fields,
    'timeline_merge': _build_timeline_merge,
    'timeline_check': _build_timeline_check,
    'timeline_check_optimize': _build_timeline_check_optimize,
    # chapter (judgment/scoring)
    'chapter_reader_review': _stub_no_sample,
    'chapter_batch_check': _stub_no_sample,
    # characters
    'characters_generate': _build_characters_generate,
    'characters_polish': _build_characters_polish,
    'characters_optimize': _build_characters_optimize,
    'characters_from_outline': _build_characters_from_outline,
    'characters_from_volume': _build_characters_from_volume,
    'characters_check': _stub_no_sample,
    # volume (scoring)
    'volume_quality_eval': _stub_no_sample,
}


# ==================== 入口 ====================


def build_candidates(project, scene_key):
    """按场景构建候选样本列表（返回 [] 表示无可用样本）"""
    builder = BUILDERS.get(scene_key)
    if builder is None:
        logger.warning(f'[apps.prompt] 场景 {scene_key} 未注册样本构建器')
        return []
    if project is None:
        return []
    return _safe_call(builder, project)


def _auto_fixed_variables(prompt_key, project):
    """按项目上下文推导「固定段」里需要的变量值（样例无需手填）

    `worldview.doc_build` 与 `outline.build` 的 system 固定段含 `{genre_guide}`（层3 题材约束层），
    该值与项目题材绑定、不参与优化，因此不要求样例手填；
    样例若显式提供了同名变量，以样例为准（便于按题材差异化评测）。
    """
    if project is None:
        return {}
    genre = getattr(project, 'genre', '') or 'general'
    if prompt_key == 'worldview.doc_build':
        from apps.worldview.prompts import build_worldview_genre_guide
        return {'genre_guide': build_worldview_genre_guide(genre)}
    if prompt_key == 'outline.build':
        from apps.outline.prompts import build_outline_genre_guide
        return {'genre_guide': build_outline_genre_guide(genre)}
    return {}


def build_candidates_from_test_set(prompt_key, project=None):
    """从测试集构建候选样本列表（D-16：不使用项目采样）

    Args:
        prompt_key: 提示词 key（如 'chapter.content_generate'）
        project: 项目实例；用于注入与项目上下文绑定的固定变量（如世界观题材骨架）

    Returns:
        list[dict]: 候选列表，每个候选包含 label 和 variables

    Raises:
        ValueError: 活跃测试样例不足 3 个
    """
    from apps.prompt.models import PromptTestSample
    from apps.prompt.registry import get_prompt_def

    # 获取注册表定义，用于注入 system_prompt_suffix
    try:
        definition = get_prompt_def(prompt_key)
        suffix = getattr(definition, 'system_prompt_suffix', '')
    except KeyError:
        suffix = ''

    auto_vars = _auto_fixed_variables(prompt_key, project)

    samples = list(
        PromptTestSample.objects.filter(key=prompt_key, is_active=True)
        .order_by('id')
    )

    if len(samples) < 3:
        raise ValueError(
            f'测试集不足：{prompt_key} 只有 {len(samples)} 个活跃样例，'
            f'最少需要 3 个。请在「测试集管理」中补充样例。'
        )

    candidates = []
    for sample in samples:
        variables = dict(sample.input_variables) if sample.input_variables else {}
        # 注入与项目上下文绑定的固定变量（样例未显式提供时）
        for name, value in auto_vars.items():
            variables.setdefault(name, value)
        # 注入固定后缀，供生成与评分时拼接完整的 system prompt
        if suffix:
            variables['_system_prompt_suffix'] = suffix
        candidates.append({
            'label': sample.label,
            'variables': variables,
            '_sample_id': sample.pk,  # 保留原始 ID，便于追溯
        })

    return candidates
