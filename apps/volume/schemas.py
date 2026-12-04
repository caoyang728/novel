"""
卷结构分析（`volume_structure_analyze`）的 JSON Schema 约束（structured outputs）

schema 就近维护：调用时经 `get_llm_client(json_schema=...)` 显式传入
（见 `apps/volume/views.py::ApiVolumeVersionListView.post`），不登记到 `agent/llm_scenes.py`，
避免通用场景配置随业务契约膨胀。

- provider 侧形态 `{"type": "json_schema", "json_schema": <本模块常量>}`，
  由 `agent/llm_client.py::_apply_output_constraint` 统一包装；能力不足的
  provider 自动降级为 `json_object`（见 `agent/adapters::output_capability`）。
- **字段契约的真源**是提示词侧 `apps/volume/prompts.py::VOLUME_STRUCTURE_SYSTEM_PROMPT`
  的「四、输出格式」段；本文件是同一份契约的机器可校验版，改字段必须两处同改（有守护单测把关）。
- `chapter_count` 是**预估章数**（±20% 弹性只在卷级，见 `utils/constants.py::CHAPTER_ELASTICITY_RATIO`）：
  预估区间由后端派生（`services.py::derive_chapter_budget`），**不进本 schema**
  （让模型自己算边界既不可信，也要在提示词里多背一份契约）；
  跨字段校验（卷号从 1 连续、`Σmin ≤ total_chapters ≤ Σmax`）在 `services.py::validate_volume_structure`。
- strict 模式要求每个对象的所有属性都进 `required`、`additionalProperties: False`
  （与 `apps/project/utils.py::PATCH_LIST_SCHEMA` / `apps/characters/schemas.py` 同口径）。
- `volumes` 只加 `minItems`：卷数由大纲体量决定、上限不可预估，加 `maxItems`
  会让模型在「想多分一卷」时被语法层截断。
"""

#: 单卷元素 —— 字段与 VOLUME_STRUCTURE_SYSTEM_PROMPT「三、单卷必填要素」一一对应
VOLUME_ITEM_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['volume_number', 'title', 'chapter_count', 'description', 'summary'],
    'properties': {
        'volume_number': {'type': 'integer'},
        'title': {'type': 'string'},
        'chapter_count': {'type': 'integer'},
        'description': {'type': 'string'},
        'summary': {'type': 'string'},
    },
}

#: 卷结构分析输出契约（`total_chapters` + `volumes`）
VOLUME_STRUCTURE_SCHEMA = {
    'name': 'volume_structure',
    'strict': True,
    'schema': {
        'type': 'object',
        'additionalProperties': False,
        'required': ['total_chapters', 'volumes'],
        'properties': {
            'total_chapters': {'type': 'integer'},
            'volumes': {
                'type': 'array',
                'minItems': 1,
                'items': VOLUME_ITEM_SCHEMA,
            },
        },
    },
}


# ========== Stage 2：超限卷按剧情拆分（`volume_split`） ==========
# 字段契约的真源是提示词侧 `apps/volume/prompts.py::VOLUME_SPLIT_SYSTEM_PROMPT`
# 的「输出格式」段。**输出用 root 对象而非裸数组**：strict 模式要求 root 为 object，
# 且对象形态可复用 `parse_analysis_json` 的 `.get('volumes')` 与 `preferred_keys`。
# 份数用 `minItems` / `maxItems` 在语法层拦住「拆成 1 份」与「拆成 5 份」；
# **确切份数**（`ceil(原卷章数 / 120)`，即「最少份数」，155 章只能是 2 份）、
# 每份 20~120 章、份数和 == 原章数这类**跨字段**约束交给 `validate_volume_split`
# （schema 表达不了「按另一个字段算份数」，且 provider 对数值边界的支持不一致）。

