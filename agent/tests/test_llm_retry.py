"""
agent/llm.py 重试逻辑测试

覆盖阶段 0 修复项：
    - P17：超时重试间隔不得跨次累积翻倍（应基于初始间隔计算）

运行命令:
    python manage.py test agent.tests.test_llm_retry --keepdb -v2
"""
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from agent.llm import LLM


class InvokeWithRetryIntervalTest(SimpleTestCase):
    """LLM.remove_invoke_with_retry 重试间隔（旧实现，已按 D3 加 remove_ 前缀）"""

    def _make_llm_with_always_timeout(self):
        """构造一个 invoke 永远抛超时异常的 LLM 实例（跳过构造器依赖）"""
        llm = LLM.__new__(LLM)

        def _always_timeout(messages, config, stream):
            raise TimeoutError('request timed out')

        llm.invoke = _always_timeout
        return llm

    @override_settings(LLM_RETRY=4, LLM_RETRY_INTERVAL=2)
    @patch('agent.llm.time.sleep')
    def test_timeout_interval_based_on_base(self, mock_sleep):
        """3 次重试的等待间隔应为 base*2/4/8 = 4/8/16，而非累积翻倍"""
        llm = self._make_llm_with_always_timeout()
        with self.assertRaises(Exception):
            llm.remove_invoke_with_retry([], max_retries=4, retry_interval=2)

        intervals = [call.args[0] for call in mock_sleep.call_args_list]
        self.assertEqual(intervals, [4, 8, 16])

    @override_settings(LLM_RETRY=3, LLM_RETRY_INTERVAL=1)
    @patch('agent.llm.time.sleep')
    def test_non_timeout_uses_base_interval(self, mock_sleep):
        """非超时异常保持固定间隔"""
        llm = LLM.__new__(LLM)

        def _always_error(messages, config, stream):
            raise ValueError('bad request')

        llm.invoke = _always_error
        with self.assertRaises(Exception):
            llm.remove_invoke_with_retry([], max_retries=3, retry_interval=1)

        intervals = [call.args[0] for call in mock_sleep.call_args_list]
        self.assertEqual(intervals, [1, 1])
