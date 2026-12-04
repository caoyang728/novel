"""解析器层单测：think 剥离、截断检测、JSON 提取与校验、文本解析"""
from django.test import SimpleTestCase

from agent.parsers import (
    JSONResponseParser,
    ParseError,
    TextResponseParser,
    TruncatedError,
    detect_truncated,
    extract_json_str,
    strip_think,
)


class StripThinkTest(SimpleTestCase):
    def test_plain_text_unchanged(self):
        self.assertEqual(strip_think('hello'), 'hello')

    def test_removes_think_block(self):
        self.assertEqual(strip_think('<think>reasoning</think>answer'), 'answer')

    def test_only_last_think_block_removed(self):
        self.assertEqual(strip_think('<think>a</think>mid<think>b</think>end'), 'end')

    def test_unclosed_think_is_dropped(self):
        self.assertEqual(strip_think('<think>only reasoning'), '')

    def test_empty(self):
        self.assertEqual(strip_think(''), '')


class DetectTruncatedTest(SimpleTestCase):
    def test_finish_reason_length(self):
        self.assertTrue(detect_truncated('{"a":1}', finish_reason='length'))

    def test_balanced_json(self):
        self.assertFalse(detect_truncated('{"a": [1, 2]}'))

    def test_unbalanced_braces(self):
        self.assertTrue(detect_truncated('{"a": 1'))

    def test_unbalanced_brackets(self):
        self.assertTrue(detect_truncated('{"a": [1, 2'))

    def test_open_string(self):
        self.assertTrue(detect_truncated('{"a": "unterminated'))

    def test_escaped_quote_not_counted(self):
        self.assertFalse(detect_truncated('{"a": "he said \\"hi\\""}'))

    def test_empty(self):
        self.assertFalse(detect_truncated(''))


class ExtractJsonStrTest(SimpleTestCase):
    def test_preferred_key(self):
        text = 'prefix {"patch_list": [{"a": 1}], "question": null} suffix'
        self.assertEqual(extract_json_str(text, ('patch_list',)),
                         '{"patch_list": [{"a": 1}], "question": null}')

    def test_first_object(self):
        self.assertEqual(extract_json_str('noise {"a": 1} tail'), '{"a": 1}')

    def test_array(self):
        self.assertEqual(extract_json_str('noise [1, 2] tail'), '[1, 2]')

    def test_top_level_array_of_objects(self):
        """顶层为对象数组时应截取整个数组，而不是首个对象到末个对象"""
        text = 'noise [{"a": 1}, {"b": 2}] tail'
        self.assertEqual(extract_json_str(text), '[{"a": 1}, {"b": 2}]')

    def test_object_with_nested_arrays(self):
        """顶层为对象、内部含数组时应取到对象闭合括号"""
        text = '{"a": [1, [2, 3]], "b": {"c": 4}} 说明文字'
        self.assertEqual(extract_json_str(text), '{"a": [1, [2, 3]], "b": {"c": 4}}')

    def test_brackets_inside_string_ignored(self):
        """字符串内的括号不参与配平"""
        text = '[{"a": "x ] y"}, {"b": "z"}]'
        self.assertEqual(extract_json_str(text), text)

    def test_strips_think_before_extract(self):
        self.assertEqual(extract_json_str('<think>x</think>{"a": 1}'), '{"a": 1}')

    def test_not_found(self):
        self.assertIsNone(extract_json_str('no json here'))


class JSONResponseParserTest(SimpleTestCase):
    def test_success_dict(self):
        parser = JSONResponseParser()
        self.assertEqual(parser.parse('{"a": 1}'), {'a': 1})

    def test_success_with_prefix_and_preferred_keys(self):
        parser = JSONResponseParser(preferred_keys=('patch_list',))
        data = parser.parse('说明：{"patch_list": [], "question": "q"}')
        self.assertEqual(data, {'patch_list': [], 'question': 'q'})

    def test_success_array(self):
        parser = JSONResponseParser()
        data = parser.parse('说明\n[{"a": 1}, {"b": 2}]\n结束')
        self.assertEqual(data, [{'a': 1}, {'b': 2}])

    def test_no_json_raises_parse_error(self):
        with self.assertRaises(ParseError):
            JSONResponseParser().parse('完全没有 JSON')

    def test_no_json_and_length_raises_truncated(self):
        with self.assertRaises(TruncatedError):
            JSONResponseParser().parse('完全没有 JSON', finish_reason='length')

    def test_malformed_balanced_raises_parse_error(self):
        with self.assertRaises(ParseError):
            JSONResponseParser().parse('{"a": }')

    def test_malformed_unbalanced_raises_truncated(self):
        with self.assertRaises(TruncatedError):
            JSONResponseParser().parse('{"a": [1, 2')

    def test_post_validate_pass(self):
        parser = JSONResponseParser(post_validate=lambda d: d.get('ok') is True)
        self.assertEqual(parser.parse('{"ok": true}'), {'ok': True})

    def test_post_validate_fail_raises_parse_error(self):
        parser = JSONResponseParser(post_validate=lambda d: False)
        with self.assertRaises(ParseError):
            parser.parse('{"ok": true}')

    def test_strips_think(self):
        self.assertEqual(JSONResponseParser().parse('<think>x</think>{"a": 1}'), {'a': 1})

    def test_result_type(self):
        self.assertEqual(JSONResponseParser.result_type, 'json')


class TextResponseParserTest(SimpleTestCase):
    def test_success(self):
        self.assertEqual(TextResponseParser().parse('  hello  '), 'hello')

    def test_empty_raises(self):
        with self.assertRaises(ParseError):
            TextResponseParser().parse('')

    def test_whitespace_only_raises(self):
        with self.assertRaises(ParseError):
            TextResponseParser().parse('   ')

    def test_unclosed_think_raises(self):
        with self.assertRaises(ParseError):
            TextResponseParser().parse('<think>only reasoning')

    def test_think_removed(self):
        self.assertEqual(TextResponseParser().parse('<think>x</think>正文'), '正文')

    def test_result_type(self):
        self.assertEqual(TextResponseParser.result_type, 'text')
