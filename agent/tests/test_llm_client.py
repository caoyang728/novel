"""LLMClient 单测：调用契约、token 记录（含失败/中断）、重试语义、chain 风格、三轮容错"""
import asyncio
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, TransactionTestCase, override_settings

from agent.adapters.base import NonRetryableAdapterError
from agent.config import ResolvedConfig, forget_model_caps, get_learned_model_cap
from agent.llm_client import (
    LLMClient,
    ResponseFormat,
    get_llm_client,
    log_usage_record,
)
from agent.parsers import ParseError, TruncatedError
from agent.trace import set_trace_id
from agent.tests.helpers import (
    FakeAdapter,
    FakeChain,
    FakeMessage,
    FirstCallRaisesChain,
    make_chunk,
    make_response,
    make_usage,
)
from apps.llm.models import TokenUsageLog
from apps.user.models import LLMConfig as UserLLMBaseConfig

User = get_user_model()

MESSAGES = [('user', '你好')]


@override_settings(LLM_RETRY=2, LLM_RETRY_INTERVAL=1)
class LLMClientInvokeTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='client_user', password='pwd')
        self.llm_config = UserLLMBaseConfig(
            user=self.user, name='cfg', provider='openai', model_name='deepseek-chat',
            input_price=1.0, output_price=2.0, cache_hit_price=0.5,
        )
        self.llm_config.set_api_key('sk-test')
        self.llm_config.save()

    def _client(self, adapter, **overrides):
        config = ResolvedConfig(params={}, provider='fake', model='fake-model',
                                llm_config=self.llm_config, response_format='text')
        for key, value in overrides.items():
            setattr(config, key, value)
        return LLMClient(adapter=adapter, config=config, user=self.user,
                         scene='default', **{k: v for k, v in overrides.items()
                                             if k in ('task_type', 'log_usage')})

    @patch('time.sleep')
    def test_invoke_success_records_tokens_and_cost(self, _sleep):
        usage = make_usage(input_tokens=1000, output_tokens=500, cached_tokens=200)
        adapter = FakeAdapter(invoke_results=[make_response('{"a": 1}', usage=usage)])
        client = self._client(adapter)

        resp = client.invoke(MESSAGES, response_format=ResponseFormat.JSON)

        self.assertEqual(resp.type, 'json')
        self.assertEqual(resp.data, {'a': 1})
        self.assertEqual(resp.model, 'fake-model')

        log = TokenUsageLog.objects.get()
        self.assertTrue(log.is_success)
        self.assertEqual(log.input_tokens, 1000)
        self.assertEqual(log.output_tokens, 500)
        self.assertEqual(log.input_cache_hit_tokens, 200)
        self.assertEqual(log.input_cache_miss_tokens, 800)
        self.assertEqual(log.total_tokens, 1500)
        self.assertEqual(float(log.cost), 0.0019)
        self.assertEqual(log.llm_config.pk, self.llm_config.pk)
        self.assertEqual(log.task_type, 'default')

    @patch('time.sleep')
    def test_invoke_retry_then_success_logs_both(self, _sleep):
        usage = make_usage()
        adapter = FakeAdapter(invoke_results=[
            make_response('不是 JSON', usage=usage),
            make_response('{"a": 1}', usage=usage),
        ])
        client = self._client(adapter)

        resp = client.invoke(MESSAGES, response_format=ResponseFormat.JSON)
        self.assertEqual(resp.data, {'a': 1})

        logs = list(TokenUsageLog.objects.order_by('id'))
        self.assertEqual(len(logs), 2)
        self.assertFalse(logs[0].is_success)
        self.assertIn('未找到 JSON', logs[0].error_message)
        self.assertTrue(logs[1].is_success)
        # 错误反馈注入：第二次调用多了一条提示消息
        self.assertEqual(len(adapter.invoke_calls[1][0]), len(MESSAGES) + 1)

    @patch('time.sleep')
    def test_invoke_all_fail_raises_and_logs_failures(self, _sleep):
        adapter = FakeAdapter(invoke_results=[
            make_response('bad', usage=make_usage()),
            make_response('bad', usage=make_usage()),
        ])
        client = self._client(adapter)

        with self.assertRaises(ParseError):
            client.invoke(MESSAGES, response_format=ResponseFormat.JSON)

        self.assertEqual(TokenUsageLog.objects.count(), 2)
        self.assertEqual(TokenUsageLog.objects.filter(is_success=False).count(), 2)

    @patch('time.sleep')
    def test_invoke_non_retryable_does_not_retry(self, _sleep):
        adapter = FakeAdapter(invoke_results=[NonRetryableAdapterError('401', status_code=401)])
        client = self._client(adapter)

        with self.assertRaises(NonRetryableAdapterError):
            client.invoke(MESSAGES, response_format=ResponseFormat.JSON)

        # 不重试：只有 1 次调用；调用级失败也会落一条 token=0 的记录（D4）
        self.assertEqual(len(adapter.invoke_calls), 1)
        log = TokenUsageLog.objects.get()
        self.assertFalse(log.is_success)
        self.assertEqual(log.total_tokens, 0)
        self.assertEqual(log.error_type, 'auth')
        self.assertTrue(log.is_final_failure)

    @patch('time.sleep')
    def test_log_usage_disabled(self, _sleep):
        adapter = FakeAdapter(invoke_results=[make_response('hi', usage=make_usage())])
        client = self._client(adapter, log_usage=False)
        client.invoke(MESSAGES, response_format=ResponseFormat.TEXT)
        self.assertEqual(TokenUsageLog.objects.count(), 0)

    @patch('time.sleep')
    def test_task_type_override(self, _sleep):
        adapter = FakeAdapter(invoke_results=[make_response('hi', usage=make_usage())])
        client = self._client(adapter, task_type='outline_build')
        client.invoke(MESSAGES, response_format=ResponseFormat.TEXT)
        self.assertEqual(TokenUsageLog.objects.get().task_type, 'outline_build')


