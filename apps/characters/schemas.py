"""
角色抽取（从大纲 / 从卷）的 JSON Schema 约束（structured outputs）

schema 就近维护：调用时经 `get_llm_client(json_schema=...)` 显式传入
（见 `apps/characters/views.py`），不登记到 `agent/llm_scenes.py`，
避免通用场景配置随业务契约膨胀。

- provider 侧形态 `{"type": "json_schema", "json_schema": <本模块常量>}`，
  由 `agent/llm_client.py::_apply_output_constraint` 统一包装；能力不足的
  provider 自动降级为 `json_object`（见 `agent/adapters::output_capability`）。
- **字段契约的真源**是提示词侧 `apps/characters/prompts.py::CHARACTER_OUTPUT_SCHEMA`
  （可读版，供模型理解字段含义）与各抽取 system prompt 的「输出契约」段；
  本文件是同一份契约的机器可校验版，改字段必须两处同改（有守护单测把关）。
- strict 模式要求每个对象的所有属性都进 `required`、`additionalProperties: False`，
  可选值只能用「可空类型」表达（与 `apps/project/utils.py::PATCH_LIST_SCHEMA` 同口径）。
- `conflicts[].changes` 刻意用 `[{field, value}]` 数组而非对象：strict 模式下对象型
  「六字段全 required」会逼模型输出一堆 null，且无法用 `enum` 拦住 `content` / `relationships`。
"""
from apps.characters.constants import CONFLICT_UPDATE_FIELDS

#: 关系条目子结构（抽取 / 生成 / 润色复用），strict 形态一致
_RELATIONSHIP_ITEM_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['targetName', 'relationshipType', 'description'],
    'properties': {
        'targetName': {'type': 'string'},
        'relationshipType': {'type': 'string'},
        'description': {'type': 'string'},
    },
}

#: 角色对象（`characters` 元素）—— 字段与 CHARACTER_OUTPUT_SCHEMA 一一对应
CHARACTER_ITEM_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': [
        'name', 'role_type', 'gender', 'age', 'identity',
        'faction', 'tagline', 'content', 'relationships',
    ],
    'properties': {
        'name': {'type': 'string'},
        'role_type': {'type': 'string'},
        'gender': {'type': 'string'},
        # 大纲里没写年龄时填 null，不得编造
        'age': {'type': ['integer', 'null']},
        'identity': {'type': 'string'},
        'faction': {'type': 'string'},
        'tagline': {'type': 'string'},
        'content': {'type': 'string'},
        'relationships': {'type': 'array', 'items': _RELATIONSHIP_ITEM_SCHEMA},
    },
}

#: 生成 / 润色的角色完整形态 —— 与抽取版 `CHARACTER_ITEM_SCHEMA` 的差异在于：
#: 字段为生成/润色提示词契约的 `tags`（3-6 个关键词字符串），而非抽取的 `tagline`。
CHARACTER_PROFILE_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': [
        'name', 'gender', 'role_type', 'age', 'identity',
        'faction', 'tags', 'content', 'relationships',
    ],
    'properties': {
        'name': {'type': 'string'},
        'gender': {'type': 'string'},
        'role_type': {'type': 'string'},
        'age': {'type': ['integer', 'null']},
        'identity': {'type': 'string'},
        'faction': {'type': 'string'},
        'tags': {'type': 'string'},
        'content': {'type': 'string'},
        'relationships': {'type': 'array', 'items': _RELATIONSHIP_ITEM_SCHEMA},
    },
}

#: 角色生成（`ApiCharacterGenerateView`）：root 对象包裹 `characters` 数组
#: （裸数组在 json_object 降级档会 400，必须对象包裹）
CHARACTER_GENERATE_SCHEMA = {
    'name': 'character_generate',
    'strict': True,
    'schema': {
        'type': 'object',
        'additionalProperties': False,
        'required': ['characters'],
        'properties': {
            'characters': {'type': 'array', 'items': CHARACTER_PROFILE_SCHEMA},
        },
    },
}

#: 角色润色（`ApiCharacterPolishView`）：单个角色对象本身即为 strict 对象，root 可不加包裹
CHARACTER_POLISH_SCHEMA = {
    'name': 'character_polish',
    'strict': True,
    'schema': CHARACTER_PROFILE_SCHEMA,
}

