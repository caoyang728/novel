"""适配器层单测：统一契约、chunk 文本兜底、finish_reason 归一、provider 路由"""
import asyncio
from unittest.mock import patch

from django.test import SimpleTestCase

from agent.adapters import (
    ANTHROPIC_PROVIDERS,
    AnthropicAdapter,
    BaseAdapter,
    OpenAIAdapter,
    get_adapter,
)
from agent.adapters.base import AdapterError, NonRetryableAdapterError, RetryableAdapterError
from agent.tests.helpers import FakeMessage


class ChunkTextTest(SimpleTestCase):
    """`_chunk_text` 兜底（P49）"""

    def test_str_content(self):
        self.assertEqual(BaseAdapter._chunk_text(FakeMessage(content='hello')), 'hello')

    def test_list_multimodal_content(self):
        msg = FakeMessage(content=[{'type': 'text', 'text': 'a'}, {'text': 'b'}, 'c'])
        self.assertEqual(BaseAdapter._chunk_text(msg), 'abc')

    def test_none_and_non_str_content(self):
        self.assertEqual(BaseAdapter._chunk_text(FakeMessage(content=None)), '')
        self.assertEqual(BaseAdapter._chunk_text(FakeMessage(content=123)), '123')

    def test_plain_string_input(self):
        self.assertEqual(BaseAdapter._chunk_text('raw'), 'raw')


class UsageAndMetadataTest(SimpleTestCase):
    """`_usage_dict` / `_finish_reason` / `_model_name`"""

    def test_usage_dict(self):
        msg = FakeMessage(usage_metadata={'input_tokens': 3})
        self.assertEqual(BaseAdapter._usage_dict(msg), {'input_tokens': 3})
        self.assertIsNone(BaseAdapter._usage_dict(FakeMessage(usage_metadata=None)))

    def test_finish_reason_from_finish_reason(self):
        msg = FakeMessage(response_metadata={'finish_reason': 'stop'})
        self.assertEqual(BaseAdapter._finish_reason(msg), 'stop')

    def test_finish_reason_from_stop_reason_and_alias(self):
        msg = FakeMessage(response_metadata={'stop_reason': 'max_tokens'})
        self.assertEqual(BaseAdapter._finish_reason(msg), 'length')
        msg2 = FakeMessage(response_metadata={'stop_reason': 'end_turn'})
        self.assertEqual(BaseAdapter._finish_reason(msg2), 'stop')

    def test_finish_reason_none(self):
        self.assertIsNone(BaseAdapter._finish_reason(FakeMessage()))

    def test_model_name(self):
        msg = FakeMessage(response_metadata={'model_name': 'gpt-4o'})
        self.assertEqual(BaseAdapter._model_name(msg), 'gpt-4o')
        self.assertEqual(BaseAdapter._model_name(FakeMessage()), 'fake-model')


class ReasoningTextTest(SimpleTestCase):
    """`_reasoning_text`：推理增量提取"""

    def test_reasoning_content_key(self):
        msg = FakeMessage(additional_kwargs={'reasoning_content': '思考中'})
        self.assertEqual(BaseAdapter._reasoning_text(msg), '思考中')

    def test_reasoning_key(self):
        msg = FakeMessage(additional_kwargs={'reasoning': 'thinking'})
        self.assertEqual(BaseAdapter._reasoning_text(msg), 'thinking')

    def test_no_reasoning(self):
        self.assertEqual(BaseAdapter._reasoning_text(FakeMessage()), '')
        self.assertEqual(BaseAdapter._reasoning_text(FakeMessage(additional_kwargs={'x': 1})), '')
        # 非字符串 / 空串一律视为无推理
        self.assertEqual(BaseAdapter._reasoning_text(
            FakeMessage(additional_kwargs={'reasoning_content': 123})), '')
        self.assertEqual(BaseAdapter._reasoning_text(
            FakeMessage(additional_kwargs={'reasoning_content': ''})), '')

    def test_additional_kwargs_not_dict(self):
        """`additional_kwargs` 结构异常时不能抛错"""
        msg = FakeMessage()
        msg.additional_kwargs = 'not-a-dict'
        self.assertEqual(BaseAdapter._reasoning_text(msg), '')


