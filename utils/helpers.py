"""
项目级公共工具函数
- safe_parse_json: 安全解析JSON，修复常见LLM输出错误
- format_worldview_context: 格式化世界观设定
- format_characters_context: 格式化人物设定
- format_timeline_context: 格式化时间线
"""
import re
import json
from loguru import logger


# ========== JSON 解析 ==========

def safe_parse_json(raw):
    """安全解析JSON，修复LLM输出中的常见错误（markdown代码块、尾随逗号、未转义控制字符、文本包裹）
    支持：
    1. 纯JSON: {"response": "..."}
    2. markdown包裹: ```json\\n{...}\\n```
    3. 文本前后有附加说明: 一些文字... ```json\\n{...}\\n``` 更多文字...
    4. 任意位置的最外层JSON对象
    """
    s = raw.strip()
    if not s:
        return None

    # 策略1: 尝试提取 markdown 代码块中的JSON（处理文本前有说明的情况）
    md_match = re.search(r'```(?:json)?\s*\n?(.*?)\n?```', s, re.DOTALL)
    if md_match:
        s = md_match.group(1).strip()

    # 策略2: 尝试找到最外层的完整 JSON 对象 { ... }
    first_brace = s.find('{')
    if first_brace >= 0:
        # 从第一个 { 开始，匹配括号
        depth = 0
        in_string = False
        escape_next = False
        json_start = first_brace
        json_end = -1
        for i in range(first_brace, len(s)):
            c = s[i]
            if escape_next:
                escape_next = False
                continue
            if c == '\\':
                escape_next = True
                continue
            if c == '"' and not escape_next:
                in_string = not in_string
                continue
            if not in_string:
                if c == '{':
                    depth += 1
                elif c == '}':
                    depth -= 1
                    if depth == 0:
                        json_end = i + 1
                        break
        if json_end > 0:
            s = s[json_start:json_end]

    # 修复尾随逗号
    s = re.sub(r',\s*}', '}', s)
    s = re.sub(r',\s*]', ']', s)

    # 转义字符串值中的真实换行（LLM 常见错误）
    # 在 "key": "value" 结构中，value 部分可能出现未转义的真实换行
    # 找到所有在 "": "" 内部的真实换行并转义
    def escape_newlines_in_strings(text):
        """遍历 JSON，将字符串值内部的真实换行转义为 \\n，保留已有的转义序列"""
        result = []
        i = 0
        in_string = False
        buf = []  # 当前字符串值的字符缓冲
        while i < len(text):
            c = text[i]
            if c == '"' and (i == 0 or text[i-1] != '\\'):
                if in_string:
                    # 字符串结束，转义 buf 中的真实换行，输出
                    escaped = []
                    j = 0
                    while j < len(buf):
                        ch = buf[j]
                        if ch == '\\' and j + 1 < len(buf):
                            # 保留已有转义序列
                            escaped.append('\\')
                            escaped.append(buf[j+1])
                            j += 2
                        elif ch == '\n':
                            escaped.append('\\n')
                            j += 1
                        elif ch == '\r':
                            escaped.append('\\r')
                            j += 1
                        elif ch == '\t':
                            escaped.append('\\t')
                            j += 1
                        elif ord(ch) < 0x20:
                            escaped.append(f'\\u{ord(ch):04x}')
                            j += 1
                        else:
                            escaped.append(ch)
                            j += 1
                    result.append(''.join(escaped))
                    result.append('"')
                    buf = []
                    in_string = False
                else:
                    result.append('"')
                    in_string = True
                i += 1
            elif in_string:
                buf.append(c)
                i += 1
            else:
                result.append(c)
                i += 1
        return ''.join(result)

    s = escape_newlines_in_strings(s)

    try:
        return json.loads(s)
    except json.JSONDecodeError as e:
        logger.warning(f"JSON解析失败: {e}, 内容前500字符: {s[:500]}")
        return None


# ========== 上下文格式化 ==========

def format_worldview_context(project, worldview=None):
    """格式化项目世界观设定为文本（直接返回 Markdown 内容）

    Args:
        project: 项目
        worldview: 指定世界观版本；显式传入则按该版本取词，
            否则回退「最新锁定版本」（未锁定的世界观不参与取词）
    """
    try:
        from apps.worldview.models import WorldView
        if worldview is None:
            worldview = WorldView.objects.filter(
                project=project, is_locked=True, is_deleted=False
            ).order_by('-version').first()
        if not worldview or not worldview.content:
            return '（暂无世界观设定）'
        return worldview.content
    except Exception as e:
        logger.error(f"格式化世界观上下文失败: {e}")
        return '（暂无世界观设定）'