@override_settings(LLM_RETRY=2, LLM_RETRY_INTERVAL=1)
class AdaptiveMaxTokensClipTest(TestCase):
    """厂商告知输出上限超限（400）→ 自动下调 max_tokens 并重试

    400 属不可重试错误，重试器不会兜；这里验证客户端在重试器**外**接住，
    把上限学下来后重发，避免整条链路直接失败。
    """

    LIMIT_ERROR_MESSAGE = (
        "Error code: 400 - {'error': {'code': '400', 'message': 'Param Incorrect', "
        "'param': 'max_completion_tokens is too large: 200000. This model supports at "
        "most 131072 completion tokens, whereas you provided 200000.'}}"
    )

    def setUp(self):
        forget_model_caps()
        self.addCleanup(forget_model_caps)
        self.user = User.objects.create_user(username='clip_user', password='pwd')
        self.llm_config = UserLLMBaseConfig(
            user=self.user, name='cfg', provider='openai', model_name='deepseek-v4-flash')
        self.llm_config.set_api_key('sk-test')
        self.llm_config.save()

    def _client(self, adapter, max_tokens=200000):
        config = ResolvedConfig(params={'max_tokens': max_tokens}, provider='fake',
                                model='deepseek-v4-flash', llm_config=self.llm_config,
                                response_format='text')
        return LLMClient(adapter=adapter, config=config, user=self.user, scene='default')

    def _limit_error(self):
        return NonRetryableAdapterError(self.LIMIT_ERROR_MESSAGE, status_code=400)

    @patch('time.sleep')
    def test_invoke_shrinks_and_retries(self, _sleep):
        adapter = FakeAdapter(invoke_results=[self._limit_error(),
                                              make_response('ok', usage=make_usage())])
        client = self._client(adapter)

        with patch.object(LLMClient, '_build_adapter', return_value=adapter):
            resp = client.invoke(MESSAGES, response_format=ResponseFormat.TEXT)

        self.assertEqual(resp.data, 'ok')
        self.assertEqual(len(adapter.invoke_calls), 2)
        self.assertEqual(client.config.params['max_tokens'], 131072)
        self.assertEqual(get_learned_model_cap('deepseek-v4-flash'), 131072)

    @patch('time.sleep')
    def test_stream_shrinks_and_retries_without_backoff(self, _sleep):
        adapter = FakeAdapter(stream_results=[
            self._limit_error(),
            [make_chunk('he'), make_chunk('llo', usage=make_usage(), finish_reason='stop')],
        ])
        client = self._client(adapter)

        with patch.object(LLMClient, '_build_adapter', return_value=adapter):
            items = list(client.stream(MESSAGES, response_format=ResponseFormat.TEXT))

        self.assertEqual(adapter.stream_calls, 2)
        self.assertEqual(items[-1].data, 'hello')
        self.assertEqual(client.config.params['max_tokens'], 131072)
        # 自适应下调走「立即重试」，不消耗退避等待
        _sleep.assert_not_called()

    @patch('time.sleep')
    def test_unrelated_400_is_not_adapted(self, _sleep):
        adapter = FakeAdapter(invoke_results=[
            NonRetryableAdapterError('Param Incorrect', status_code=400)])
        client = self._client(adapter)

        with self.assertRaises(NonRetryableAdapterError):
            client.invoke(MESSAGES, response_format=ResponseFormat.TEXT)

        self.assertEqual(len(adapter.invoke_calls), 1)
        self.assertEqual(client.config.params['max_tokens'], 200000)

    @patch('time.sleep')
    def test_no_shrink_when_already_within_limit(self, _sleep):
        adapter = FakeAdapter(invoke_results=[self._limit_error()])
        client = self._client(adapter, max_tokens=131072)

        with self.assertRaises(NonRetryableAdapterError):
            client.invoke(MESSAGES, response_format=ResponseFormat.TEXT)

        self.assertEqual(len(adapter.invoke_calls), 1)

    @patch('time.sleep')
    def test_invoke_chain_shrinks_bound_llm_in_place(self, _sleep):
        """chain 风格已绑定底层 llm，必须就地改其 max_tokens 才能生效"""
        bound_llm = type('BoundLLM', (), {'max_tokens': 200000})()
        adapter = FakeAdapter()
        adapter.llm = bound_llm
        client = self._client(adapter)
        chain = FirstCallRaisesChain(message=FakeMessage(content='hi'), exc=self._limit_error())

        with patch.object(LLMClient, '_build_adapter', return_value=adapter):
            resp = client.invoke_chain(chain, {}, response_format=ResponseFormat.TEXT)

        self.assertEqual(resp.data, 'hi')
        self.assertEqual(bound_llm.max_tokens, 131072)
        self.assertEqual(client.config.params['max_tokens'], 131072)