class ReasoningChatOpenAITest(SimpleTestCase):
    """子类把供应商的 delta.reasoning 补回 `additional_kwargs`"""

    def setUp(self):
        from langchain_core.messages import AIMessageChunk
        self.chunk_class = AIMessageChunk
        self.llm = OpenAIAdapter(model='mimo-v2.5', api_key='sk-test').llm

    def _convert(self, chunk):
        return self.llm._convert_chunk_to_generation_chunk(chunk, self.chunk_class, None)

    def test_reasoning_content_injected(self):
        gc = self._convert({'choices': [{'delta': {'reasoning_content': '想'}}]})
        self.assertEqual(gc.message.additional_kwargs['reasoning_content'], '想')
        self.assertEqual(gc.message.content, '')

    def test_reasoning_key_injected(self):
        gc = self._convert({'choices': [{'delta': {'reasoning': 'think'}}]})
        self.assertEqual(gc.message.additional_kwargs['reasoning_content'], 'think')

    def test_content_chunk_untouched(self):
        gc = self._convert({'choices': [{'delta': {'content': '正文'}}]})
        self.assertEqual(gc.message.content, '正文')
        self.assertNotIn('reasoning_content', gc.message.additional_kwargs)

    def test_empty_choices_no_reasoning(self):
        gc = self._convert({'choices': []})
        self.assertNotIn('reasoning_content', gc.message.additional_kwargs)

    def test_malformed_chunk_is_tolerated(self):
        """结构异常（如 None）时返回空串，不影响主流程"""
        self.assertEqual(self.llm._extract_reasoning_delta(None), '')
        self.assertEqual(self.llm._extract_reasoning_delta({'choices': [{}]}), '')
        self.assertEqual(self.llm._extract_reasoning_delta({'choices': [{'delta': None}]}), '')


class OpenAIAdapterTest(SimpleTestCase):
    """OpenAI 适配器 invoke / stream 契约"""

    def _adapter(self, message=None, chunks=None):
        adapter = OpenAIAdapter(model='deepseek-chat', api_key='sk-test')
        adapter.llm = _FakeLLM(message=message, chunks=chunks or [])
        return adapter

    def test_invoke_contract(self):
        msg = FakeMessage(content='hi', usage_metadata={'input_tokens': 1},
                          response_metadata={'finish_reason': 'stop'})
        adapter = self._adapter(message=msg)
        result = adapter.invoke([('user', 'q')])
        self.assertEqual(result['content'], 'hi')
        self.assertEqual(result['usage'], {'input_tokens': 1})
        self.assertEqual(result['finish_reason'], 'stop')
        self.assertEqual(result['model'], 'fake-model')
        self.assertEqual(result['response_metadata'], {'finish_reason': 'stop'})
        self.assertEqual(result['reasoning'], '')

    def test_invoke_contract_exposes_reasoning(self):
        msg = FakeMessage(content='hi', additional_kwargs={'reasoning_content': '想'})
        adapter = self._adapter(message=msg)
        self.assertEqual(adapter.invoke([('user', 'q')])['reasoning'], '想')

    def test_stream_contract(self):
        chunks = [
            FakeMessage(content='a'),
            FakeMessage(content='b', usage_metadata={'input_tokens': 2},
                        response_metadata={'finish_reason': 'stop'}),
        ]
        adapter = self._adapter(chunks=chunks)
        items = list(adapter.stream([('user', 'q')]))
        self.assertEqual([i['content'] for i in items], ['a', 'b'])
        self.assertEqual(items[1]['usage'], {'input_tokens': 2})
        self.assertEqual(items[1]['finish_reason'], 'stop')
        self.assertEqual([i['reasoning'] for i in items], ['', ''])

    def test_stream_contract_exposes_reasoning(self):
        """推理模型：content 为空、reasoning 有值（思考阶段）"""
        chunks = [FakeMessage(content='', additional_kwargs={'reasoning_content': '想'}),
                  FakeMessage(content='正文')]
        adapter = self._adapter(chunks=chunks)
        items = list(adapter.stream([('user', 'q')]))
        self.assertEqual([i['content'] for i in items], ['', '正文'])
        self.assertEqual([i['reasoning'] for i in items], ['想', ''])

    def test_ainvoke_contract(self):
        """plan 12.4：基类 ainvoke 复用底层 LangChain 模型的异步接口"""
        msg = FakeMessage(content='hi', usage_metadata={'input_tokens': 1},
                          response_metadata={'finish_reason': 'stop'})
        adapter = self._adapter(message=msg)
        result = asyncio.run(adapter.ainvoke([('user', 'q')]))
        self.assertEqual(result['content'], 'hi')
        self.assertEqual(result['usage'], {'input_tokens': 1})
        self.assertEqual(result['finish_reason'], 'stop')
        self.assertEqual(result['model'], 'fake-model')
        self.assertEqual(result['response_metadata'], {'finish_reason': 'stop'})
        self.assertEqual(len(adapter.llm.ainvoke_calls), 1)