#: 子卷元素 —— 与 VOLUME_SPLIT_SYSTEM_PROMPT「每个子卷要写什么」一一对应
VOLUME_SPLIT_ITEM_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['title', 'chapter_count', 'description', 'summary'],
    'properties': {
        'title': {'type': 'string'},
        'chapter_count': {'type': 'integer'},
        'description': {'type': 'string'},
        'summary': {'type': 'string'},
    },
}

#: 超限卷拆分输出契约（2~3 个子卷；确切份数由 `validate_volume_split` 按原卷章数判定）
VOLUME_SPLIT_SCHEMA = {
    'name': 'volume_split',
    'strict': True,
    'schema': {
        'type': 'object',
        'additionalProperties': False,
        'required': ['volumes'],
        'properties': {
            'volumes': {
                'type': 'array',
                'minItems': 2,
                'maxItems': 3,
                'items': VOLUME_SPLIT_ITEM_SCHEMA,
            },
        },
    },
}


# ========== 单卷 plan 输出契约（`volume_single_generate` / `volume_single_optimize` 共用） ==========
# 字段契约的真源是提示词侧 `apps/volume/prompts.py::VOLUME_PLAN_JSON_CONTRACT`
# （detail / optimize 复用同一段固定契约）；本文件是同一契约的机器可校验版。
# 本 schema 也是 **Phase 2 的定稿** 输出：`chapter_count` 写的是**定稿章数**（不再是估算），
# 它必须落在 Phase 1 落库的预估区间 `Volume.chapter_budget_min/max` 内。
# 区间边界**不进本 schema**（schema 表达不了「与另一个字段/DB 字段比较」的跨字段约束），
# 由 `services.py::validate_finalized_plan` 作为 `post_validate` 把关：
# 定稿章数落区间 + 幕区间首尾相接覆盖全卷 + Σ幕章数 == 定稿章数（越界触发修复 / 重生成）。

#: 幕内关键事件元素
_VOLUME_ACT_KEY_EVENT = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['chapters', 'summary'],
    'properties': {
        'chapters': {'type': 'string'},
        'summary': {'type': 'string'},
    },
}

#: 幕内人物动态元素
_VOLUME_ACT_CHARACTER_CHANGE = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['name', 'change'],
    'properties': {
        'name': {'type': 'string'},
        'change': {'type': 'string'},
    },
}

#: 幕内伏笔元素（`id` 由后端经 `_fill_foreshadow_ids` 补齐，契约禁止 LLM 生成）
_VOLUME_ACT_FORESHADOWING = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['content', 'payoff_hint'],
    'properties': {
        'content': {'type': 'string'},
        'payoff_hint': {'type': 'string'},
    },
}

#: 单幕元素
_VOLUME_ACT_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['act_number', 'title', 'start_chapter_number', 'end_chapter_number',
                 'summary', 'key_events', 'character_changes', 'foreshadowing'],
    'properties': {
        'act_number': {'type': 'integer'},
        'title': {'type': 'string'},
        'start_chapter_number': {'type': 'integer'},
        'end_chapter_number': {'type': 'integer'},
        'summary': {'type': 'string'},
        'key_events': {'type': 'array', 'items': _VOLUME_ACT_KEY_EVENT},
        'character_changes': {'type': 'array', 'items': _VOLUME_ACT_CHARACTER_CHANGE},
        'foreshadowing': {'type': 'array', 'items': _VOLUME_ACT_FORESHADOWING},
    },
}

#: 卷内「本卷埋下伏笔」（含计划回收位置）
_VOLUME_FORESHADOW_PLANT = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['content', 'payoff_volume', 'payoff_act'],
    'properties': {
        'content': {'type': 'string'},
        'payoff_volume': {'type': 'integer'},
        'payoff_act': {'type': 'integer'},
    },
}

#: 卷内「本卷回收伏笔」（含埋设位置）
_VOLUME_FORESHADOW_PAYOFF = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['content', 'planted_volume', 'planted_act'],
    'properties': {
        'content': {'type': 'string'},
        'planted_volume': {'type': 'integer'},
        'planted_act': {'type': 'integer'},
    },
}

