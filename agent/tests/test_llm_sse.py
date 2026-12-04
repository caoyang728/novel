"""SSE 工厂单测：事件格式、think 剥离、三个响应头、complete/error 语义、静默期心跳与超时"""
import threading
import time
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings

from agent.config import ResolvedConfig
from agent.llm_client import LLMClient, ResponseFormat
from agent.llm_sse import (ThinkStripper, VOLUME_TIMEOUT_MSG, llm_sse_response,
                           sse_event, sse_response)
from agent.tests.helpers import FakeAdapter, make_chunk, make_usage
from apps.user.models import LLMConfig as UserLLMBaseConfig

User = get_user_model()

MESSAGES = [('user', '你好')]


class SseEventTest(SimpleTestCase):
    def test_flat_payload(self):
        self.assertEqual(sse_event('complete', {'a': 1}),
                         'data: {"type": "complete", "a": 1}\n\n')

    def test_data_none(self):
        self.assertEqual(sse_event('chunk'), 'data: {"type": "chunk"}\n\n')

    def test_unicode_not_escaped(self):
        self.assertIn('中文', sse_event('chunk', {'content': '中文'}))


class ThinkStripperTest(SimpleTestCase):
    def test_plain_text_passthrough(self):
        stripper = ThinkStripper()
        self.assertEqual(stripper.feed('hello'), 'hello')

    def test_single_chunk_with_think(self):
        stripper = ThinkStripper()
        self.assertEqual(stripper.feed('<think>hidden</think>visible'), 'visible')

    def test_split_across_chunks(self):
        stripper = ThinkStripper()
        self.assertEqual(stripper.feed('<thi'), '')
        self.assertEqual(stripper.feed('nk>hidden'), '')
        self.assertEqual(stripper.feed('</thi'), '')
        self.assertEqual(stripper.feed('nk>visible'), 'visible')

    def test_partial_open_tag_held_back(self):
        stripper = ThinkStripper()
        self.assertEqual(stripper.feed('abc<thi'), 'abc')
        self.assertEqual(stripper.feed('nk>x</think>y'), 'y')

    def test_flush_drops_unclosed_think(self):
        stripper = ThinkStripper()
        stripper.feed('<think>never closed')
        self.assertEqual(stripper.flush(), '')

    def test_flush_returns_pending_normal_text(self):
        stripper = ThinkStripper()
        stripper.feed('tail<thi')
        self.assertEqual(stripper.flush(), '<thi')

    def test_empty_feed(self):
        self.assertEqual(ThinkStripper().feed(''), '')


class _FakeTimer:
    """可控定时器：由内层生成器在指定时刻手动触发（配合 `patch` 使用）"""

    instances = []

    def __init__(self, interval, function):
        self.interval = interval
        self.function = function
        self.cancelled = False
        _FakeTimer.instances.append(self)

    def start(self):
        pass

    def cancel(self):
        self.cancelled = True

    def fire(self):
        self.function()


def _timed_out_body(generator, **kwargs):
    """跑一遍 `sse_response`，在生成过程中触发超时，返回完整响应体"""
    _FakeTimer.instances = []
    with patch('agent.llm_sse.threading.Timer', _FakeTimer):
        response = sse_response(generator, **kwargs)
        body = b''.join(response.streaming_content).decode()
    return body, _FakeTimer.instances[0]


