"""时间线模块 JSON Schema 约束（structured outputs）

schema 就近维护：本 app 的 schema 定义在这里，调用时（`get_llm_client(json_schema=...)`）显式传入，
不集中挂在 `agent/llm_scenes.py`。

- provider 能力档：仅 `xiaomi` / `openai` 强制 `json_schema`；DeepSeek 等仅 `json_object`，
  **root 必须是对象**，故所有契约顶层都用对象包装（如 `{"events": [...]}`、`{"items": [...]}`），
  而非裸数组，否则在 `json_object` 降级档会触发 400。
- strict 模式下 `additionalProperties: False` 会禁止契约外字段，故提示词「输出格式」
  必须与 schema 字段严格一致。
- 无 anyOf / oneOf / type 联合类型；布尔字段显式 `literal`，枚举用 `enum`。
"""

#: 事件对象（时间线生成 / 单条优化 / 字段生成的元素均为此字段集合，
#: 与 `TIMELINE_GENERATION_PROMPT` 输出示例一致）
_EVENT_ITEM = {
    'type': 'object',
    'properties': {
        'title': {'type': 'string'},
        'content': {'type': 'string'},
        'era_unit': {'type': 'string'},
        'start_year': {'type': 'integer'},
        'start_month': {'type': 'integer'},
        'end_year': {'type': 'integer'},
        'end_month': {'type': 'integer'},
    },
    'required': ['title', 'content', 'era_unit', 'start_year', 'start_month', 'end_year', 'end_month'],
    'additionalProperties': False,
}

#: 对话增量操作对象（add / modify / delete 统一全字段：
#: delete 也须输出 match_title + 其余字段，多余字段前端仅取 operation + match_title，安全无害；
#: add 的 match_title 填空字符串）
_OPERATION_ITEM = {
    'type': 'object',
    'properties': {
        'operation': {'type': 'string', 'enum': ['add', 'modify', 'delete']},
        'match_title': {'type': 'string'},
        'title': {'type': 'string'},
        'content': {'type': 'string'},
        'era_unit': {'type': 'string'},
        'start_year': {'type': 'integer'},
        'start_month': {'type': 'integer'},
        'end_year': {'type': 'integer'},
        'end_month': {'type': 'integer'},
    },
    'required': ['operation', 'match_title', 'title', 'content', 'era_unit',
                 'start_year', 'start_month', 'end_year', 'end_month'],
    'additionalProperties': False,
}

#: 一致性检查的问题条目（type 取值含 pass：无问题时输出
#: `{"type": "pass", "events": [], "description": "..."}`）
_ISSUE_ITEM = {
    'type': 'object',
    'properties': {
        'type': {'type': 'string', 'enum': ['unreasonable', 'conflict', 'contradiction', 'duplicate', 'pass']},
        'events': {'type': 'array', 'items': {
            'type': 'object',
            'properties': {
                'id': {'type': 'integer'},
                'title': {'type': 'string'},
            },
            'required': ['id', 'title'],
            'additionalProperties': False,
        }},
        'description': {'type': 'string'},
    },
    'required': ['type', 'events', 'description'],
    'additionalProperties': False,
}

#: 检查修复的调整结果对象（merge_with 在不需要合并时填空字符串 ""）
_FIX_ITEM = {
    'type': 'object',
    'properties': {
        'match_title': {'type': 'string'},
        'title': {'type': 'string'},
        'era_unit': {'type': 'string'},
        'start_year': {'type': 'integer'},
        'start_month': {'type': 'integer'},
        'end_year': {'type': 'integer'},
        'end_month': {'type': 'integer'},
        'description': {'type': 'string'},
        'merge_with': {'type': 'string'},
    },
    'required': ['match_title', 'title', 'era_unit', 'start_year', 'start_month',
                 'end_year', 'end_month', 'description', 'merge_with'],
    'additionalProperties': False,
}


def _wrap_object(name, key, item_schema):
    """构造 root 对象包裹（如 `{"events": [...]}`）"""
    return {
        'name': name,
        'strict': True,
        'schema': {
            'type': 'object',
            'properties': {key: {'type': 'array', 'items': item_schema}},
            'required': [key],
            'additionalProperties': False,
        },
    }


#: 时间线事件生成（`ApiTimelineGenerateView`）—— root 对象包裹，`events` 数组为元素
TIMELINE_GENERATION_SCHEMA = _wrap_object('timeline_generate', 'events', _EVENT_ITEM)

#: 时间线对话增量（`ApiTimelineChatGenerateView`）—— root 对象包裹，`items` 数组为元素
TIMELINE_CHAT_SCHEMA = _wrap_object('timeline_chat', 'items', _OPERATION_ITEM)

#: 单条事件优化（`ApiTimelineSingleOptimizeView`）—— 单个事件对象
TIMELINE_SINGLE_OPTIMIZE_SCHEMA = {
    'name': 'timeline_single_optimize',
    'strict': True,
    'schema': dict(_EVENT_ITEM),
}

#: 事件字段生成（`ApiTimelineGenerateFieldsView`）—— 单个事件对象
TIMELINE_GENERATE_FIELDS_SCHEMA = {
    'name': 'timeline_generate_fields',
    'strict': True,
    'schema': dict(_EVENT_ITEM),
}

#: 事件合并（`ApiTimelineMergeView`）—— 单个合并结果对象（description 而非 content）
TIMELINE_MERGE_SCHEMA = {
    'name': 'timeline_merge',
    'strict': True,
    'schema': {
        'type': 'object',
        'properties': {
            'title': {'type': 'string'},
            'description': {'type': 'string'},
            'era_unit': {'type': 'string'},
            'start_year': {'type': 'integer'},
            'start_month': {'type': 'integer'},
            'end_year': {'type': 'integer'},
            'end_month': {'type': 'integer'},
        },
        'required': ['title', 'description', 'era_unit', 'start_year',
                     'start_month', 'end_year', 'end_month'],
        'additionalProperties': False,
    },
}

#: 一致性检查（`ApiTimelineCheckView`）—— root 对象包裹，`issues` 数组为元素
TIMELINE_CHECK_SCHEMA = _wrap_object('timeline_check', 'issues', _ISSUE_ITEM)

#: 检查修复（`ApiTimelineCheckOptimizeView`）—— root 对象包裹，`items` 数组为元素
TIMELINE_CHECK_OPTIMIZE_SCHEMA = _wrap_object('timeline_check_optimize', 'items', _FIX_ITEM)