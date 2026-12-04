"""
输出解析器

- `JSONResponseParser`：结构化输出 → dict（截断检测 + post_validate）
- `TextResponseParser`：Markdown / 正文 → str
"""
from .base import (  # noqa: F401
    BaseParser,
    JSONSyntaxError,
    ParseError,
    RepeatedParseError,
    TruncatedError,
    ValidationError,
    detect_truncated,
    strip_think,
)
from .json_parser import JSONResponseParser, extract_json_str  # noqa: F401
from .text_parser import TextResponseParser  # noqa: F401

__all__ = [
    'BaseParser',
    'JSONSyntaxError',
    'ParseError',
    'RepeatedParseError',
    'TruncatedError',
    'ValidationError',
    'detect_truncated',
    'strip_think',
    'JSONResponseParser',
    'TextResponseParser',
    'extract_json_str',
]