class SseResponseTest(SimpleTestCase):
    def test_headers_and_content(self):
        response = sse_response(lambda: iter(['a', 'b']), timeout=60)
        self.assertEqual(response['Content-Type'], 'text/event-stream')
        self.assertEqual(response['Cache-Control'], 'no-cache')
        self.assertEqual(response['X-Accel-Buffering'], 'no')
        body = b''.join(response.streaming_content).decode()
        self.assertEqual(body, 'ab')
        response.close()

    def test_timeout_emits_error_and_closes_inner_generator(self):
        """超时中断必须补发 error：否则前端只见 chunk 后无声结束，无从判断失败"""
        closed = []

        def generator():
            try:
                yield 'a'
                _FakeTimer.instances[-1].fire()  # 模拟此刻到达超时点
                yield 'b'
            finally:
                closed.append(True)

        body, _ = _timed_out_body(generator, timeout=30)

        self.assertIn('"type": "error"', body)
        self.assertIn('"timeout": 30', body)
        self.assertIn('生成超时（30秒）', body)
        # 超时前已产出的内容保留，超时后的内容不再推送
        self.assertTrue(body.startswith('a'))
        self.assertNotIn('b', body)
        # 内层生成器被及时关闭，释放其持有的 LLM 流连接
        self.assertEqual(closed, [True])

    def test_timeout_message_is_scene_specific(self):
        """超时文案按场景可定制：大纲等通用场景不应出现「减少单卷章节数」"""

        def generator():
            yield 'a'
            _FakeTimer.instances[-1].fire()
            yield 'b'

        body, _ = _timed_out_body(generator, timeout=60)
        self.assertIn('生成超时（60秒）', body)
        self.assertIn('请稍后重试', body)
        self.assertNotIn('减少单卷章节数', body)

        body, _ = _timed_out_body(generator, timeout=600,
                                  timeout_msg=VOLUME_TIMEOUT_MSG)
        self.assertIn('生成超时（600秒）', body)
        self.assertIn('请减少单卷章节数或稍后重试', body)

    def test_no_error_when_not_timed_out(self):
        response = sse_response(lambda: iter(['a']), timeout=60)
        body = b''.join(response.streaming_content).decode()
        self.assertNotIn('"type": "error"', body)
        response.close()

    def test_heartbeat_emitted_while_upstream_silent(self):
        """上游静默期必须持续推 ping，前端才能区分「在生成」与「连接已死」"""

        def generator():
            time.sleep(0.2)   # 模拟模型长时间不吐 token
            yield 'a'

        response = sse_response(generator, timeout=60, heartbeat=0.02)
        body = b''.join(response.streaming_content).decode()
        response.close()

        self.assertIn('"type": "ping"', body)
        self.assertIn('a', body)

    def test_timeout_fires_even_if_upstream_never_yields(self):
        """上游彻底静默（一个事件都不产出）时超时也必须生效并补发 error"""
        release = threading.Event()

        def generator():
            release.wait(1)   # 永不产出，直到测试结束才放行
            yield 'never'

        _FakeTimer.instances = []
        with patch('agent.llm_sse.threading.Timer', _FakeTimer):
            response = sse_response(generator, timeout=30, heartbeat=0.02)
            stream = iter(response.streaming_content)
            first = next(stream)          # 第一帧必为心跳
            _FakeTimer.instances[0].fire()  # 模拟此刻到达超时点
            second = next(stream)         # 紧随其后的必为超时 error

        release.set()
        self.assertIn('"type": "ping"', first.decode())
        self.assertIn('"type": "error"', second.decode())
        self.assertIn('"timeout": 30', second.decode())
        self.assertIn('生成超时（30秒）', second.decode())


