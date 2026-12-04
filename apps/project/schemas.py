"""项目模块 JSON Schema 约束（structured outputs）

schema 就近维护：本 app 的 schema 定义在这里，调用时（`get_llm_client(json_schema=...)`）
显式传入，不集中挂在 `agent/llm_scenes.py`。

- 书名候选（`suggest_title_candidates`）旧契约是**裸数组**，在 DeepSeek `json_object`
  降级档会 400，故本次改为 `{"titles": [...]}` 对象包裹，同步改提示词「输出格式」段
  （`PROJECT_TITLE_SUGGEST_SYSTEM_PROMPT` / `PROJECT_TITLE_SUGGEST_USER_PROMPT`）。
- 简介完善（`enhance_project_info`）输出 `{"title","description"}`，本来就是对象。
- strict 模式下 `additionalProperties: False` 会禁止契约外字段，故提示词「输出格式」
  必须与 schema 字段严格一致。
"""

#: 书名候选，见 `suggest_title_candidates`（顶层对象，`titles` 数组为元素）
PROJECT_TITLE_SCHEMA = {
    'name': 'project_title_candidates',
    'strict': True,
    'schema': {
        'type': 'object',
        'properties': {
            'titles': {
                'type': 'array',
                'items': {'type': 'string'},
            },
        },
        'required': ['titles'],
        'additionalProperties': False,
    },
}

#: 书名 + 简介完善，见 `enhance_project_info`
PROJECT_INFO_SCHEMA = {
    'name': 'project_info_optimize',
    'strict': True,
    'schema': {
        'type': 'object',
        'properties': {
            'title': {'type': 'string'},
            'description': {'type': 'string'},
        },
        'required': ['title', 'description'],
        'additionalProperties': False,
    },
}