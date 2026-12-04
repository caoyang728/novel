"""`agent/trace.py` 测试：trace_id 生成 / 校验 / contextvar

运行命令:
    python manage.py test agent.tests.test_trace --keepdb
"""
from django.test import SimpleTestCase

from agent.trace import (
    get_trace_id,
    new_trace_id,
    normalize_trace_id,
    set_trace_id,
)


class NewTraceIdTest(SimpleTestCase):
    """生成：32 位 hex，长度与 `max_length=36` 兼容"""

    def test_generated_id_is_hex_and_unique(self):
        first = new_trace_id()
        second = new_trace_id()

        self.assertEqual(len(first), 32)
        self.assertTrue(first.isalnum())
        self.assertNotEqual(first, second)
        # 生成值必须能通过自身的校验（闭环）
        self.assertEqual(normalize_trace_id(first), first)


class NormalizeTraceIdTest(SimpleTestCase):
    """外部输入收口：合法放行、非法 / 超长一律返回空串"""

    def test_accepts_valid_values(self):
        self.assertEqual(normalize_trace_id('abcdefgh'), 'abcdefgh')
        self.assertEqual(normalize_trace_id('a-b_c-123'), 'a-b_c-123')
        self.assertEqual(normalize_trace_id('A1B2C3D4'), 'A1B2C3D4')
        self.assertEqual(normalize_trace_id('x' * 36), 'x' * 36)
        # 前后空白先 strip 再判定
        self.assertEqual(normalize_trace_id('  abcdefgh  '), 'abcdefgh')

    def test_rejects_empty_and_none(self):
        self.assertEqual(normalize_trace_id(''), '')
        self.assertEqual(normalize_trace_id(None), '')
        self.assertEqual(normalize_trace_id('   '), '')

    def test_rejects_too_short_and_too_long(self):
        self.assertEqual(normalize_trace_id('x' * 7), '')
        self.assertEqual(normalize_trace_id('x' * 37), '')

    def test_rejects_illegal_characters(self):
        self.assertEqual(normalize_trace_id('abcdefg!'), '')
        self.assertEqual(normalize_trace_id('abcdefg h'), '')
        self.assertEqual(normalize_trace_id('中文中文中文中文'), '')
        # 防注入：分号 / 引号 / 斜杠不允许
        self.assertEqual(normalize_trace_id('abcdefg;drop'), '')
        self.assertEqual(normalize_trace_id('abcdefg"'), '')


class TraceContextVarTest(SimpleTestCase):
    """contextvar：默认空串、set/get 往返、传非法值等于清除"""

    def tearDown(self):
        set_trace_id('')

    def test_default_is_blank(self):
        set_trace_id('')
        self.assertEqual(get_trace_id(), '')

    def test_set_and_get_round_trip(self):
        set_trace_id('trace-123456')
        self.assertEqual(get_trace_id(), 'trace-123456')

    def test_illegal_value_clears(self):
        set_trace_id('trace-123456')
        set_trace_id('bad value!')
        self.assertEqual(get_trace_id(), '')
