"""
Anthropic（Claude）供应商适配器

依赖 langchain-anthropic（requirements.txt 中的 `langchain-anthropic`）。
"""
from typing import Any, Dict, Generator, List

from loguru import logger

from .base import BaseAdapter


class AnthropicAdapter(BaseAdapter):
    """基于 langchain-anthropic 的适配器"""

    provider = 'anthropic'

    def __init__(self, model: str = None, api_key: str = None, base_url: str = None,
                 stream_usage: bool = True, **params):
        from langchain_anthropic import ChatAnthropic

        merged = {k: v for k, v in params.items() if v is not None}
        if model:
            merged['model'] = model
        if api_key:
            merged['api_key'] = api_key
        if base_url:
            merged['base_url'] = base_url
        # Anthropic 的 max_tokens 为必填；缺失时给一个安全默认值
        if not merged.get('max_tokens'):
            merged['max_tokens'] = 8192

        self.model = model or ''
        try:
            self.llm = ChatAnthropic(stream_usage=stream_usage, **merged)
        except TypeError:
            # 旧版本 langchain-anthropic 不支持 stream_usage / timeout 命名不同
            logger.warning('[AnthropicAdapter] 参数不被当前 langchain-anthropic 支持，已回退')
            try:
                self.llm = ChatAnthropic(**merged)
            except TypeError:
                merged.pop('timeout', None)
                self.llm = ChatAnthropic(**merged)

    def invoke(self, messages: List[Any], **kwargs) -> Dict[str, Any]:
        message = self.llm.invoke(messages, **kwargs)
        return {
            'content': self._chunk_text(message),
            'usage': self._usage_dict(message),
            'model': self._model_name(message),
            'finish_reason': self._finish_reason(message),
            'response_metadata': dict(getattr(message, 'response_metadata', None) or {}),
        }

    def stream(self, messages: List[Any], **kwargs) -> Generator[Dict[str, Any], None, None]:
        for chunk in self.llm.stream(messages, **kwargs):
            yield {
                'content': self._chunk_text(chunk),
                'usage': self._usage_dict(chunk),
                'model': self._model_name(chunk),
                'finish_reason': self._finish_reason(chunk),
            }
