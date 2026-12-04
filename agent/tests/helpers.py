"""封装层单测公共工具：假适配器与契约构造器"""
from typing import Any, Dict, List, Optional

from agent.adapters.base import BaseAdapter


def make_response(content: str = '', usage: Optional[Dict[str, int]] = None,
                  model: str = 'fake-model', finish_reason: str = 'stop',
                  response_metadata: Optional[Dict[str, Any]] = None,
                  reasoning: str = '') -> Dict[str, Any]:
    """构造适配器 `invoke` 的统一契约返回"""
    return {
        'content': content,
        'usage': usage,
        'model': model,
        'finish_reason': finish_reason,
        'response_metadata': response_metadata or {},
        'reasoning': reasoning,
    }


def make_chunk(content: str = '', usage: Optional[Dict[str, int]] = None,
               model: str = 'fake-model',
               finish_reason: Optional[str] = None,
               reasoning: str = '') -> Dict[str, Any]:
    """构造适配器 `stream` 的单个 chunk

    `reasoning` 模拟推理模型的思考增量（与 `content` 分开，二者可同时为空）
    """
    return {
        'content': content,
        'usage': usage,
        'model': model,
        'finish_reason': finish_reason,
        'reasoning': reasoning,
    }


def make_usage(input_tokens: int = 100, output_tokens: int = 50,
               cached_tokens: int = 0) -> Dict[str, Any]:
    """构造 usage_metadata 结构"""
    usage: Dict[str, Any] = {
        'input_tokens': input_tokens,
        'output_tokens': output_tokens,
        'total_tokens': input_tokens + output_tokens,
    }
    if cached_tokens:
        usage['input_token_details'] = {'cached_tokens': cached_tokens}
    return usage


class FakeAdapter(BaseAdapter):
    """可控的假适配器

    - `invoke_results`：按顺序弹出，元素为契约 dict 或 Exception
    - `stream_results`：按顺序弹出，元素为 chunk 列表 或 Exception
    """

    provider = 'fake'

    def __init__(self, invoke_results: Optional[List[Any]] = None,
                 stream_results: Optional[List[Any]] = None):
        self.invoke_results = list(invoke_results or [])
        self.stream_results = list(stream_results or [])
        self.invoke_calls: List[Any] = []
        self.stream_messages: List[Any] = []
        self.stream_kwargs: List[Any] = []
        self.stream_calls = 0

    def invoke(self, messages, **kwargs):
        self.invoke_calls.append((list(messages), dict(kwargs)))
        if not self.invoke_results:
            raise AssertionError('FakeAdapter.invoke 无可用结果')
        result = self.invoke_results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def stream(self, messages, **kwargs):
        self.stream_calls += 1
        self.stream_messages.append(list(messages))
        self.stream_kwargs.append(dict(kwargs))
        if not self.stream_results:
            raise AssertionError('FakeAdapter.stream 无可用结果')
        result = self.stream_results.pop(0)
        if isinstance(result, Exception):
            raise result
        for item in result:
            if isinstance(item, Exception):
                # 支持"产出若干 chunk 后抛错"的流式异常场景
                raise item
            yield item

    async def ainvoke(self, messages, **kwargs):
        """异步非流式调用（plan 12.4）：复用 `invoke` 的结果队列与调用记录"""
        return self.invoke(messages, **kwargs)


class FakeMessage:
    """模拟 LangChain AIMessage（chain 风格用）"""

    def __init__(self, content: str = '', usage_metadata=None,
                 response_metadata=None, model_name: str = 'fake-model',
                 additional_kwargs=None):
        self.content = content
        self.usage_metadata = usage_metadata
        self.response_metadata = response_metadata or {}
        self.model_name = model_name
        self.additional_kwargs = additional_kwargs or {}


class FakeChain:
    """模拟 LCEL chain"""

    def __init__(self, message=None, chunks=None, exc=None):
        self.message = message
        self.chunks = list(chunks or [])
        self.exc = exc
        self.invoke_calls: List[Any] = []
        self.stream_calls = 0

    def invoke(self, input_vars=None, **kwargs):
        self.invoke_calls.append(input_vars)
        if self.exc:
            raise self.exc
        return self.message

    def stream(self, input_vars=None, **kwargs):
        self.stream_calls += 1
        if self.exc:
            raise self.exc
        for chunk in self.chunks:
            yield chunk


class FirstCallRaisesChain(FakeChain):
    """首次 `invoke` 抛错、之后正常返回的假 chain

    用于验证「厂商报错 → 自适应下调参数 → 重试成功」这类需要第二次才成功的场景。
    """

    def invoke(self, input_vars=None, **kwargs):
        self.invoke_calls.append(input_vars)
        if len(self.invoke_calls) == 1 and self.exc:
            raise self.exc
        return self.message