@override_settings(LLM_RETRY=2, LLM_RETRY_INTERVAL=1)
class LLMClientAinvokeTest(TransactionTestCase):
    """异步非流式调用（plan 12.4）：契约、token 记录、重试语义与同步版一致

    使用 `TransactionTestCase`：token 记录经 `sync_to_async` 在独立线程的连接上提交，
    需要真实提交的数据才能被该连接看见（`TestCase` 的事务回滚会让外键失效）。
    """

    def setUp(self):
        self.user = User.objects.create_user(username='ainvoke_user', password='pwd')
        self.llm_config = UserLLMBaseConfig(
            user=self.user, name='cfg', provider='openai', model_name='deepseek-chat',
            input_price=1.0, output_price=2.0, cache_hit_price=0.5,
        )
        self.llm_config.set_api_key('sk-test')
        self.llm_config.save()

    def _client(self, adapter, **overrides):
        config = ResolvedConfig(params={}, provider='fake', model='fake-model',
                                llm_config=self.llm_config, response_format='text')
        return LLMClient(adapter=adapter, config=config, user=self.user,
                         scene='default', **overrides)

    def test_ainvoke_success_records_tokens(self):
        usage = make_usage(input_tokens=1000, output_tokens=500)
        adapter = FakeAdapter(invoke_results=[make_response('{"a": 1}', usage=usage)])
        client = self._client(adapter)

        resp = asyncio.run(client.ainvoke(MESSAGES, response_format=ResponseFormat.JSON))

        self.assertEqual(resp.type, 'json')
        self.assertEqual(resp.data, {'a': 1})
        self.assertEqual(resp.raw_content, '{"a": 1}')
        log = TokenUsageLog.objects.get()
        self.assertTrue(log.is_success)
        self.assertEqual(log.input_tokens, 1000)
        self.assertEqual(log.output_tokens, 500)

    def test_ainvoke_retry_then_success_with_error_feedback(self):
        usage = make_usage()
        adapter = FakeAdapter(invoke_results=[
            make_response('不是 JSON', usage=usage),
            make_response('{"a": 1}', usage=usage),
        ])
        client = self._client(adapter)

        resp = asyncio.run(client.ainvoke(MESSAGES, response_format=ResponseFormat.JSON))
        self.assertEqual(resp.data, {'a': 1})

        logs = list(TokenUsageLog.objects.order_by('id'))
        self.assertEqual(len(logs), 2)
        self.assertFalse(logs[0].is_success)
        self.assertTrue(logs[1].is_success)
        # 错误反馈注入：第二次调用多了一条提示消息
        self.assertEqual(len(adapter.invoke_calls[1][0]), len(MESSAGES) + 1)

    def test_ainvoke_all_fail_raises_and_logs_failures(self):
        adapter = FakeAdapter(invoke_results=[
            make_response('bad', usage=make_usage()),
            make_response('bad', usage=make_usage()),
        ])
        client = self._client(adapter)

        with self.assertRaises(ParseError):
            asyncio.run(client.ainvoke(MESSAGES, response_format=ResponseFormat.JSON))

        self.assertEqual(TokenUsageLog.objects.count(), 2)
        self.assertEqual(TokenUsageLog.objects.filter(is_success=False).count(), 2)


@override_settings(LLM_RETRY=2, LLM_RETRY_INTERVAL=1)
class LLMClientStreamTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='stream_user', password='pwd')
        self.llm_config = UserLLMBaseConfig(
            user=self.user, name='cfg', provider='openai', model_name='deepseek-chat')
        self.llm_config.set_api_key('sk-test')
        self.llm_config.save()

    def _client(self, adapter, **overrides):
        config = ResolvedConfig(params={}, provider='fake', model='fake-model',
                                llm_config=self.llm_config, response_format='text')
        return LLMClient(adapter=adapter, config=config, user=self.user,
                         scene='default', **overrides)

    @patch('time.sleep')
    def test_stream_success(self, _sleep):
        adapter = FakeAdapter(stream_results=[[
            make_chunk('你'),
            make_chunk('好', usage=make_usage(), finish_reason='stop'),
        ]])
        client = self._client(adapter)

        items = list(client.stream(MESSAGES, response_format=ResponseFormat.TEXT))

        self.assertEqual([i.type for i in items], ['chunk', 'chunk', 'text'])
        self.assertEqual(items[-1].data, '你好')
        self.assertEqual(items[-1].usage, make_usage())
        log = TokenUsageLog.objects.get()
        self.assertTrue(log.is_success)

    @patch('time.sleep')
    def test_stream_emits_reasoning_chunk(self, _sleep):
        """思考阶段推 reasoning chunk，且不污染正文"""
        adapter = FakeAdapter(stream_results=[[
            make_chunk(reasoning='思考'),
            make_chunk('你好', usage=make_usage(), finish_reason='stop'),
        ]])
        client = self._client(adapter)

        items = list(client.stream(MESSAGES, response_format=ResponseFormat.TEXT))

        self.assertEqual([i.type for i in items], ['chunk', 'chunk', 'text'])
        self.assertEqual(items[0].data, '思考')
        self.assertEqual(items[0].raw_content, '')
        self.assertEqual(items[-1].data, '你好')
        self.assertTrue(TokenUsageLog.objects.get().is_success)

    @patch('time.sleep')
    def test_stream_error_after_chunk_does_not_retry(self, _sleep):
        adapter = FakeAdapter(stream_results=[[
            make_chunk('部分'),
            RuntimeError('boom'),
        ]])
        client = self._client(adapter)

        with self.assertRaises(RuntimeError):
            list(client.stream(MESSAGES, response_format=ResponseFormat.TEXT))

        self.assertEqual(adapter.stream_calls, 1)
        log = TokenUsageLog.objects.get()
        self.assertFalse(log.is_success)
        self.assertIn('boom', log.error_message)

    @patch('time.sleep')
    def test_stream_error_before_chunk_retries(self, _sleep):
        adapter = FakeAdapter(stream_results=[
            RuntimeError('timeout'),
            [make_chunk('hi', usage=make_usage(), finish_reason='stop')],
        ])
        client = self._client(adapter)

        items = list(client.stream(MESSAGES, response_format=ResponseFormat.TEXT))

        self.assertEqual(adapter.stream_calls, 2)
        self.assertEqual(items[-1].data, 'hi')
        # 错误反馈注入到第二次调用
        self.assertEqual(len(adapter.stream_messages[1]), len(MESSAGES) + 1)
        logs = list(TokenUsageLog.objects.order_by('id'))
        self.assertEqual(len(logs), 2)
        self.assertFalse(logs[0].is_success)
        self.assertTrue(logs[1].is_success)

    @patch('time.sleep')
    def test_stream_interrupted_still_logs(self, _sleep):
        adapter = FakeAdapter(stream_results=[[
            make_chunk('a', usage=make_usage()),
            make_chunk('b'),
        ]])
        client = self._client(adapter)

        gen = client.stream(MESSAGES, response_format=ResponseFormat.TEXT)
        first = next(gen)
        self.assertEqual(first.data, 'a')
        gen.close()

        log = TokenUsageLog.objects.get()
        self.assertFalse(log.is_success)
        self.assertEqual(log.error_message, '生成被中断')


