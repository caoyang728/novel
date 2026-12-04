"""
输出解析器基类

解析器负责把 LLM 原始输出转换为业务可用的结构：
    - `JSONResponseParser` → dict
    - `TextResponseParser` → str

统一约定：解析失败抛 `ParseError`（可重试），截断抛 `TruncatedError`（可重试）。
"""
from abc import ABC, abstractmethod
from typing import Any, Optional


class ParseError(ValueError):
    """解析失败（可重试）"""


class TruncatedError(ParseError):
    """输出被截断（内容不完整，可重试）"""


class JSONSyntaxError(ParseError):
    """JSON 提取 / 语法错误（未找到 JSON、JSON 语法非法）→ 失败归因为 json_parse"""


class ValidationError(ParseError):
    """JSON 结构校验未通过（parser 内建 schema 校验；后续亦覆盖 post_validate）

    命名注意：本期唯一来源是 `JSONResponseParser` 的 `post_validate` 回调，
    并非「业务质量校验」；接入 `post_validate` 后两者会同列。
    """


class RepeatedParseError(ParseError):
    """多轮修复后仍无法解析（`stream_structured` 三轮全败）

    该异常是**新建**的、不带原始输出，若与「模型空输出」共用 `ParseError`
    会在归因时被误判为 `empty_output`，故单独成类 → 归因 json_parse。
    """


def strip_think(text: str) -> str:
    """剥离 `<think>...</think>` 推理内容，仅保留正文"""
    if not text:
        return ''
    if '</think>' in text:
        return text[text.rfind('</think>') + len('</think>'):]
    if text.lstrip().startswith('<think>'):
        # 只有开标签、没有闭合：视为全部为思考内容
        return ''
    return text


def detect_truncated(text: str, finish_reason: Optional[str] = None) -> bool:
    """截断判定

    1. `finish_reason == 'length'`（上游 token 上限截断，最权威）
    2. 括号 / 引号配平检查（字符串状态机扫描，忽略转义）
    """
    if finish_reason == 'length':
        return True
    if not text:
        return False
    depth = 0
    in_str = False
    escape = False
    for ch in text:
        if escape:
            escape = False
            continue
        if ch == '\\':
            escape = True
            continue
        if ch == '"':
            in_str = not in_str
        elif not in_str:
            if ch in '{[':
                depth += 1
            elif ch in '}]':
                depth -= 1
    return in_str or depth != 0


class BaseParser(ABC):
    """解析器抽象基类"""

    #: 解析结果类型标识，写入 LLMResponse.type
    result_type = 'text'

    @abstractmethod
    def parse(self, raw_content: str, finish_reason: Optional[str] = None) -> Any:
        """解析原始输出

        Raises:
            TruncatedError: 输出被截断
            ParseError: 解析或校验失败
        """
