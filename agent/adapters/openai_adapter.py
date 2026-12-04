"""
OpenAI 兼容供应商适配器

适用于所有 OpenAI 协议兼容的服务商：OpenAI / DeepSeek / Qwen / BigModel /
Ollama / Azure(兼容模式) / 自定义等。
"""
from typing import Any, Dict, Generator, List

from langchain_openai import ChatOpenAI

from .base import BaseAdapter

#: 供应商在 delta 中返回推理增量的字段名
_REASONING_DELTA_KEYS = ('reasoning_content', 'reasoning')


class _ReasoningChatOpenAI(ChatOpenAI):
    """把供应商的推理增量补回 `additional_kwargs` 的 ChatOpenAI

    langchain-openai 的 `_convert_delta_to_message_chunk`（模块级函数）只取 `delta.content`，
    推理模型的 `delta.reasoning_content` 会被丢弃——表现为流式期间 `content` 一直为空、
    `additional_kwargs` 也为空，前端在思考阶段收不到任何内容。

    该模块级函数无法直接覆盖，但 `_convert_chunk_to_generation_chunk`（实例方法）
    在内部调用它之后返回，因此在这里补一次取值即可。
    """

    def _convert_chunk_to_generation_chunk(self, chunk, default_chunk_class,
                                           base_generation_info):
        generation_chunk = super()._convert_chunk_to_generation_chunk(
            chunk, default_chunk_class, base_generation_info)
        reasoning = self._extract_reasoning_delta(chunk)
        if reasoning and generation_chunk is not None:
            kwargs = getattr(generation_chunk.message, 'additional_kwargs', None)
            if isinstance(kwargs, dict):
                kwargs['reasoning_content'] = reasoning
        return generation_chunk

    @staticmethod
    def _extract_reasoning_delta(chunk: Any) -> str:
        """从原始 SSE 分片里取推理增量（结构不符或异常时返回空串）"""
        try:
            choices = chunk.get('choices') or []
            delta = (choices[0].get('delta') or {}) if choices else {}
            for key in _REASONING_DELTA_KEYS:
                value = delta.get(key)
                if isinstance(value, str) and value:
                    return value
        except Exception:  # pragma: no cover - 非预期分片结构，忽略即可
            return ''
        return ''


class OpenAIAdapter(BaseAdapter):
    """基于 langchain-openai 的适配器"""

    provider = 'openai'

    def __init__(self, model: str = None, api_key: str = None, base_url: str = None,
                 stream_usage: bool = True, **params):
        merged = {k: v for k, v in params.items() if v is not None}
        merged['stream_usage'] = stream_usage
        if model:
            merged['model'] = model
        if api_key:
            merged['api_key'] = api_key
        if base_url:
            merged['base_url'] = base_url
        self.model = model or ''
        self.llm = _ReasoningChatOpenAI(**merged)

    def invoke(self, messages: List[Any], **kwargs) -> Dict[str, Any]:
        message = self.llm.invoke(messages, **kwargs)
        return {
            'content': self._chunk_text(message),
            'usage': self._usage_dict(message),
            'model': self._model_name(message),
            'finish_reason': self._finish_reason(message),
            'response_metadata': dict(getattr(message, 'response_metadata', None) or {}),
            'reasoning': self._reasoning_text(message),
        }

    def stream(self, messages: List[Any], **kwargs) -> Generator[Dict[str, Any], None, None]:
        for chunk in self.llm.stream(messages, **kwargs):
            yield {
                'content': self._chunk_text(chunk),
                'usage': self._usage_dict(chunk),
                'model': self._model_name(chunk),
                'finish_reason': self._finish_reason(chunk),
                'reasoning': self._reasoning_text(chunk),
            }