@override_settings(LLM_RETRY=2, LLM_RETRY_INTERVAL=1)
class LLMClientChainTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='chain_user', password='pwd')
        self.llm_config = UserLLMBaseConfig(
            user=self.user, name='cfg', provider='openai', model_name='deepseek-chat')
        self.llm_config.set_api_key('sk-test')
        self.llm_config.save()

    def _client(self, adapter):
        config = ResolvedConfig(params={}, provider='fake', model='fake-model',
                                llm_config=self.llm_config, response_format='text')
        return LLMClient(adapter=adapter, config=config, user=self.user, scene='default')

    @patch('time.sleep')
    def test_invoke_chain_success(self, _sleep):
        message = FakeMessage(content='{"a": 1}', usage_metadata=make_usage(),
                              response_metadata={'finish_reason': 'stop'})
        chain = FakeChain(message=message)
        client = self._client(FakeAdapter())

        resp = client.invoke_chain(chain, {'q': 'x'}, response_format=ResponseFormat.JSON)

        self.assertEqual(resp.data, {'a': 1})
        self.assertEqual(resp.raw_content, '{"a": 1}')
        self.assertTrue(TokenUsageLog.objects.get().is_success)

    @patch('time.sleep')
    def test_invoke_chain_retries_then_raises(self, _sleep):
        chain = FakeChain(message=FakeMessage(content='not json'))
        client = self._client(FakeAdapter())

        with self.assertRaises(ParseError):
            client.invoke_chain(chain, {}, response_format=ResponseFormat.JSON)

        self.assertEqual(len(chain.invoke_calls), 2)
        self.assertEqual(TokenUsageLog.objects.filter(is_success=False).count(), 2)

    @patch('time.sleep')
    def test_stream_chain_success(self, _sleep):
        chunks = [
            FakeMessage(content='he'),
            FakeMessage(content='llo', usage_metadata=make_usage(),
                        response_metadata={'finish_reason': 'stop'}),
        ]
        chain = FakeChain(chunks=chunks)
        client = self._client(FakeAdapter())

        items = list(client.stream_chain(chain, {}, response_format=ResponseFormat.TEXT))

        self.assertEqual([i.type for i in items], ['chunk', 'chunk', 'text'])
        self.assertEqual(items[-1].data, 'hello')

    @patch('time.sleep')
    def test_stream_chain_interrupted_logs(self, _sleep):
        chain = FakeChain(chunks=[FakeMessage(content='a', usage_metadata=make_usage())])
        client = self._client(FakeAdapter())

        gen = client.stream_chain(chain, {}, response_format=ResponseFormat.TEXT)
        next(gen)
        gen.close()
        self.assertFalse(TokenUsageLog.objects.get().is_success)


