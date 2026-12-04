"""
大纲模块 JSON Schema 约束（structured outputs）

schema 就近维护：本 app 的 schema 定义在这里，调用时（`get_llm_client(json_schema=...)`）显式传入，
不集中挂在 `agent/llm_scenes.py`，避免通用场景配置随业务 schema 膨胀。

- `PATCH_LIST_SCHEMA` 是跨 app 共享的 patch 协议，与 `apps/project/utils.py::validate_patch_data`
  同域维护（语法约束 + 业务校验描述同一份契约）。大纲构建与世界观构建同构，
  直接复用该共享常量，**不派生副本**。
- provider 侧形态：`{"type": "json_schema", "json_schema": <本模块常量>}`，
  由 `agent/llm_client.py::_apply_output_constraint` 统一包装。
- strict 模式下 `additionalProperties: False` 会禁止契约外字段，故提示词层2 协议
  （`OUTLINE_BUILD_PROTOCOL_LAYER`）必须与 schema 字段严格一致。
"""
from apps.project.utils import PATCH_LIST_SCHEMA

#: 大纲构建（增量补丁）的 schema 包装
OUTLINE_BUILD_SCHEMA = {
    'name': 'outline_build_patch',
    'strict': True,
    'schema': PATCH_LIST_SCHEMA,
}

#: 大纲冲突检查（R4）schema：与「大纲构建」同构，但每条 patch 须带 `reason`，
#: 故不直接复用 `PATCH_LIST_SCHEMA`，而是派生一份（补 reason 到 patch item）。
#: 无冲突时 patch_list 为 []，reply=「未发现明显冲突」，question=null，options=[]。
OUTLINE_CONFLICT_CHECK_SCHEMA = {
    'name': 'outline_conflict_check',
    'strict': True,
    'schema': {
        'type': 'object',
        'properties': {
            'patch_list': {
                'type': 'array',
                'items': {
                    'type': 'object',
                    'properties': {
                        'old_snippet': {'type': 'string'},
                        'new_snippet': {'type': 'string'},
                        'reason': {'type': 'string'},
                    },
                    'required': ['old_snippet', 'new_snippet', 'reason'],
                    'additionalProperties': False,
                },
            },
            'reply': {'type': ['string', 'null']},
            'question': {'type': ['string', 'null']},
            'options': {'type': ['array', 'null'], 'items': {'type': 'string'}},
        },
        'required': ['patch_list', 'reply', 'question', 'options'],
        'additionalProperties': False,
    },
}