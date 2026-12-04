"""随手记模块 JSON Schema 约束（structured outputs）

schema 就近维护：本 app 的 schema 定义在这里，调用时（`get_llm_client(json_schema=...)`）
显式传入，不集中挂在 `agent/llm_scenes.py`。

- provider 能力档：仅 `xiaomi` / `openai` 强制 `json_schema`；DeepSeek 等仅 `json_object`，
  **root 必须是对象**，故顶层统一对象包装（`{"title","content"}`），而非裸数组。
- strict 模式下 `additionalProperties: False` 会禁止契约外字段，故提示词「输出格式」
  必须与 schema 字段严格一致（见 `NOTE_POLISH_SYSTEM_PROMPT` / `NOTE_POLISH_USER_PROMPT`）。
"""

#: 随手记润色，见 `ApiNotePolishView`（title / content 双方必填）
NOTE_POLISH_SCHEMA = {
    'name': 'note_polish',
    'strict': True,
    'schema': {
        'type': 'object',
        'properties': {
            'title': {'type': 'string'},
            'content': {'type': 'string'},
        },
        'required': ['title', 'content'],
        'additionalProperties': False,
    },
}