@override_settings(LLM_RETRY=1, LLM_RETRY_INTERVAL=1)
class StreamStructuredTest(TestCase):
    """三轮容错（D8 / D26 方案 A'）"""

    def setUp(self):
        self.user = User.objects.create_user(username='struct_user', password='pwd')
        self.llm_config = UserLLMBaseConfig(
            user=self.user, name='cfg', provider='openai', model_name='deepseek-chat')
        self.llm_config.set_api_key('sk-test')
        self.llm_config.save()

    def _client(self, adapter):
        config = ResolvedConfig(params={'temperature': 0.7}, provider='fake',
                                model='fake-model', llm_config=self.llm_config,
                                response_format='json')
        return LLMClient(adapter=adapter, config=config, user=self.user, scene='outline_build')

    @patch('time.sleep')
    def test_round1_success(self, _sleep):
        adapter = FakeAdapter(stream_results=[[
            make_chunk('{"patch'),
            make_chunk('_list": []}', usage=make_usage(), finish_reason='stop'),
        ]])
        client = self._client(adapter)

        items = list(client.stream_structured(MESSAGES, preferred_keys=('patch_list',)))

        self.assertEqual(items[0].type, 'chunk')
        self.assertEqual(items[-1].type, 'json')
        self.assertEqual(items[-1].data, {'patch_list': []})
        self.assertTrue(TokenUsageLog.objects.get().is_success)

    @patch('time.sleep')
    def test_round1_reasoning_chunks_are_streamed(self, _sleep):
        """推理模型思考阶段（content 为空、reasoning 有值）必须推流

        否则前端在思考阶段长时间收不到任何事件，最后只能由 SSE 超时报错。
        """
        adapter = FakeAdapter(stream_results=[[
            make_chunk(reasoning='想一'),
            make_chunk(reasoning='想二'),
            make_chunk('{"patch_list": []}', usage=make_usage(), finish_reason='stop'),
        ]])
        client = self._client(adapter)

        items = list(client.stream_structured(MESSAGES, preferred_keys=('patch_list',)))

        self.assertEqual([i.type for i in items], ['chunk', 'chunk', 'chunk', 'json'])
        self.assertEqual([items[0].data, items[1].data], ['想一', '想二'])
        # 思考文本不并入 raw_content（否则 JSON 解析会被污染）
        self.assertEqual(items[0].raw_content, '')
        self.assertEqual(items[-1].data, {'patch_list': []})

    @patch('agent.llm_client.get_adapter')
    @patch('time.sleep')
    def test_repair_subcall_streams_reasoning(self, _sleep, mock_get_adapter):
        """repair 子调用的推理增量同样推流"""
        repair_adapter = FakeAdapter(stream_results=[[
            make_chunk(reasoning='修复思考'),
            make_chunk('{"patch_list": []}', usage=make_usage(), finish_reason='stop'),
        ]])
        mock_get_adapter.return_value = repair_adapter
        adapter = FakeAdapter(stream_results=[[make_chunk('{"patch_list": [],}')]])
        client = self._client(adapter)

        items = list(client.stream_structured(MESSAGES, preferred_keys=('patch_list',)))

        self.assertEqual([i.type for i in items],
                         ['chunk', 'status', 'chunk', 'chunk', 'json'])
        self.assertEqual(items[2].data, '修复思考')
        self.assertEqual(items[-1].data, {'patch_list': []})

    @patch('agent.llm_client.get_adapter')
    @patch('time.sleep')
    def test_repair_subcall_success_and_logs(self, _sleep, mock_get_adapter):
        """非截断的语法错误 → 第 2 轮通用 repair 修复成功"""
        repair_adapter = FakeAdapter(stream_results=[[
            make_chunk('{"patch_list"', usage=make_usage()),
            make_chunk(': []}', finish_reason='stop'),
        ]])
        mock_get_adapter.return_value = repair_adapter
        # 使用括号平衡但语法错误的 JSON（多余逗号），避免被截断检测拦截
        adapter = FakeAdapter(stream_results=[[make_chunk('{"patch_list": [],}')]])
        client = self._client(adapter)

        items = list(client.stream_structured(
            MESSAGES, preferred_keys=('patch_list',)))

        self.assertEqual(items[-1].type, 'json')
        self.assertEqual(items[-1].data, {'patch_list': []})
        # repair 子调用必须推流：前端才能看到「正在修复」的实际输出，
        # 否则子调用期间静默，直到 SSE 超时才报错
        self.assertEqual([i.type for i in items],
                         ['chunk', 'status', 'chunk', 'chunk', 'json'])
        self.assertEqual(items[2].data, '{"patch_list"')
        self.assertEqual(items[3].data, ': []}')
        logs = list(TokenUsageLog.objects.order_by('id'))
        self.assertEqual(len(logs), 2)
        self.assertFalse(logs[0].is_success)
        self.assertTrue(logs[1].is_success)
        self.assertTrue(logs[1].task_type.endswith('_repair'))

    @patch('agent.llm_client.get_adapter')
    @patch('time.sleep')
    def test_regen_subcall_success_and_logs(self, _sleep, mock_get_adapter):
        """repair 失败后 → 第 3 轮 regen 成功（含错误上下文）"""
        # repair adapter 返回非法 JSON → repair 失败
        fail_adapter = FakeAdapter(stream_results=[[
            make_chunk('not json', usage=make_usage(), finish_reason='stop')]])
        # regen adapter 返回合法 JSON → regen 成功
        regen_adapter = FakeAdapter(stream_results=[[
            make_chunk('{"patch_list": []}', usage=make_usage(), finish_reason='stop')]])
        mock_get_adapter.side_effect = [fail_adapter, regen_adapter]
        # 括号平衡但语法错误 → 进入 repair 路径
        adapter = FakeAdapter(stream_results=[[make_chunk('{"patch_list": [],}')]])
        client = self._client(adapter)

        items = list(client.stream_structured(MESSAGES, max_rounds=2,
                                             preferred_keys=('patch_list',)))

        self.assertEqual(items[-1].type, 'json')
        logs = list(TokenUsageLog.objects.order_by('id'))
        # 第 1 轮失败，第 2 轮 repair 失败，第 3 轮 regen 成功
        self.assertEqual(len(logs), 3)
        self.assertFalse(logs[0].is_success)
        self.assertFalse(logs[1].is_success)
        self.assertTrue(logs[2].is_success)
        self.assertTrue(logs[1].task_type.endswith('_repair'))
        self.assertTrue(logs[2].task_type.endswith('_retry'))

    @patch('agent.llm_client.get_adapter')
    @patch('time.sleep')
    def test_truncated_skips_repair_goes_to_regen(self, _sleep, mock_get_adapter):
        """截断 → 跳过 repair → 直接 regen 成功"""
        regen_adapter = FakeAdapter(stream_results=[[
            make_chunk('{"patch_list": []}', usage=make_usage(), finish_reason='stop')]])
        mock_get_adapter.return_value = regen_adapter
        # finish_reason='length' 触发截断检测
        adapter = FakeAdapter(stream_results=[
            [make_chunk('{"patch_list": [{"content": "小说内容被截断了', finish_reason='length')]
        ])
        client = self._client(adapter)

        items = list(client.stream_structured(MESSAGES, max_rounds=2,
                                             preferred_keys=('patch_list',)))

        self.assertEqual(items[-1].type, 'json')
        # 只有 2 条 token 记录：第 1 轮（失败）+ 第 3 轮 regen（成功）
        # 没有 repair 记录（截断跳过）
        logs = list(TokenUsageLog.objects.order_by('id'))
        self.assertEqual(len(logs), 2)
        self.assertFalse(logs[0].is_success)  # 第 1 轮失败
        self.assertTrue(logs[1].is_success)   # regen 成功
        self.assertTrue(logs[1].task_type.endswith('_retry'))
        # regen adapter 收到的消息包含错误上下文
        regen_messages = regen_adapter.stream_messages[0]
        self.assertIn('上一次输出格式异常', regen_messages[-1][1])

    @patch('time.sleep')
    def test_total_failure_raises(self, _sleep):
        adapter = FakeAdapter(stream_results=[[make_chunk('{bad')]])
        client = self._client(adapter)

        with self.assertRaises(ParseError):
            list(client.stream_structured(MESSAGES, max_rounds=1,
                                          preferred_keys=('patch_list',)))

        self.assertEqual(TokenUsageLog.objects.filter(is_success=False).count(), 1)


