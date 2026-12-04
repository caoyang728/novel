"""提示词优化模块 JSON Schema 约束（structured outputs）

schema 就近维护：本 app 的 schema 定义在这里，调用时（`get_llm_client(json_schema=...)`）
显式传入，不集中挂在 `agent/llm_scenes.py`。

`prompt_optimize_*` 是内部流水线接口，其输出均为 JSON，本文件覆盖五类：
- `prompt_optimize_judge`（评委选优）→ `JUDGE_SCHEMA`
- `prompt_optimize_score`（单评委评分）→ `SINGLE_SCORE_SCHEMA`
- `prompt_optimize_score`（批量反思评分）→ `BATCH_SCORE_SCHEMA`
- `prompt_optimize_generate`（变体生成）→ `PROMPT_VARIANT_GENERATE_SCHEMA`
- `prompt_optimize_generate`（进化变体生成）→ `PROMPT_EVOLUTION_GENERATE_SCHEMA`

全部输出顶层均为对象（DeepSeek `json_object` 降级档不允许根数组）。
strict 模式下 `additionalProperties: False` 会禁止契约外字段，故提示词「输出格式」
必须与 schema 字段严格一致（`SCORING_*` / `BATCH_SCORING_*` / `JUDGE_SELECT_*`
/ `VARIANT_GENERATE_*` / `EVOLUTION_GENERATE_*`）。
"""

#: 评分维度（与 `SCORING_SYSTEM_PROMPT` 六个维度、`services.DIMENSION_KEYS` 对齐）
_DIMENSION_KEYS = [
    'content_quality', 'instruction_follow', 'consistency',
    'structure', 'stability', 'ai_writing_pattern',
]


def _dimensions_map(with_reason=True):
    """构造六个维度对象的 properties（score + 可选 reason）"""
    properties = {}
    for key in _DIMENSION_KEYS:
        fields = {'score': {'type': 'integer'}}
        if with_reason:
            fields['reason'] = {'type': 'string'}
        properties[key] = {
            'type': 'object',
            'properties': fields,
            'required': list(fields.keys()),
            'additionalProperties': False,
        }
    return properties


#: 单评委评分，见 `_score_one_judge`（对应 `SCORING_SYSTEM_PROMPT` / `SCORING_USER_PROMPT`）
SINGLE_SCORE_SCHEMA = {
    'name': 'prompt_optimize_score',
    'strict': True,
    'schema': {
        'type': 'object',
        'properties': {
            'dimensions': {
                'type': 'object',
                'properties': _dimensions_map(with_reason=True),
                'required': _DIMENSION_KEYS,
                'additionalProperties': False,
            },
            'total_score': {'type': 'number'},
            'key_issues': {'type': 'array', 'items': {'type': 'string'}},
            'strengths': {'type': 'array', 'items': {'type': 'string'}},
            'suggestions': {
                'type': 'array',
                'items': {
                    'type': 'object',
                    'properties': {
                        'target': {'type': 'string'},
                        'issue': {'type': 'string'},
                        'suggestion': {'type': 'string'},
                        'priority': {'type': 'string'},
                    },
                    'required': ['target', 'issue', 'suggestion', 'priority'],
                    'additionalProperties': False,
                },
            },
        },
        'required': ['dimensions', 'total_score', 'key_issues', 'strengths', 'suggestions'],
        'additionalProperties': False,
    },
}

#: 批量反思评分，见 `evaluate_baseline`（对应 `BATCH_SCORING_SYSTEM_PROMPT` / `BATCH_SCORING_USER_PROMPT`）
BATCH_SCORE_SCHEMA = {
    'name': 'prompt_optimize_batch_score',
    'strict': True,
    'schema': {
        'type': 'object',
        'properties': {
            'per_sample_scores': {
                'type': 'array',
                'items': {
                    'type': 'object',
                    'properties': {
                        'sample_index': {'type': 'integer'},
                        'dimensions': {
                            'type': 'object',
                            'properties': _dimensions_map(with_reason=True),
                            'required': _DIMENSION_KEYS,
                            'additionalProperties': False,
                        },
                        'total_score': {'type': 'number'},
                        'key_issues': {'type': 'array', 'items': {'type': 'string'}},
                        'strengths': {'type': 'array', 'items': {'type': 'string'}},
                    },
                    'required': ['sample_index', 'dimensions', 'total_score', 'key_issues', 'strengths'],
                    'additionalProperties': False,
                },
            },
            'aggregate': {
                'type': 'object',
                'properties': {
                    'dimensions': {
                        'type': 'object',
                        'properties': _dimensions_map(with_reason=False),
                        'required': _DIMENSION_KEYS,
                        'additionalProperties': False,
                    },
                    'total_score': {'type': 'number'},
                },
                'required': ['dimensions', 'total_score'],
                'additionalProperties': False,
            },
            'key_issues': {'type': 'array', 'items': {'type': 'string'}},
            'strengths': {'type': 'array', 'items': {'type': 'string'}},
            'feedback_summary': {'type': 'string'},
        },
        'required': ['per_sample_scores', 'aggregate', 'key_issues', 'strengths', 'feedback_summary'],
        'additionalProperties': False,
    },
}