def resolve_outline_worldview(project, volume_version_id=None, outline_version_id=None):
    """解析「版本 → 大纲 → 其绑定世界观版本」

    主口径（`volume_version_id`）：`VolumeVersion → Outline → WorldView`。
    挂卷版本即间接挂大纲版本（`VolumeVersion.outline` 是 FK），信息不丢失。

    兼容口径（`outline_version_id`）：前端尚未切到卷版本入参时（§7.4 契约变更的过渡期），
    仍按「来源大纲」直接解析；两条口径互斥，`volume_version_id` 优先。

    均未传 / 解析不到时返回 None，由调用方回退「最新锁定世界观」。
    """
    try:
        from apps.volume.models import VolumeVersion
        if volume_version_id:
            volume_version = VolumeVersion.objects.filter(
                pk=volume_version_id, project=project, is_deleted=False
            ).select_related('outline__worldview').first()
            if not volume_version:
                return None
            outline = volume_version.outline
            return outline.worldview if outline and outline.worldview_id else None
        if outline_version_id:
            from apps.outline.models import Outline
            outline = Outline.objects.filter(
                pk=outline_version_id, project=project, is_deleted=False
            ).select_related('worldview').first()
            if not outline or not outline.worldview_id:
                return None
            return outline.worldview
        return None
    except Exception as e:
        logger.warning(
            f"解析版本绑定世界观失败 "
            f"(volume_version_id={volume_version_id}, outline_version_id={outline_version_id}): {e}"
        )
        return None


def format_characters_context(project, volume_version=None):
    """格式化人物清单为文本

    Args:
        project: 项目
        volume_version: 指定卷版本；传入则只取该版本下的角色（`None` 表示不按版本收窄，
            用于大纲 / 世界观等尚无卷版本的上游阶段）。未绑定的存量角色（NULL）
            仅在未指定版本时可见。
    """
    try:
        from apps.characters.models import Character
        characters = Character.objects.filter(project=project, is_deleted=False)
        if volume_version is not None:
            characters = characters.filter(volume_version=volume_version)
        if not characters.exists():
            return '（暂无人物设定）'

        parts = []
        for char in characters:
            char_info = f'【{char.name}】'
            details = []
            if char.role_type:
                details.append(f'角色：{char.role_type}')
            if char.gender and char.gender != '未知':
                details.append(f'性别：{char.gender}')
            if char.age:
                details.append(f'年龄：{char.age}')
            if char.identity:
                details.append(f'身份：{char.identity}')
            if char.faction:
                details.append(f'阵营：{char.faction}')
            if char.tagline:
                details.append(f'标签：{char.tagline}')
            if char.relationships:
                rel_list = []
                for rel in char.relationships:
                    if isinstance(rel, dict):
                        target = rel.get('targetName', '')
                        rel_type = rel.get('relationshipType', '')
                        if target and rel_type:
                            rel_list.append(f'{target}({rel_type})')
                if rel_list:
                    details.append(f'关系：{", ".join(rel_list)}')
            if char.content:
                # 角色 Markdown 正文（性格/背景/动机等叙事性设定），过长时截断避免上下文爆炸
                narrative = char.content.strip()
                if len(narrative) > 300:
                    narrative = narrative[:300] + '…'
                details.append(f'设定：{narrative}')
            if details:
                char_info += ' ' + '；'.join(details)
            parts.append(char_info)

        return '\n'.join(parts)
    except Exception as e:
        logger.error(f"格式化人物上下文失败: {e}")
        return '（暂无人物设定）'


def format_timeline_context(project, volume_version=None):
    """格式化时间线为文本

    Args:
        project: 项目
        volume_version: 指定卷版本；传入则只取该版本下的事件（`None` 表示不按版本收窄）
    """
    try:
        from apps.timeline.models import TimelineEvent
        events = TimelineEvent.objects.filter(project=project, is_active=True)
        if volume_version is not None:
            events = events.filter(volume_version=volume_version)
        events = events.order_by('start_year', 'start_month', 'end_year', 'end_month')
        if not events.exists():
            return '（暂无时间线）'

        parts = []
        for event in events:
            time_range = event.format_time_range()
            event_text = f'【{event.title}】{time_range}'
            if event.description:
                event_text += f'：{event.description}'
            parts.append(event_text)

        return '\n'.join(parts)
    except Exception as e:
        logger.error(f"格式化时间线上下文失败: {e}")
        return '（暂无时间线）'