class LogUsageRecordTest(TestCase):
    """`log_usage_record` 独立行为"""

    def setUp(self):
        self.user = User.objects.create_user(username='log_user', password='pwd')

    def test_manual_token_mode(self):
        log_usage_record(task_type='manual', user=self.user,
                         input_tokens=100, output_tokens=50)
        log = TokenUsageLog.objects.get()
        self.assertEqual(log.total_tokens, 150)
        self.assertEqual(log.input_cache_miss_tokens, 100)

    def test_failure_without_usage_still_records(self):
        log_usage_record(task_type='failed', user=self.user, is_success=False,
                         error_message='网络错误')
        log = TokenUsageLog.objects.get()
        self.assertFalse(log.is_success)
        self.assertEqual(log.error_message, '网络错误')
        self.assertEqual(log.total_tokens, 0)

    def test_error_message_truncated_to_500(self):
        log_usage_record(task_type='failed', user=self.user, is_success=False,
                         error_message='x' * 900)
        self.assertEqual(len(TokenUsageLog.objects.get().error_message), 500)

    def test_daily_usage_excludes_failures(self):
        log_usage_record(task_type='ok', user=self.user,
                         usage=make_usage(input_tokens=10, output_tokens=5))
        log_usage_record(task_type='bad', user=self.user, is_success=False,
                         usage=make_usage(input_tokens=99, output_tokens=99))
        usage = TokenUsageLog.get_daily_usage(self.user)
        self.assertEqual(usage['total_tokens'], 15)


@override_settings(LLM_RETRY=1, LLM_RETRY_INTERVAL=1)
class GetLLMClientFactoryTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='factory_user', password='pwd')
        self.llm_config = UserLLMBaseConfig(
            user=self.user, name='cfg', provider='openai', model_name='deepseek-chat')
        self.llm_config.set_api_key('sk-test')
        self.llm_config.save()

    @patch('agent.llm_client.get_adapter')
    def test_factory_builds_client(self, mock_get_adapter):
        adapter = FakeAdapter(invoke_results=[make_response('hi', usage=make_usage())])
        mock_get_adapter.return_value = adapter

        client = get_llm_client(user=self.user, scene='default', llm_config=self.llm_config)

        self.assertIsInstance(client, LLMClient)
        self.assertEqual(client.model, 'deepseek-chat')
        self.assertEqual(client.response_format, 'text')
        self.assertIs(client._billing_config(), self.llm_config)
        client.invoke(MESSAGES, response_format=ResponseFormat.TEXT)
        self.assertTrue(TokenUsageLog.objects.get().is_success)


class LogUsageRecordReturnTest(TestCase):
    """`log_usage_record` 新增参数与返回值（阶段 4）"""

    def setUp(self):
        self.user = User.objects.create_user(username='log_ret_user', password='pwd')

    def test_returns_created_id(self):
        log_id = log_usage_record(task_type='x', user=self.user, input_tokens=1,
                                  output_tokens=1)
        self.assertEqual(log_id, TokenUsageLog.objects.get().id)

    def test_returns_none_on_write_error(self):
        """写库失败返回 None（调用方据此跳过最终失败标记）"""
        with patch.object(TokenUsageLog.objects, 'create', side_effect=RuntimeError('db down')):
            self.assertIsNone(log_usage_record(task_type='x', user=self.user))

    def test_failure_attribution_fields_written(self):
        log_usage_record(task_type='x', user=self.user, is_success=False,
                         error_message='JSON 解析失败', error_type='json_parse',
                         finish_reason='stop', max_tokens=4096, attempt=3,
                         request_id='req-abc', is_final_failure=True)
        log = TokenUsageLog.objects.get()
        self.assertEqual(log.error_type, 'json_parse')
        self.assertEqual(log.finish_reason, 'stop')
        self.assertEqual(log.max_tokens, 4096)
        self.assertEqual(log.attempt, 3)
        self.assertEqual(log.request_id, 'req-abc')
        self.assertTrue(log.is_final_failure)

    def test_defaults_keep_legacy_callers_working(self):
        """老调用方（不传新参数）行为不变：error_type 为空、attempt=1、非最终失败"""
        log_usage_record(task_type='legacy', user=self.user, input_tokens=3)
        log = TokenUsageLog.objects.get()
        self.assertEqual(log.error_type, '')
        self.assertEqual(log.finish_reason, '')
        self.assertEqual(log.max_tokens, 0)
        self.assertEqual(log.attempt, 1)
        self.assertFalse(log.is_final_failure)


