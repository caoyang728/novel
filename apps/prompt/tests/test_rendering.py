"""`render_prompt` 渲染测试（阶段 2）

覆盖渲染相关用例：
- 只替换「已声明 **且** 有值」的变量；
- 未声明的占位符保留原文 + warning；
- 已声明但缺值 → 保留占位符 + warning；
- 字面文本花括号（中文 / 含空格 / 未闭合）原样保留且不告警；
- `{{` / `}}` 还原为 `{` / `}`，与 `str.format` 结果一致（用 `note.polish` 实模板断言）。
"""
from unittest import mock

from django.test import TestCase

from apps.note.prompts import NOTE_POLISH_USER_PROMPT
from apps.prompt.rendering import render_prompt

DECLARED = ('title_section', 'content')


class RenderPromptTest(TestCase):
    """单趟扫描渲染"""

    def test_only_declared_variables_replaced(self):
        """已声明且有值的变量被替换"""
        out = render_prompt('开头 {content} 结尾', {'content': '正文'}, DECLARED)
        self.assertEqual(out, '开头 正文 结尾')

    def test_value_coerced_to_str(self):
        """非字符串值转字符串输出"""
        out = render_prompt('{content}', {'content': 123}, DECLARED)
        self.assertEqual(out, '123')

    def test_undeclared_placeholder_kept_with_warning(self):
        """未声明的占位符保留原文，并汇总一条 warning"""
        with mock.patch('apps.prompt.rendering.logger') as mock_logger:
            out = render_prompt('a {unknown_var} b', {}, DECLARED)
        self.assertEqual(out, 'a {unknown_var} b')
        mock_logger.warning.assert_called_once()

    def test_declared_but_missing_value_kept_with_warning(self):
        """已声明但未提供值 → 保留占位符 + warning"""
        with mock.patch('apps.prompt.rendering.logger') as mock_logger:
            out = render_prompt('a {content} b', {}, DECLARED)
        self.assertEqual(out, 'a {content} b')
        mock_logger.warning.assert_called_once()

    def test_no_warning_when_all_resolved(self):
        """全部变量可替换时不产生 warning"""
        with mock.patch('apps.prompt.rendering.logger') as mock_logger:
            render_prompt('{content}', {'content': 'x'}, DECLARED)
        mock_logger.warning.assert_not_called()

    def test_literal_chinese_braces_preserved_without_warning(self):
        """中文花括号属字面文本，原样保留且不告警"""
        with mock.patch('apps.prompt.rendering.logger') as mock_logger:
            out = render_prompt('输出 {角色1的JSON对象} 即可', {}, DECLARED)
        self.assertEqual(out, '输出 {角色1的JSON对象} 即可')
        mock_logger.warning.assert_not_called()

    def test_literal_braces_with_spaces_preserved(self):
        """含空格的花括号原样保留"""
        out = render_prompt('{ "name": "x" }', {}, DECLARED)
        self.assertEqual(out, '{ "name": "x" }')

    def test_unclosed_brace_preserved(self):
        """未闭合花括号原样保留"""
        out = render_prompt('前 {content', {}, DECLARED)
        self.assertEqual(out, '前 {content')

    def test_single_closing_brace_preserved(self):
        """单个右花括号原样保留"""
        out = render_prompt('a } b', {}, DECLARED)
        self.assertEqual(out, 'a } b')

    def test_double_braces_restored_to_single(self):
        """`{{` / `}}` 还原为 `{` / `}`"""
        out = render_prompt('{{"title": "x"}}', {}, DECLARED)
        self.assertEqual(out, '{"title": "x"}')

    def test_escaped_braces_match_str_format(self):
        """用 note.polish 实模板断言：与 str.format 结果完全一致（D-27）"""
        variables = {'title_section': '原标题：开局退婚\n', 'content': '主角被退婚。'}
        expected = NOTE_POLISH_USER_PROMPT.format(**variables)
        actual = render_prompt(NOTE_POLISH_USER_PROMPT, variables, DECLARED)
        self.assertEqual(actual, expected)
        self.assertIn('{"title"', actual)

    def test_escaped_and_placeholder_mixed(self):
        """转义花括号与真实占位符混排时互不干扰"""
        out = render_prompt('{{json}} {content}', {'content': '正文'}, DECLARED)
        self.assertEqual(out, '{json} 正文')

    def test_none_template_returns_empty(self):
        """模板为 None 时返回空串"""
        self.assertEqual(render_prompt(None, {'content': 'x'}, DECLARED), '')

    def test_declared_as_plain_strings(self):
        """`declared` 支持普通字符串集合（非 PromptVariable）"""
        out = render_prompt('{content}', {'content': 'x'}, ('content',))
        self.assertEqual(out, 'x')
