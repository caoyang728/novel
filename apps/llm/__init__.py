"""LLM 域中心 app

职责：
- `TokenUsageLog`：LLM 调用用量与失败归因日志（含失败分类、生效参数快照）
- `ProviderPreset` / `ProviderModel`：服务商预设（运行时真源，前端可编辑）
- 失败聚合接口与建议动作映射
- `max_output_tokens` 真源（经注册器注入 `agent/config.py`）

分层约束：**禁止 import `apps.user.models`**，跨 app 引用一律用字符串 / 惰性引用。
"""