@override_settings(LLM_RETRY=2, LLM_RETRY_INTERVAL=1)
class FailureAttributionLoggingTest(TestCase):
    """失败归因落库：`request_id` 贯穿、`attempt` 序号、`is_final_failure` 只在最终失败置真"""

    def setUp(self):
        self.user = User.objects.create_user(username='attr_user', password='pwd')
        self.llm_config = UserLLMBaseConfig(
            user=self.user, name='cfg', provider='openai', model_name='deepseek-chat')
        self.llm_config.set_api_key('sk-test')
        self.llm_config.save()

    def _client(self, adapter, params=None):
        config = ResolvedConfig(params=params or {}, provider='fake', model='fake-model',
                                llm_config=self.llm_config, response_format='json')
        return LLMClient(adapter=adapter, config=config, user=self.user, scene='default')

    @patch('time.sleep')
    def test_success_record_has_finish_reason_and_blank_error_type(self, _sleep):
        adapter = FakeAdapter(invoke_results=[
            make_response('{"a": 1}', usage=make_usage(), finish_reason='stop')])
        client = self._client(adapter, params={'max_tokens': 4096})

        client.invoke(MESSAGES, response_format=ResponseFormat.JSON)

        log = TokenUsageLog.objects.get()
        self.assertTrue(log.is_success)
        self.assertEqual(log.error_type, '')
        self.assertEqual(log.finish_reason, 'stop')
        self.assertEqual(log.max_tokens, 4096)
        self.assertEqual(log.attempt, 1)
        self.assertFalse(log.is_final_failure)

    @patch('time.sleep')
    def test_retry_exhausted_shares_request_id_and_marks_last(self, _sleep):
        """重试 2 次全败 → 同一 request_id、attempt 递增、仅最后一条为最终失败"""
        adapter = FakeAdapter(invoke_results=[
            make_response('bad', usage=make_usage()),
            make_response('bad', usage=make_usage()),
        ])
        client = self._client(adapter)

        with self.assertRaises(ParseError):
            client.invoke(MESSAGES, response_format=ResponseFormat.JSON)

        logs = list(TokenUsageLog.objects.order_by('id'))
        self.assertEqual(len(logs), 2)
        self.assertEqual(logs[0].request_id, logs[1].request_id)
        self.assertTrue(logs[0].request_id)
        self.assertEqual([log.attempt for log in logs], [1, 2])
        self.assertEqual([log.error_type for log in logs], ['json_parse', 'json_parse'])
        self.assertFalse(logs[0].is_final_failure)
        self.assertTrue(logs[1].is_final_failure)

    @patch('time.sleep')
    def test_retry_then_success_has_no_final_failure(self, _sleep):
        adapter = FakeAdapter(invoke_results=[
            make_response('bad', usage=make_usage()),
            make_response('{"a": 1}', usage=make_usage()),
        ])
        client = self._client(adapter)

        client.invoke(MESSAGES, response_format=ResponseFormat.JSON)

        logs = list(TokenUsageLog.objects.order_by('id'))
        self.assertEqual([log.is_final_failure for log in logs], [False, False])
        self.assertEqual(logs[0].request_id, logs[1].request_id)
        self.assertFalse(logs[0].is_success)
        self.assertTrue(logs[1].is_success)

    @patch('time.sleep')
    def test_truncated_error_type_from_finish_reason(self, _sleep):
        adapter = FakeAdapter(invoke_results=[
            make_response('{"a": 1', usage=make_usage(), finish_reason='length'),
            make_response('{"a": 1', usage=make_usage(), finish_reason='length'),
        ])
        client = self._client(adapter)

        with self.assertRaises(ParseError):
            client.invoke(MESSAGES, response_format=ResponseFormat.JSON)

        logs = list(TokenUsageLog.objects.order_by('id'))
        self.assertEqual(logs[0].error_type, 'truncated')
        self.assertEqual(logs[0].finish_reason, 'length')

    @patch('time.sleep')
    def test_empty_output_error_type(self, _sleep):
        adapter = FakeAdapter(invoke_results=[
            make_response('', usage=make_usage()),
            make_response('', usage=make_usage()),
        ])
        client = self._client(adapter)

        with self.assertRaises(ParseError):
            client.invoke(MESSAGES, response_format=ResponseFormat.JSON)

        self.assertEqual(TokenUsageLog.objects.first().error_type, 'empty_output')

    @patch('time.sleep')
    def test_stream_interrupt_marked_as_final_and_typed(self, _sleep):
        adapter = FakeAdapter(stream_results=[[
            make_chunk('a', usage=make_usage()),
            make_chunk('b'),
        ]])
        client = self._client(adapter)

        gen = client.stream(MESSAGES, response_format=ResponseFormat.TEXT)
        next(gen)
        gen.close()

        log = TokenUsageLog.objects.get()
        self.assertEqual(log.error_type, 'interrupted')
        self.assertTrue(log.is_final_failure)
        self.assertTrue(log.request_id)
        self.assertEqual(log.attempt, 1)

    @patch('time.sleep')
    def test_stream_chain_interrupt_marked_as_final(self, _sleep):
        chain = FakeChain(chunks=[FakeMessage(content='a', usage_metadata=make_usage())])
        client = self._client(FakeAdapter())

        gen = client.stream_chain(chain, {}, response_format=ResponseFormat.TEXT)
        next(gen)
        gen.close()

        log = TokenUsageLog.objects.get()
        self.assertEqual(log.error_type, 'interrupted')
        self.assertTrue(log.is_final_failure)

    @patch('time.sleep')
    def test_stream_exhausted_retries_marks_last_only(self, _sleep):
        adapter = FakeAdapter(stream_results=[
            RuntimeError('boom-1'),
            RuntimeError('boom-2'),
        ])
        client = self._client(adapter)

        with self.assertRaises(RuntimeError):
            list(client.stream(MESSAGES, response_format=ResponseFormat.TEXT))

        logs = list(TokenUsageLog.objects.order_by('id'))
        self.assertEqual(len(logs), 2)
        self.assertEqual(logs[0].request_id, logs[1].request_id)
        self.assertEqual(logs[0].error_type, 'unknown')
        self.assertFalse(logs[0].is_final_failure)
        self.assertTrue(logs[1].is_final_failure)

    @patch('time.sleep')
    def test_invoke_chain_failure_shares_request_id(self, _sleep):
        chain = FakeChain(message=FakeMessage(content='not json'))
        client = self._client(FakeAdapter())

        with self.assertRaises(ParseError):
            client.invoke_chain(chain, {}, response_format=ResponseFormat.JSON)

        logs = list(TokenUsageLog.objects.order_by('id'))
        self.assertEqual(len(logs), 2)
        self.assertEqual(logs[0].request_id, logs[1].request_id)
        self.assertTrue(logs[1].is_final_failure)

    @patch('agent.llm_client.get_adapter')
    @patch('time.sleep')
    def test_stream_structured_total_failure_marks_final(self, _sleep, mock_get_adapter):
        """三轮全败 → 最后一次失败记录被标记为最终失败（归因 json_parse 而非空输出）"""
        mock_get_adapter.side_effect = [
            FakeAdapter(stream_results=[[make_chunk('still not json', usage=make_usage(),
                                                    finish_reason='stop')]]),
            FakeAdapter(stream_results=[[make_chunk('still not json', usage=make_usage(),
                                                    finish_reason='stop')]]),
        ]
        adapter = FakeAdapter(stream_results=[[make_chunk('{"patch_list": [],}')]])
        client = self._client(adapter)

        with self.assertRaises(ParseError):
            list(client.stream_structured(MESSAGES, preferred_keys=('patch_list',)))

        logs = list(TokenUsageLog.objects.order_by('id'))
        self.assertEqual([log.attempt for log in logs], [1, 2, 3])
        self.assertEqual(len({log.request_id for log in logs}), 1)
        self.assertEqual([log.is_final_failure for log in logs], [False, False, True])
        self.assertEqual(logs[0].error_type, 'json_parse')

    @patch('time.sleep')
    def test_call_level_failure_is_recorded_with_zero_tokens(self, _sleep):
        """调用级失败（无 usage）也落一条 token=0 的记录，并归因为 auth"""
        adapter = FakeAdapter(invoke_results=[NonRetryableAdapterError('401', status_code=401)])
        client = self._client(adapter)

        with self.assertRaises(NonRetryableAdapterError):
            client.invoke(MESSAGES, response_format=ResponseFormat.JSON)

        log = TokenUsageLog.objects.get()
        self.assertEqual(log.error_type, 'auth')
        self.assertTrue(log.is_final_failure)
        self.assertEqual(log.total_tokens, 0)
        self.assertTrue(log.request_id)