class AnthropicAdapterTest(SimpleTestCase):
    """Anthropic 适配器：默认 max_tokens 与契约"""

    def test_default_max_tokens(self):
        with patch('langchain_anthropic.ChatAnthropic', _RecordingChatAnthropic):
            adapter = AnthropicAdapter(model='claude-3-5-sonnet', api_key='sk-test')
        self.assertEqual(adapter.llm.kwargs.get('max_tokens'), 8192)

    def test_invoke_contract_uses_stop_reason(self):
        recorder = _RecordingChatAnthropic
        recorder.message = FakeMessage(content='reply',
                                       response_metadata={'stop_reason': 'max_tokens'})
        with patch('langchain_anthropic.ChatAnthropic', recorder):
            adapter = AnthropicAdapter(model='claude-3-5-sonnet', api_key='sk-test')
        result = adapter.invoke([('user', 'q')])
        self.assertEqual(result['content'], 'reply')
        self.assertEqual(result['finish_reason'], 'length')

    def test_stream_contract(self):
        recorder = _RecordingChatAnthropic
        recorder.message = None
        recorder.chunks = [FakeMessage(content='x'), FakeMessage(content='y')]
        with patch('langchain_anthropic.ChatAnthropic', recorder):
            adapter = AnthropicAdapter(model='claude-3-5-sonnet', api_key='sk-test')
        items = list(adapter.stream([('user', 'q')]))
        self.assertEqual([i['content'] for i in items], ['x', 'y'])

    def test_base_url_passed(self):
        with patch('langchain_anthropic.ChatAnthropic', _RecordingChatAnthropic):
            adapter = AnthropicAdapter(model='claude-3-5-sonnet', api_key='sk-test',
                                       base_url='https://proxy.example.com')
        self.assertEqual(adapter.llm.kwargs.get('base_url'), 'https://proxy.example.com')

    def test_falls_back_when_stream_usage_and_timeout_unsupported(self):
        with patch('langchain_anthropic.ChatAnthropic', _StrictChatAnthropic):
            adapter = AnthropicAdapter(model='claude-3-5-sonnet', api_key='sk-test', timeout=30)
        self.assertNotIn('stream_usage', adapter.llm.kwargs)
        self.assertNotIn('timeout', adapter.llm.kwargs)
        self.assertEqual(adapter.llm.kwargs.get('max_tokens'), 8192)


class GetAdapterTest(SimpleTestCase):
    """provider 路由"""

    def test_anthropic_providers(self):
        with patch('langchain_anthropic.ChatAnthropic', _RecordingChatAnthropic):
            for provider in ANTHROPIC_PROVIDERS:
                self.assertIsInstance(
                    get_adapter(provider, model='claude-3-5-sonnet', api_key='k'),
                    AnthropicAdapter,
                )

    def test_unknown_provider_falls_back_to_openai(self):
        self.assertIsInstance(get_adapter('deepseek', model='deepseek-chat', api_key='k'),
                              OpenAIAdapter)


class AdapterErrorTest(SimpleTestCase):
    """异常层级"""

    def test_error_hierarchy(self):
        self.assertTrue(issubclass(RetryableAdapterError, AdapterError))
        self.assertTrue(issubclass(NonRetryableAdapterError, AdapterError))
        err = AdapterError('boom', status_code=500, original=ValueError('x'))
        self.assertEqual(err.status_code, 500)
        self.assertIsInstance(err.original, ValueError)


class _FakeLLM:
    """模拟 ChatOpenAI 实例"""

    def __init__(self, message=None, chunks=None):
        self.message = message
        self.chunks = list(chunks or [])
        self.ainvoke_calls = []

    def invoke(self, messages, **kwargs):
        return self.message

    async def ainvoke(self, messages, **kwargs):
        self.ainvoke_calls.append((list(messages), dict(kwargs)))
        return self.message

    def stream(self, messages, **kwargs):
        for chunk in self.chunks:
            yield chunk


class _RecordingChatAnthropic:
    """记录构造参数并模拟 invoke / stream 的 ChatAnthropic 替身"""

    message = None
    chunks = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs

    def invoke(self, messages, **kwargs):
        return type(self).message

    async def ainvoke(self, messages, **kwargs):
        return type(self).message

    def stream(self, messages, **kwargs):
        for chunk in type(self).chunks:
            yield chunk


class _StrictChatAnthropic:
    """模拟旧版 langchain-anthropic：不支持 stream_usage / timeout"""

    def __init__(self, **kwargs):
        if 'stream_usage' in kwargs:
            raise TypeError('unexpected keyword argument stream_usage')
        if 'timeout' in kwargs:
            raise TypeError('unexpected keyword argument timeout')
        self.kwargs = kwargs
