"""失败归因分类层单测：`classify_exception` 全分支 + 优先级 + 历史文本回填"""
from django.test import SimpleTestCase

from agent.adapters.base import AdapterError, NonRetryableAdapterError, RetryableAdapterError
from agent.failure import (
    ALL_FAILURE_TYPES,
    INTERRUPTED_MESSAGE,
    FailureType,
    classify_error_message,
    classify_exception,
)
from agent.parsers import (
    JSONSyntaxError,
    ParseError,
    RepeatedParseError,
    TruncatedError,
    ValidationError,
)


class _NamedError(Exception):
    """用于按类名兜底的用例（模拟供应商 SDK 异常）"""


class FailureTypeTest(SimpleTestCase):
    def test_all_failure_types_are_unique_and_nonempty(self):
        self.assertEqual(len(ALL_FAILURE_TYPES), len(set(ALL_FAILURE_TYPES)))
        self.assertTrue(all(ALL_FAILURE_TYPES))


class ClassifyInterruptedTest(SimpleTestCase):
    def test_interrupted_message(self):
        exc = ParseError(INTERRUPTED_MESSAGE)
        self.assertEqual(classify_exception(exc), FailureType.INTERRUPTED)

    def test_interrupted_takes_precedence_over_truncated(self):
        exc = TruncatedError(INTERRUPTED_MESSAGE)
        self.assertEqual(classify_exception(exc), FailureType.INTERRUPTED)


class ClassifyParseErrorTest(SimpleTestCase):
    def test_truncated_error(self):
        self.assertEqual(
            classify_exception(TruncatedError('输出被截断')),
            FailureType.TRUNCATED,
        )

    def test_validation_error(self):
        self.assertEqual(
            classify_exception(ValidationError('JSON 结构校验未通过')),
            FailureType.VALIDATE_FAILED,
        )

    def test_validation_error_takes_precedence_over_empty_content(self):
        exc = ValidationError('JSON 结构校验未通过')
        self.assertEqual(
            classify_exception(exc, raw_content=''),
            FailureType.VALIDATE_FAILED,
        )

    def test_repeated_parse_error_is_json_parse(self):
        """三轮全败必须归 json_parse，不能被当成 empty_output（F20）"""
        exc = RepeatedParseError('AI 多次输出格式异常')
        self.assertEqual(classify_exception(exc), FailureType.JSON_PARSE)

    def test_repeated_parse_error_takes_precedence_over_empty_output(self):
        """该异常是新建的、不带 raw_content —— 前置判定必须生效"""
        exc = RepeatedParseError('AI 多次输出格式异常')
        self.assertEqual(
            classify_exception(exc, raw_content='', finish_reason=None),
            FailureType.JSON_PARSE,
        )

    def test_parse_error_with_empty_content_is_empty_output(self):
        exc = JSONSyntaxError('输出中未找到 JSON 内容')
        self.assertEqual(
            classify_exception(exc, raw_content=''),
            FailureType.EMPTY_OUTPUT,
        )

    def test_parse_error_with_finish_reason_length_is_truncated(self):
        exc = JSONSyntaxError('JSON 解析失败')
        self.assertEqual(
            classify_exception(exc, finish_reason='length', raw_content='{"a":'),
            FailureType.TRUNCATED,
        )

    def test_parse_error_with_output_tokens_hitting_max_tokens_is_truncated(self):
        """DeepSeek 等流式不返回 finish_reason，需靠第二判据识别截断（F10 / D-3）"""
        exc = JSONSyntaxError('JSON 解析失败')
        self.assertEqual(
            classify_exception(exc, raw_content='{"a":', output_tokens=8192, max_tokens=8192),
            FailureType.TRUNCATED,
        )

    def test_parse_error_with_output_tokens_below_max_tokens_is_json_parse(self):
        exc = JSONSyntaxError('JSON 解析失败')
        self.assertEqual(
            classify_exception(exc, raw_content='{"a":', output_tokens=100, max_tokens=8192),
            FailureType.JSON_PARSE,
        )

    def test_output_tokens_judgement_disabled_when_max_tokens_unknown(self):
        exc = JSONSyntaxError('JSON 解析失败')
        self.assertEqual(
            classify_exception(exc, raw_content='{"a":', output_tokens=100, max_tokens=0),
            FailureType.JSON_PARSE,
        )

    def test_other_parse_error_is_json_parse(self):
        exc = JSONSyntaxError('输出中未找到 JSON 内容')
        self.assertEqual(
            classify_exception(exc, raw_content='这里是文字不是 JSON'),
            FailureType.JSON_PARSE,
        )


