"""
LLM 供应商适配器基类

适配器负责把「统一入参 / 出参」翻译成各供应商 SDK 的调用方式，
对外暴露统一契约：

    invoke(messages, **kwargs) -> {
        "content": str, "usage": dict | None, "model": str,
        "finish_reason": str | None, "response_metadata": dict,
        "reasoning": str,
    }

    stream(messages, **kwargs) -> Generator[{
        "content": str, "usage": dict | None, "model": str,
        "finish_reason": str | None, "reasoning": str,
    }, None, None]

契约**必须**暴露 `finish_reason` / `response_metadata`，否则上层的截断检测（P47）会失效。

`reasoning` 是**推理模型**（如 mimo / o1 类）在正式 `content` 之前输出的思考增量，
与 `content` 分开返回：上层可把它推给前端当「正在工作」的感知信号，
但**绝不能并入正文**（否则 JSON 解析会被思考文本污染）。非推理模型恒为空串。
"""
from abc import ABC, abstractmethod
from typing import Any, Dict, Generator, List, Optional


class AdapterError(Exception):
    """适配器层统一异常基类"""

    def __init__(self, message: str, *, status_code: Optional[int] = None,
                 original: Optional[Exception] = None):
        super().__init__(message)
        self.status_code = status_code
        self.original = original


class RetryableAdapterError(AdapterError):
    """可重试错误：超时 / 连接失败 / 429 / 5xx"""


class NonRetryableAdapterError(AdapterError):
    """不可重试错误：401 / 403 / 404 / 400 / 422"""


# finish_reason 归一：把各供应商的终止原因统一到 langchain / OpenAI 口径
_FINISH_REASON_ALIASES = {
    'max_tokens': 'length',
    'max_output_tokens': 'length',
    'end_turn': 'stop',
    'stop_sequence': 'stop',
    'tool_use': 'tool_calls',
}


class BaseAdapter(ABC):
    """供应商适配器抽象基类"""

    provider = 'base'

    @abstractmethod
    def invoke(self, messages: List[Any], **kwargs) -> Dict[str, Any]:
        """非流式调用，返回统一契约字典"""

    @abstractmethod
    def stream(self, messages: List[Any], **kwargs) -> Generator[Dict[str, Any], None, None]:
        """流式调用，逐块产出统一契约字典"""

    async def ainvoke(self, messages: List[Any], **kwargs) -> Dict[str, Any]:
        """非流式**异步**调用，契约与 `invoke` 一致（plan 12.4）

        各适配器底层都是 LangChain 的 chat model（ChatOpenAI / ChatAnthropic），
        均原生支持 `ainvoke`，因此这里直接复用已构建的模型实例，无需 subclasses 覆写。
        """
        message = await self.llm.ainvoke(messages, **kwargs)
        return {
            'content': self._chunk_text(message),
            'usage': self._usage_dict(message),
            'model': self._model_name(message),
            'finish_reason': self._finish_reason(message),
            'response_metadata': dict(getattr(message, 'response_metadata', None) or {}),
            'reasoning': self._reasoning_text(message),
        }

    # ---------- 契约字段提取工具 ----------

    @staticmethod
    def _chunk_text(chunk: Any) -> str:
        """提取纯文本（P49：兼容 list 多模态块与非 str 内容）"""
        content = getattr(chunk, 'content', chunk)
        if isinstance(content, list):
            parts = []
            for part in content:
                if isinstance(part, dict):
                    parts.append(part.get('text', '') or '')
                else:
                    parts.append(str(part))
            return ''.join(parts)
        if isinstance(content, str):
            return content
        if content is None:
            return ''
        return str(content)

    @staticmethod
    def _reasoning_text(chunk: Any) -> str:
        """提取推理增量（`reasoning_content` / `reasoning`），无则返回空串

        langchain-openai（1.6.x）在 `_convert_delta_to_message_chunk` 里**只取 content**，
        供应商返回的 `reasoning_content` 会被直接丢弃；因此各适配器需自行把它
        塞进 `additional_kwargs`，这里再统一取出来。
        """
        kwargs = getattr(chunk, 'additional_kwargs', None) or {}
        if not isinstance(kwargs, dict):
            return ''
        for key in ('reasoning_content', 'reasoning'):
            value = kwargs.get(key)
            if isinstance(value, str) and value:
                return value
        return ''

    @staticmethod
    def _usage_dict(message: Any) -> Optional[Dict[str, int]]:
        """提取 usage_metadata"""
        usage = getattr(message, 'usage_metadata', None)
        if not usage:
            return None
        return dict(usage)

    @classmethod
    def _finish_reason(cls, message: Any) -> Optional[str]:
        """提取并归一 finish_reason（兼容 Anthropic 的 stop_reason 命名）"""
        meta = getattr(message, 'response_metadata', None) or {}
        reason = meta.get('finish_reason') or meta.get('stop_reason')
        if reason is None:
            return None
        return _FINISH_REASON_ALIASES.get(reason, reason)

    @staticmethod
    def _model_name(message: Any) -> str:
        """提取模型名（优先 response_metadata.model_name）"""
        meta = getattr(message, 'response_metadata', None) or {}
        if meta.get('model_name'):
            return meta['model_name']
        if getattr(message, 'model_name', None):
            return message.model_name
        return getattr(message, 'model', '') or ''