@override_settings(LLM_RETRY=2, LLM_RETRY_INTERVAL=1)
class TraceIdPropagationTest(TestCase):
    """`trace_id` 贯穿：显式入参 > contextvar 兜底；与调用级 `request_id` 互不干扰"""

    def setUp(self):
        self.user = User.objects.create_user(username='trace_prop_user', password='pwd')
        self.llm_config = UserLLMBaseConfig(
            user=self.user, name='cfg', provider='openai', model_name='deepseek-chat')
        self.llm_config.set_api_key('sk-test')
        self.llm_config.save()

    def tearDown(self):
        set_trace_id('')

    def _client(self, adapter, trace_id=None, **kwargs):
        config = ResolvedConfig(params={}, provider='fake', model='fake-model',
                                llm_config=self.llm_config, response_format='json')
        return LLMClient(adapter=adapter, config=config, user=self.user,
                         scene='default', trace_id=trace_id, **kwargs)

    # ---------- log_usage_record ----------

    def test_log_usage_record_writes_explicit_trace_id(self):
        log_usage_record(task_type='x', user=self.user, input_tokens=1,
                         trace_id='explicit-trace-id')
        self.assertEqual(TokenUsageLog.objects.get().trace_id, 'explicit-trace-id')

    def test_log_usage_record_falls_back_to_context(self):
        """老调用方（`apps/project/base.py` 的固定签名转发器）零改动自动带上"""
        set_trace_id('context-trace-id')
        log_usage_record(task_type='x', user=self.user, input_tokens=1)
        self.assertEqual(TokenUsageLog.objects.get().trace_id, 'context-trace-id')

    def test_explicit_trace_id_wins_over_context(self):
        set_trace_id('context-trace-id')
        log_usage_record(task_type='x', user=self.user, trace_id='explicit-trace-id')
        self.assertEqual(TokenUsageLog.objects.get().trace_id, 'explicit-trace-id')

    def test_trace_id_is_truncated_to_field_length(self):
        log_usage_record(task_type='x', user=self.user, trace_id='t' * 50)
        self.assertEqual(TokenUsageLog.objects.get().trace_id, 't' * 36)

    def test_blank_trace_id_when_nothing_set(self):
        log_usage_record(task_type='x', user=self.user)
        self.assertEqual(TokenUsageLog.objects.get().trace_id, '')

    # ---------- LLMClient ----------

    @patch('time.sleep')
    def test_client_trace_id_passed_to_usage_log(self, _sleep):
        adapter = FakeAdapter(invoke_results=[
            make_response('{"a": 1}', usage=make_usage())])
        client = self._client(adapter, trace_id='client-trace-id')

        client.invoke(MESSAGES, response_format=ResponseFormat.JSON)

        log = TokenUsageLog.objects.get()
        self.assertEqual(log.trace_id, 'client-trace-id')
        # 调用级 request_id 仍然独立生成（口径不受影响）
        self.assertTrue(log.request_id)
        self.assertNotEqual(log.request_id, 'client-trace-id')

    @patch('time.sleep')
    def test_client_falls_back_to_contextvar(self, _sleep):
        """SSE 把生成器丢工作线程时 contextvar 会丢，此处只验证同线程兜底路径"""
        set_trace_id('ctx-for-client')
        adapter = FakeAdapter(invoke_results=[
            make_response('{"a": 1}', usage=make_usage())])
        client = self._client(adapter)

        self.assertEqual(client.trace_id, 'ctx-for-client')
        client.invoke(MESSAGES, response_format=ResponseFormat.JSON)

        self.assertEqual(TokenUsageLog.objects.get().trace_id, 'ctx-for-client')

    @patch('time.sleep')
    def test_all_retry_attempts_share_trace_id(self, _sleep):
        """重试 2 次全败 → 两条记录 trace_id 相同（且不等于 request_id 语义）"""
        adapter = FakeAdapter(invoke_results=[
            make_response('bad', usage=make_usage()),
            make_response('bad', usage=make_usage()),
        ])
        client = self._client(adapter, trace_id='retry-trace')

        with self.assertRaises(ParseError):
            client.invoke(MESSAGES, response_format=ResponseFormat.JSON)

        logs = list(TokenUsageLog.objects.order_by('id'))
        self.assertEqual([log.trace_id for log in logs], ['retry-trace', 'retry-trace'])

    @patch('agent.llm_client.get_adapter')
    def test_factory_accepts_trace_id(self, mock_get_adapter):
        adapter = FakeAdapter(invoke_results=[
            make_response('hi', usage=make_usage())])
        mock_get_adapter.return_value = adapter

        client = get_llm_client(user=self.user, scene='default',
                                llm_config=self.llm_config, trace_id='factory-trace')

        self.assertEqual(client.trace_id, 'factory-trace')
        client.invoke(MESSAGES, response_format=ResponseFormat.TEXT)
        self.assertEqual(TokenUsageLog.objects.get().trace_id, 'factory-trace')