class ClassifyAdapterErrorTest(SimpleTestCase):
    def test_status_401_is_auth(self):
        self.assertEqual(
            classify_exception(AdapterError('unauthorized', status_code=401)),
            FailureType.AUTH,
        )

    def test_status_403_is_auth(self):
        self.assertEqual(
            classify_exception(AdapterError('forbidden', status_code=403)),
            FailureType.AUTH,
        )

    def test_status_404_is_not_found(self):
        self.assertEqual(
            classify_exception(AdapterError('not found', status_code=404)),
            FailureType.NOT_FOUND,
        )

    def test_status_400_is_bad_request(self):
        self.assertEqual(
            classify_exception(AdapterError('bad request', status_code=400)),
            FailureType.BAD_REQUEST,
        )

    def test_status_422_is_bad_request(self):
        self.assertEqual(
            classify_exception(AdapterError('unprocessable', status_code=422)),
            FailureType.BAD_REQUEST,
        )

    def test_status_429_is_rate_limit(self):
        self.assertEqual(
            classify_exception(RetryableAdapterError('too many requests', status_code=429)),
            FailureType.RATE_LIMIT,
        )

    def test_status_503_is_server_error(self):
        self.assertEqual(
            classify_exception(RetryableAdapterError('unavailable', status_code=503)),
            FailureType.SERVER_ERROR,
        )

    def test_adapter_error_without_status_falls_back_to_unknown(self):
        self.assertEqual(
            classify_exception(NonRetryableAdapterError('no status')),
            FailureType.UNKNOWN,
        )

    def test_response_attribute_status_code(self):
        """状态码挂在 exc.response 上时也要能取到"""
        exc = AdapterError('boom')
        exc.response = type('Resp', (), {'status_code': 429})()
        self.assertEqual(classify_exception(exc), FailureType.RATE_LIMIT)


class ClassifyFallbackTest(SimpleTestCase):
    def test_timeout_by_class_name(self):
        self.assertEqual(classify_exception(TimeoutError()), FailureType.TIMEOUT)

    def test_connection_by_class_name(self):
        self.assertEqual(classify_exception(ConnectionResetError()), FailureType.CONNECTION)

    def test_rate_limit_by_class_name(self):
        rate_limit_error = type('RateLimitError', (Exception,), {})
        self.assertEqual(classify_exception(rate_limit_error('quota')), FailureType.RATE_LIMIT)

    def test_plain_exception_is_unknown(self):
        self.assertEqual(classify_exception(_NamedError('???')), FailureType.UNKNOWN)

    def test_status_code_on_plain_exception(self):
        exc = _NamedError('server down')
        exc.status_code = 500
        self.assertEqual(classify_exception(exc), FailureType.SERVER_ERROR)


class ClassifyErrorMessageTest(SimpleTestCase):
    """`classify_error_message`：历史数据（老表无 error_type）的文本回填"""

    def test_empty_message_is_unknown(self):
        self.assertEqual(classify_error_message(''), FailureType.UNKNOWN)
        self.assertEqual(classify_error_message(None), FailureType.UNKNOWN)

    def test_empty_message_with_length_finish_reason_is_truncated(self):
        self.assertEqual(
            classify_error_message('', finish_reason='length'),
            FailureType.TRUNCATED,
        )

    def test_empty_message_hitting_max_tokens_is_truncated(self):
        self.assertEqual(
            classify_error_message('', output_tokens=8192, max_tokens=8192),
            FailureType.TRUNCATED,
        )

    def test_enum_literal_in_message(self):
        """`[SEED] json_parse 演示数据` 这类消息直接含枚举字面量"""
        self.assertEqual(classify_error_message('[SEED] json_parse 演示数据'),
                         FailureType.JSON_PARSE)
        self.assertEqual(classify_error_message('[SEED] truncated 演示数据'),
                         FailureType.TRUNCATED)

    def test_short_enum_literal_needs_word_boundary(self):
        """`auth` 不能匹配到 `author`（词边界匹配）"""
        self.assertEqual(classify_error_message('Author lookup failed'),
                         FailureType.UNKNOWN)
        self.assertEqual(classify_error_message('auth failed'), FailureType.AUTH)

    def test_chinese_hints(self):
        self.assertEqual(
            classify_error_message("JSON 解析失败: Extra data: line 1 column 205"),
            FailureType.JSON_PARSE,
        )
        self.assertEqual(classify_error_message('JSON 结构校验未通过'),
                         FailureType.VALIDATE_FAILED)
        self.assertEqual(classify_error_message('输出被截断（内容不完整）'),
                         FailureType.TRUNCATED)
        self.assertEqual(classify_error_message('生成被中断'), FailureType.INTERRUPTED)

    def test_vendor_hints(self):
        self.assertEqual(
            classify_error_message(
                'peer closed connection without sending complete message body'),
            FailureType.CONNECTION,
        )
        self.assertEqual(classify_error_message('read timed out'), FailureType.TIMEOUT)

    def test_unrecognized_message_is_unknown(self):
        self.assertEqual(classify_error_message('something odd happened'),
                         FailureType.UNKNOWN)