#: 检测问题条目（`ApiCharacterCheckView` issues 元素）
_CHARACTER_ISSUE_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['type', 'severity', 'characters', 'field', 'description', 'suggestion'],
    'properties': {
        'type': {
            'type': 'string',
            'enum': ['contradiction', 'duplicate', 'conflict', 'missing', 'unreasonable'],
        },
        'severity': {'type': 'string', 'enum': ['high', 'medium', 'low']},
        'characters': {'type': 'array', 'items': {'type': 'string'}},
        'field': {'type': 'string'},
        'description': {'type': 'string'},
        'suggestion': {'type': 'string'},
    },
}

#: 角色检测（`ApiCharacterCheckView`）—— 顶层 `issues` 数组已是对象包裹
#:
#: `maxItems` 是**必需的**：strict 模式只约束结构、不约束数组长度，而「每个角色 ×
#: 每个 content 章节缺失」的组合枚举会让条数溢出（实测 21 个角色产出 830 条、
#: 15W+ 字符）→ 撞满 `max_tokens` 被截断 → JSON 不合法 → 500。
#: 与该上限对齐的诉求同时写在提示词（`CHARACTER_CHECK_SYSTEM_PROMPT` 第三节第 6~7 条）。
CHARACTER_CHECK_ISSUES_MAX = 50
CHARACTER_CHECK_SCHEMA = {
    'name': 'character_check',
    'strict': True,
    'schema': {
        'type': 'object',
        'additionalProperties': False,
        'required': ['issues'],
        'properties': {
            'issues': {
                'type': 'array',
                'items': _CHARACTER_ISSUE_SCHEMA,
                'maxItems': CHARACTER_CHECK_ISSUES_MAX,
            },
        },
    },
}

#: 优化参数条目（params 元素）。`origin` / `new` 为透传值，按业务可承载数字 /
#: 字符串 / 数组（relationships）等形态，无法用 strict 单一类型精确描述；
#: 该联合类型超出严格子集，DeepSeek（运行时默认）走 json_object 档忽略 schema，实际不触发校验。
_OPTIMIZE_PARAM_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['param', 'origin', 'new'],
    'properties': {
        'param': {'type': 'string'},
        'origin': {'type': ['string', 'number', 'boolean', 'array', 'object']},
        'new': {'type': ['string', 'number', 'boolean', 'array', 'object']},
    },
}

#: 优化操作条目（operations 元素）
_OPTIMIZE_OPERATION_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['name', 'type', 'params'],
    'properties': {
        'name': {'type': 'string'},
        'type': {'type': 'string', 'enum': ['modify', 'add', 'delete']},
        'params': {'type': 'array', 'items': _OPTIMIZE_PARAM_SCHEMA},
    },
}

#: 角色优化（`ApiCharacterOptimizeView`）：原裸数组契约改为 `operations` 对象包裹
CHARACTER_OPTIMIZE_SCHEMA = {
    'name': 'character_optimize',
    'strict': True,
    'schema': {
        'type': 'object',
        'additionalProperties': False,
        'required': ['operations'],
        'properties': {
            'operations': {'type': 'array', 'items': _OPTIMIZE_OPERATION_SCHEMA},
        },
    },
}

#: 冲突记录（`conflicts` 元素）—— `changes.field` 用白名单枚举，
#: 在语法层拦住 `content` / `relationships`（这两个字段永不自动覆盖）
CONFLICT_ITEM_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['name', 'reason', 'changes'],
    'properties': {
        'name': {'type': 'string'},
        'reason': {'type': 'string'},
        'changes': {
            'type': 'array',
            'items': {
                'type': 'object',
                'additionalProperties': False,
                'required': ['field', 'value'],
                'properties': {
                    'field': {'type': 'string', 'enum': list(CONFLICT_UPDATE_FIELDS)},
                    'value': {'type': 'string'},
                },
            },
        },
    },
}

#: 抽取接口的统一输出契约（从大纲 / 从卷共用）
CHARACTER_EXTRACT_SCHEMA = {
    'name': 'character_extract',
    'strict': True,
    'schema': {
        'type': 'object',
        'additionalProperties': False,
        'required': ['characters', 'conflicts'],
        'properties': {
            'characters': {'type': 'array', 'items': CHARACTER_ITEM_SCHEMA},
            'conflicts': {'type': 'array', 'items': CONFLICT_ITEM_SCHEMA},
        },
    },
}