#: 单卷 plan 输出契约（root 对象，非裸数组）
VOLUME_PLAN_SCHEMA = {
    'name': 'volume_plan',
    'strict': True,
    'schema': {
        'type': 'object',
        'additionalProperties': False,
        'required': ['volume_number', 'title', 'chapter_count', 'goal', 'conflict', 'arc',
                     'turning_points', 'end_state', 'foreshadow_plant', 'foreshadow_payoff',
                     'acts'],
        'properties': {
            'volume_number': {'type': 'integer'},
            'title': {'type': 'string'},
            'chapter_count': {'type': 'integer'},
            'goal': {'type': 'string'},
            'conflict': {'type': 'string'},
            'arc': {'type': 'string'},
            'turning_points': {'type': 'array', 'items': {'type': 'string'}},
            'end_state': {'type': 'array', 'items': {'type': 'string'}},
            'foreshadow_plant': {'type': 'array', 'items': _VOLUME_FORESHADOW_PLANT},
            'foreshadow_payoff': {'type': 'array', 'items': _VOLUME_FORESHADOW_PAYOFF},
            'acts': {'type': 'array', 'items': _VOLUME_ACT_SCHEMA},
        },
    },
}


# ========== 卷对话字段级 patch 协议（`volume_chat`） ==========
# root 对象包裹 `reply` / `patch_list` / `target_volume_number`；patch item 的 `value`
# 是透传值（set/add 可承载任意形态），与 `apps/characters/schemas.py::_OPTIMIZE_PARAM_SCHEMA`
# 同类动态字段，用联合类型表达（不含 null，与硬约束列出的 'null' 联合不同域）；
# DeepSeek（运行时默认）走 json_object 档忽略 schema，实际不触发校验。
VOLUME_CHAT_SCHEMA = {
    'name': 'volume_chat_patch',
    'strict': True,
    'schema': {
        'type': 'object',
        'additionalProperties': False,
        'required': ['reply', 'patch_list', 'target_volume_number'],
        'properties': {
            'reply': {'type': 'string'},
            'patch_list': {
                'type': 'array',
                'items': {
                    'type': 'object',
                    'additionalProperties': False,
                    'required': ['path', 'op', 'value', 'target_volume_number'],
                    'properties': {
                        'path': {'type': 'string'},
                        'op': {'type': 'string', 'enum': ['set', 'add', 'remove']},
                        'value': {
                            'type': ['string', 'number', 'boolean', 'array', 'object'],
                            'description': '字段目标值（可为任意 JSON 类型）',
                        },
                        'target_volume_number': {'type': 'integer'},
                    },
                },
            },
            'target_volume_number': {'type': 'integer'},
        },
    },
}


# ========== 卷质量评分（`volume_quality_eval`） ==========
# 契约见 `apps/volume/prompts.py::VOLUME_QUALITY_EVAL_SYSTEM_PROMPT`「输出格式」段。
VOLUME_QUALITY_EVAL_SCHEMA = {
    'name': 'volume_quality_eval',
    'strict': True,
    'schema': {
        'type': 'object',
        'additionalProperties': False,
        'required': ['score', 'dimensions', 'issues', 'suggestions'],
        'properties': {
            'score': {'type': 'integer'},
            'dimensions': {
                'type': 'object',
                'additionalProperties': False,
                'required': ['coherence', 'chapter_numbering', 'richness', 'format'],
                'properties': {
                    'coherence': {'type': 'integer'},
                    'chapter_numbering': {'type': 'integer'},
                    'richness': {'type': 'integer'},
                    'format': {'type': 'integer'},
                },
            },
            'issues': {'type': 'array', 'items': {'type': 'string'}},
            'suggestions': {'type': 'array', 'items': {'type': 'string'}},
        },
    },
}