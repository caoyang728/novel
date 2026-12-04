"""
项目公共工具函数

全局共享的辅助函数，供 worldview、outline 等模块调用。
"""
import json
from loguru import logger


# ============ JSON 解析辅助函数 ============

def strip_think(full_content):
    """去除可能残留的 thinking 标签"""
    if '</think>' in full_content:
        full_content = full_content[full_content.rfind('</think>') + len('</think>'):]
    return full_content


def extract_json_str(full_content):
    """从 LLM 输出中定位并提取 JSON 文本，返回 json_str 或 None"""
    full_content = strip_think(full_content)

    json_start = full_content.find('{"patch_list"')
    if json_start == -1:
        json_start = full_content.find('{')
    if json_start == -1:
        return None

    json_str = full_content[json_start:]
    json_end = json_str.rfind('}')
    if json_end != -1:
        json_str = json_str[:json_end + 1]
    return json_str.strip()


def strict_parse(json_str):
    """标准 json.loads 解析，成功返回 data，失败返回 None"""
    if not json_str:
        return None
    try:
        return json.loads(json_str)
    except (json.JSONDecodeError, ValueError) as e:
        logger.debug(f'json.loads 失败: {e}')
        return None


#: patch 协议 JSON Schema（世界观构建 / 大纲构建等共享，与上方 `validate_patch_data` 一一对应）
#: 放在同一模块是刻意的：schema 是「语法层」约束，`validate_patch_data` 是「业务层」兜底，
#: 两者描述同一份契约，同处维护才能同步演进、避免漂移。
PATCH_LIST_SCHEMA = {
    'type': 'object',
    'properties': {
        'patch_list': {
            'type': 'array',
            'items': {
                'type': 'object',
                'properties': {
                    'old_snippet': {'type': 'string'},
                    'new_snippet': {'type': 'string'},
                },
                'required': ['old_snippet', 'new_snippet'],
                'additionalProperties': False,
            },
        },
        'reply': {'type': ['string', 'null']},
        'question': {'type': ['string', 'null']},
        'options': {'type': ['array', 'null'], 'items': {'type': 'string'}},
    },
    # strict 模式要求所有字段都进 required；可选字段用可空类型（null）表达
    'required': ['patch_list', 'reply', 'question', 'options'],
    'additionalProperties': False,
}


def validate_patch_data(data):
    """结构校验：JSON 语法正确后，校验业务结构是否完整合法"""
    if not isinstance(data, dict):
        return False
    patch_list = data.get('patch_list')
    if not isinstance(patch_list, list):
        return False
    for p in patch_list:
        if not isinstance(p, dict):
            return False
        if not isinstance(p.get('old_snippet', ''), str):
            return False
        if not isinstance(p.get('new_snippet', ''), str):
            return False
    if data.get('reply') is not None and not isinstance(data.get('reply'), str):
        return False
    if data.get('question') is not None and not isinstance(data.get('question'), str):
        return False
    if data.get('options') is not None and not isinstance(data.get('options'), list):
        return False
    return True


def detect_truncated(json_str, finish_reason=None):
    """截断判定：
    1. finish_reason/stop_reason == 'length'（上游 token 上限截断，最权威）
    2. 括号/引号配平检查（字符串状态机扫描，忽略转义）
    """
    if finish_reason == 'length':
        return True
    if not json_str:
        return False
    depth = 0
    in_str = False
    escape = False
    for ch in json_str:
        if escape:
            escape = False
            continue
        if ch == '\\':
            escape = True
            continue
        if ch == '"':
            in_str = not in_str
        elif not in_str:
            if ch in '{[':
                depth += 1
            elif ch in '}]':
                depth -= 1
    return in_str or depth != 0


# ============ 题材相关函数 ============

def get_genre_label(genre):
    """
    获取题材中文名，全局唯一定义。
    支持子题材 fallback：'history/chuan_yue' → 'history' → '通用'
    """
    from apps.project.models import GENRE_CHOICES
    genre_labels = dict(GENRE_CHOICES)
    # 精确匹配
    if genre in genre_labels:
        return genre_labels[genre]
    # 回退到父题材
    parent = genre.split('/')[0]
    return genre_labels.get(parent, '通用')


def get_genre_guide(genre, prompts_dict):
    """
    获取题材构建指引，三级 fallback：精确匹配 → 父题材 → general
    例：'history/chuan_yue' → 'history' → 'general'

    Args:
        genre: 题材代码（如 'history/chuan_yue'）
        prompts_dict: 题材提示词字典（WORLDVIEW_GENRE_SKELETONS_DICT 或 OUTLINE_GENRE_SKELETONS_DICT）
    """
    # 1. 精确匹配
    if genre in prompts_dict:
        return prompts_dict[genre]
    # 2. 回退到父题材
    parent = genre.split('/')[0]
    if parent in prompts_dict:
        return prompts_dict[parent]
    # 3. 兜底
    return prompts_dict['general']


# ============ 全书篇幅目标（大纲构建 / 卷结构分析共享） ============

#: 计划字数换算总章数时的兜底单章字数（与模型 default 一致）
DEFAULT_MIN_WORDS_PER_CHAPTER = 3000


def build_length_target_hint(planned_words, min_words_per_chapter,
                             ask_when_missing=False) -> str:
    """构建「篇幅目标」上下文片段，供大纲构建 / 卷结构分析注入提示词

    Args:
        planned_words: 全书计划字数（单位：字）；0 表示作者未指定
        min_words_per_chapter: 单章最低字数，用于换算全书总章数
        ask_when_missing: 未指定篇幅时是否**要求 LLM 在对话中向作者提问**
            - True（大纲构建，有对话通道）：本轮照常出骨架，但 question 必须改为确认字数
            - False（卷结构分析，无对话通道）：由 LLM 根据剧情体量自行决定

    返回已渲染好的整段文本，调用方只做占位替换。
    """
    plan = int(planned_words or 0)
    min_words = int(min_words_per_chapter or 0) or DEFAULT_MIN_WORDS_PER_CHAPTER

    if plan > 0:
        ww = plan / 10000
        # 万字保留一位小数，整数则不带小数点（100.0 → 100）
        ww_text = f'{ww:.1f}'.rstrip('0').rstrip('.')
        chapters = max(1, round(plan / min_words))
        return (
            f'作者已指定全书计划约 {ww_text} 万字；按每章最低 {min_words} 字估算，'
            f'全书约 {chapters} 章。请在「故事定位」与「分卷规划」中据此控制总体篇幅'
            f'与各卷章节范围，允许 ±20% 的合理浮动。'
        )

    if ask_when_missing:
        return (
            '作者尚未指定全书计划字数。本轮请**照常**产出完整大纲骨架与粗略分段，'
            '但收尾提问必须以确认篇幅为主题，且**优先级高于**默认的「还有想修改或补充的吗」：'
            'question 字段写向作者确认全书计划写多少字的问句（如「请问您计划全书写多少字？」），'
            '并在 options 中给出 2~4 个量级候选（如「约 50 万字」「约 100 万字」「约 200 万字」）；'
            '作者答复后再据此收敛「目标篇幅」与「分卷规划」的章节范围。'
        )

    return '作者未指定全书计划字数，请你根据剧情体量自行决定全书篇幅与分卷划分。'
