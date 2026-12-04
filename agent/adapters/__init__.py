"""
供应商适配器

按 provider 选择适配器；未知 provider 默认走 OpenAI 兼容协议。
"""
from typing import Any

from .base import (  # noqa: F401
    AdapterError,
    BaseAdapter,
    NonRetryableAdapterError,
    RetryableAdapterError,
)
from .openai_adapter import OpenAIAdapter
from .anthropic_adapter import AnthropicAdapter

# 使用 Anthropic 协议的 provider
ANTHROPIC_PROVIDERS = {'anthropic', 'claude'}


def get_adapter(provider: str, **params: Any) -> BaseAdapter:
    """按 provider 创建适配器实例

    Args:
        provider: 供应商标识（LLMConfig.PROVIDER_CHOICES 中的值）
        **params: 传给适配器的参数（model / api_key / base_url / temperature / max_tokens ...）
    """
    if provider in ANTHROPIC_PROVIDERS:
        return AnthropicAdapter(**params)
    return OpenAIAdapter(**params)


#: 供应商「响应格式约束」能力档位（由低到高）
OUTPUT_CAP_NONE = 'none'            # 不支持任何结构化强制约束（走纯提示词 + parse 兜底）
OUTPUT_CAP_JSON_OBJECT = 'json_object'  # 支持 {"type":"json_object"} 强约束
OUTPUT_CAP_JSON_SCHEMA = 'json_schema'  # 支持 {"type":"json_schema",...} 结构约束


def _cap_rank(cap: str) -> int:
    """能力档位转为可比较的数值（用于判断是否足以承载某约束）"""
    if cap == OUTPUT_CAP_JSON_SCHEMA:
        return 2
    if cap == OUTPUT_CAP_JSON_OBJECT:
        return 1
    return 0


#: 实测确认「真正强制执行」`json_schema`（structured outputs）的 provider 白名单
#: 判定口径：enum 越界探针下模型无法生成非法值。仅返回 200 不代表生效 ——
#: 很多 OpenAI 兼容网关会静默忽略 `response_format`，故必须实测后再登记。
JSON_SCHEMA_PROVIDERS = {'xiaomi', 'openai'}


def output_capability(provider: str) -> str:
    """返回 provider 支持的「响应格式约束」最高档位

    只按 provider 判定（模型级细化留给后续按 model 名扩展）。降级链：
        json_schema → json_object → none（纯提示词）
    - Anthropic 走 tool-use，本期不实现 → `none`
    - `JSON_SCHEMA_PROVIDERS` 白名单 → `json_schema`
      （不可盲传：DeepSeek 等仅支持 `json_object`，传 schema 会直接 400）
    - 其余 OpenAI 兼容端点保底为 `json_object`
    - 未知 provider 保守回退 `json_object`（按 OpenAI 兼容协议处理，与 `get_adapter` 一致）
    """
    provider = (provider or '').lower()
    if provider in ANTHROPIC_PROVIDERS:
        return OUTPUT_CAP_NONE
    if provider in JSON_SCHEMA_PROVIDERS:
        return OUTPUT_CAP_JSON_SCHEMA
    return OUTPUT_CAP_JSON_OBJECT
