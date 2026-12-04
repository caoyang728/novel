"""
世界观模块 JSON Schema 约束（structured outputs）

schema 就近维护：本 app 的 schema 定义在这里，调用时（`get_llm_client(json_schema=...)`）显式传入，
不集中挂在 `agent/llm_scenes.py`，避免通用场景配置随业务 schema 膨胀。

- `PATCH_LIST_SCHEMA` 是跨 app 共享的 patch 协议，与 `apps/project/utils.py::validate_patch_data`
  同域维护（语法约束 + 业务校验描述同一份契约）。
- provider 侧形态：`{"type": "json_schema", "json_schema": <本模块常量>}`，
  由 `agent/llm_client.py::_apply_output_constraint` 统一包装。
"""
from apps.project.utils import PATCH_LIST_SCHEMA

#: 世界观构建（增量补丁）的 schema 包装
WORLDVIEW_BUILD_SCHEMA = {
    'name': 'worldview_build_patch',
    'strict': True,
    'schema': PATCH_LIST_SCHEMA,
}