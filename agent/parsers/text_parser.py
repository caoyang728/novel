"""
纯文本输出解析器

职责：剥离 `<think>` 推理内容 → 去掉首尾空白 → 非空校验。
"""
from typing import Optional

from .base import BaseParser, ParseError, strip_think


class TextResponseParser(BaseParser):
    """文本解析器"""

    result_type = 'text'

    def parse(self, raw_content: str, finish_reason: Optional[str] = None) -> str:
        text = strip_think(raw_content or '').strip()
        if not text:
            raise ParseError('输出内容为空')
        return text