#: 评委选优，见 `judge_selects_best`（对应 `JUDGE_SELECT_SYSTEM_PROMPT` / `JUDGE_SELECT_USER_PROMPT`）
JUDGE_SCHEMA = {
    'name': 'prompt_optimize_judge',
    'strict': True,
    'schema': {
        'type': 'object',
        'properties': {
            'chosen_index': {'type': 'integer'},
            'reason': {'type': 'string'},
            'scores': {
                'type': 'array',
                'items': {
                    'type': 'object',
                    'properties': {
                        'index': {'type': 'integer'},
                        'score': {'type': 'number'},
                        'strengths': {'type': 'string'},
                        'weaknesses': {'type': 'string'},
                    },
                    'required': ['index', 'score', 'strengths', 'weaknesses'],
                    'additionalProperties': False,
                },
            },
        },
        'required': ['chosen_index', 'reason', 'scores'],
        'additionalProperties': False,
    },
}

#: 变体生成策略枚举（与 `VARIANT_GENERATE_SYSTEM_PROMPT` / `VARIANT_GENERATE_USER_PROMPT` 一致）
VARIANT_STRATEGY_ENUM = ['reformat', 'enrich', 'restyle', 'compress', 'borrow']

#: 进化算子枚举（与 `EVOLUTION_GENERATE_SYSTEM_PROMPT` 一致）
EVOLUTION_STRATEGY_ENUM = ['crossover', 'mutation']

#: 自我反思子对象字段（变体 / 进化候选共用，与服务解析处 `self_reflection` 读取项对齐）
_SELF_REFLECTION_KEYS = ['clarity_score', 'completeness_score', 'potential_issues', 'overall_rating']


def _self_reflection_schema():
    """构造自我反思子对象（strict；评分用 number 兼容 7.5 这类小数）"""
    properties = {
        'clarity_score': {'type': 'number'},
        'completeness_score': {'type': 'number'},
        'potential_issues': {'type': 'string'},
        'overall_rating': {'type': 'number'},
    }
    return {
        'type': 'object',
        'properties': properties,
        'required': _SELF_REFLECTION_KEYS,
        'additionalProperties': False,
    }


def _variant_item_schema(strategy_enum, with_parent_rounds=False):
    """构造单个候选对象（strict）；进化候选多一个 `parent_rounds`"""
    properties = {'strategy': {'type': 'string', 'enum': strategy_enum}}
    if with_parent_rounds:
        properties['parent_rounds'] = {'type': 'array', 'items': {'type': 'integer'}}
    properties.update({
        'system_prompt': {'type': 'string'},
        'user_prompt_template': {'type': 'string'},
        'changes': {'type': 'string'},
        'self_reflection': _self_reflection_schema(),
    })
    return {
        'type': 'object',
        'properties': properties,
        'required': list(properties.keys()),
        'additionalProperties': False,
    }


#: 变体生成（种群初始化），见 `generate_candidates_only`（对应 `VARIANT_GENERATE_*`）
PROMPT_VARIANT_GENERATE_SCHEMA = {
    'name': 'prompt_optimize_generate',
    'strict': True,
    'schema': {
        'type': 'object',
        'properties': {
            'analysis': {'type': 'string'},
            'variants': {
                'type': 'array',
                'items': _variant_item_schema(VARIANT_STRATEGY_ENUM),
            },
            'recommended_indices': {'type': 'array', 'items': {'type': 'integer'}},
        },
        'required': ['analysis', 'variants', 'recommended_indices'],
        'additionalProperties': False,
    },
}

#: 进化变体生成（交叉 / 变异），见 `generate_candidates_only`（对应 `EVOLUTION_GENERATE_*`；
#: 该分支提示词不输出 `recommended_indices`，故 schema 不含该字段，避免 strict 强制要求）
PROMPT_EVOLUTION_GENERATE_SCHEMA = {
    'name': 'prompt_optimize_evolution_generate',
    'strict': True,
    'schema': {
        'type': 'object',
        'properties': {
            'analysis': {'type': 'string'},
            'variants': {
                'type': 'array',
                'items': _variant_item_schema(EVOLUTION_STRATEGY_ENUM, with_parent_rounds=True),
            },
        },
        'required': ['analysis', 'variants'],
        'additionalProperties': False,
    },
}