@override_settings(LLM_RETRY=1, LLM_RETRY_INTERVAL=1)
class LLMSseResponseTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='sse_user', password='pwd')
        self.llm_config = UserLLMBaseConfig(
            user=self.user, name='cfg', provider='openai', model_name='deepseek-chat')
        self.llm_config.set_api_key('sk-test')
        self.llm_config.save()

    def _client(self, adapter, response_format=ResponseFormat.TEXT):
        config = ResolvedConfig(params={}, provider='fake', model='fake-model',
                                llm_config=self.llm_config,
                                response_format=response_format)
        return LLMClient(adapter=adapter, config=config, user=self.user, scene='default')

    @staticmethod
    def _read(response):
        return b''.join(response.streaming_content).decode()

    @patch('time.sleep')
    def test_text_stream_emits_chunks_and_complete(self, _sleep):
        adapter = FakeAdapter(stream_results=[[
            make_chunk('你'),
            make_chunk('好', usage=make_usage(), finish_reason='stop'),
        ]])
        response = llm_sse_response(self._client(adapter), messages=MESSAGES,
                                    response_format=ResponseFormat.TEXT)
        body = self._read(response)

        self.assertIn('"type": "chunk", "content": "你"', body)
        self.assertIn('"type": "complete", "content": "你好"', body)

    @patch('time.sleep')
    def test_json_complete_is_flat(self, _sleep):
        adapter = FakeAdapter(stream_results=[[
            make_chunk('{"patch_list": []}', usage=make_usage(), finish_reason='stop'),
        ]])
        response = llm_sse_response(self._client(adapter, ResponseFormat.JSON),
                                    messages=MESSAGES,
                                    response_format=ResponseFormat.JSON)
        body = self._read(response)

        self.assertIn('"type": "complete", "patch_list": []', body)

    @patch('time.sleep')
    def test_think_content_not_streamed(self, _sleep):
        adapter = FakeAdapter(stream_results=[[
            make_chunk('<think>隐藏'),
            make_chunk('</think>可见', usage=make_usage(), finish_reason='stop'),
        ]])
        response = llm_sse_response(self._client(adapter), messages=MESSAGES,
                                    response_format=ResponseFormat.TEXT)
        body = self._read(response)

        self.assertIn('可见', body)
        self.assertNotIn('隐藏', body)

    @patch('time.sleep')
    def test_error_event_on_failure(self, _sleep):
        adapter = FakeAdapter(stream_results=[RuntimeError('boom')])
        response = llm_sse_response(self._client(adapter), messages=MESSAGES,
                                    response_format=ResponseFormat.TEXT,
                                    error_msg='操作失败，请重试')
        body = self._read(response)

        self.assertIn('"type": "error"', body)
        self.assertIn('"message": "操作失败，请重试"', body)

    @patch('time.sleep')
    def test_task_id_emitted_when_cache_enabled(self, _sleep):
        adapter = FakeAdapter(stream_results=[[
            make_chunk('hi', usage=make_usage(), finish_reason='stop'),
        ]])
        response = llm_sse_response(self._client(adapter), messages=MESSAGES,
                                    response_format=ResponseFormat.TEXT,
                                    enable_cache=True)
        body = self._read(response)

        self.assertIn('"type": "task_id"', body)
        self.assertIn('"id"', body)

    @patch('time.sleep')
    def test_post_process_applied(self, _sleep):
        adapter = FakeAdapter(stream_results=[[
            make_chunk('raw', usage=make_usage(), finish_reason='stop'),
        ]])
        response = llm_sse_response(self._client(adapter), messages=MESSAGES,
                                    response_format=ResponseFormat.TEXT,
                                    post_process=lambda item: f'processed:{item.raw_content}')
        body = self._read(response)

        self.assertIn('"content": "processed:raw"', body)

    @patch('time.sleep')
    def test_emit_raw_false_suppresses_raw_chunks(self, _sleep):
        adapter = FakeAdapter(stream_results=[[
            make_chunk('{"patch_list": []}', usage=make_usage(), finish_reason='stop'),
        ]])
        client = self._client(adapter, ResponseFormat.JSON)
        response = llm_sse_response(client, messages=MESSAGES, structured=True,
                                    structured_kwargs={'preferred_keys': ('patch_list',)},
                                    emit_raw=False)
        body = self._read(response)

        self.assertNotIn('"type": "chunk"', body)
        self.assertIn('"type": "complete", "patch_list": []', body)

    @patch('time.sleep')
    def test_post_chunks_emitted_before_complete(self, _sleep):
        adapter = FakeAdapter(stream_results=[[
            make_chunk('{"patch_list": []}', usage=make_usage(), finish_reason='stop'),
        ]])
        client = self._client(adapter, ResponseFormat.JSON)
        response = llm_sse_response(
            client, messages=MESSAGES, structured=True,
            structured_kwargs={'preferred_keys': ('patch_list',)},
            emit_raw=False,
            post_process=lambda item: {'content': 'ABCDEF'},
            post_chunks=lambda value: [value['content'][i:i + 2]
                                       for i in range(0, len(value['content']), 2)],
        )
        body = self._read(response)

        for piece in ('AB', 'CD', 'EF'):
            self.assertIn(f'"type": "chunk", "content": "{piece}"', body)
        # 派生 chunk 必须出现在 complete 之前
        self.assertLess(body.index('"content": "AB"'), body.index('"type": "complete"'))

    @patch('time.sleep')
    def test_parse_error_message_propagated(self, _sleep):
        adapter = FakeAdapter(stream_results=[[
            make_chunk('not a json', usage=make_usage(), finish_reason='stop'),
        ]])
        client = self._client(adapter, ResponseFormat.JSON)
        response = llm_sse_response(client, messages=MESSAGES, structured=True,
                                    structured_kwargs={'max_rounds': 1},
                                    error_msg='操作失败，请重试')
        body = self._read(response)

        self.assertIn('"type": "error"', body)
        self.assertIn('AI 多次输出格式异常', body)

    @patch('time.sleep')
    def test_chain_style_stream(self, _sleep):
        from agent.tests.helpers import FakeChain, FakeMessage
        chain = FakeChain(chunks=[
            FakeMessage(content='he'),
            FakeMessage(content='llo', usage_metadata=make_usage(),
                        response_metadata={'finish_reason': 'stop'}),
        ])
        client = self._client(FakeAdapter())
        response = llm_sse_response(client, chain=chain, input_vars={},
                                    response_format=ResponseFormat.TEXT)
        body = self._read(response)

        self.assertIn('"type": "complete", "content": "hello"', body)

    @patch('time.sleep')
    def test_structured_mode_stream(self, _sleep):
        adapter = FakeAdapter(stream_results=[[
            make_chunk('{"patch_list": []}', usage=make_usage(), finish_reason='stop'),
        ]])
        client = self._client(adapter, ResponseFormat.JSON)
        response = llm_sse_response(client, messages=MESSAGES, structured=True,
                                    structured_kwargs={'preferred_keys': ('patch_list',)})
        body = self._read(response)

        self.assertIn('"type": "complete", "patch_list": []', body)


class SseResponseTransactionGuardTest(TestCase):
    """事务中必须退化为同线程迭代：跨线程会拿到独立 DB 连接，看不到未提交的数据

    这是 `TestCase` 的真实处境（整例包在一个事务里），也是 `ATOMIC_REQUESTS` /
    视图内 `atomic` 块的处境 —— 实测跨线程会报外键错误或整条请求挂死。
    """

    def test_no_heartbeat_inside_transaction(self):
        def generator():
            time.sleep(0.05)   # 静默期本应推心跳
            yield 'a'

        response = sse_response(generator, timeout=60, heartbeat=0.01)
        body = b''.join(response.streaming_content).decode()
        response.close()

        self.assertEqual(body, 'a')

    def test_timeout_error_still_emitted_inside_transaction(self):
        """同线程退化后无法在静默期中断，但超时到达时仍必须补发 error（否则前端无声结束）"""

        def generator():
            yield 'a'
            _FakeTimer.instances[-1].fire()
            yield 'b'

        body, _ = _timed_out_body(generator, timeout=30)

        self.assertIn('a', body)
        self.assertIn('"type": "error"', body)
        self.assertIn('"timeout": 30', body)
