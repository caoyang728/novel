"""
JSON 输出解析器

职责：提取 JSON → 严格解析 → 业务结构校验（`post_validate` 回调）；
支持截断检测（`finish_reason == 'length'` 或括号 / 引号不配平）。
"""
import json
from typing import Any, Callable, Iterable, Optional

from loguru import logger

from .base import (
    BaseParser,
    JSONSyntaxError,
    TruncatedError,
    ValidationError,
    detect_truncated,
    strip_think,
)


def _slice_json(text: str, start: int) -> str:
    """从 start 处的开括号起，按括号配平截取完整的 JSON 文本

    仅统计同类括号（`{}` 或 `[]`）的嵌套深度，字符串内的括号不参与计数，
    因此顶层数组 `[{...}, {...}]` 与顶层对象 `{"a": [...]}` 都能正确截取。
    """
    opening = text[start]
    closing = '}' if opening == '{' else ']'
    depth = 0
    in_str = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if escape:
            escape = False
            continue
        if ch == '\\':
            escape = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if in_str:
            continue
        if ch == opening:
            depth += 1
        elif ch == closing:
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return text[start:].strip()


def extract_json_str(raw_content: str, preferred_keys: Iterable[str] = ()) -> Optional[str]:
    """从 LLM 输出中定位并提取 JSON 文本，找不到返回 None

    Args:
        raw_content: LLM 原始输出
        preferred_keys: 优先查找的顶层键（如 `patch_list`），命中则从这里开始截取
    """
    text = strip_think(raw_content or '')
    for key in preferred_keys:
        idx = text.find(f'{{"{key}"')
        if idx != -1:
            return _slice_json(text, idx)
    # 顶层可能是对象或数组，取最靠前的开括号，避免把顶层数组误当成对象截取
    starts = [i for i in (text.find('{'), text.find('[')) if i != -1]
    if not starts:
        return None
    return _slice_json(text, min(starts))


class JSONResponseParser(BaseParser):
    """JSON 解析器"""

    result_type = 'json'

    def __init__(self, preferred_keys: Iterable[str] = (),
                 post_validate: Optional[Callable[[Any], bool]] = None,
                 schema: Optional[dict] = None):
        self.preferred_keys = tuple(preferred_keys)
        self.post_validate = post_validate
        # 预留 JSON Schema 约束：与 post_validate 可共存（更严结构校验；默认 None 不启用）
        self.schema = schema

    @staticmethod
    def _matches_schema(data: Any, schema: Optional[dict]) -> bool:
        """按 JSON Schema 校验（预留接口，默认不启用）

        依赖 `jsonschema` 库；未安装时跳过校验，保留扩展位而不强制依赖。
        """
        if schema is None:
            return True
        try:
            from jsonschema import ValidationError as SchemaValidationError
            from jsonschema import validate

            try:
                validate(instance=data, schema=schema)
                return True
            except SchemaValidationError:
                return False
        except Exception:  # pragma: no cover - 未装 jsonschema 时跳过校验（预留位）
            logger.debug('[JSONResponseParser] jsonschema 未安装，跳过 schema 校验')
            return True

    def parse(self, raw_content: str, finish_reason: Optional[str] = None) -> Any:
        text = strip_think(raw_content or '')
        json_str = extract_json_str(text, self.preferred_keys)

        if json_str is None:
            if detect_truncated(text, finish_reason):
                raise TruncatedError('输出被截断（内容不完整）')
            logger.warning(f'[JSONResponseParser] 未找到 JSON，输出前 200 字: {text[:200]}')
            raise JSONSyntaxError('输出中未找到 JSON 内容')

        try:
            data = json.loads(json_str)
        except (json.JSONDecodeError, ValueError) as e:
            if detect_truncated(json_str, finish_reason):
                raise TruncatedError('输出被截断（内容不完整）') from e
            raise JSONSyntaxError(f'JSON 解析失败: {e}') from e

        if not self._matches_schema(data, self.schema):
            raise ValidationError('JSON 结构不符合 schema 约束')

        if self.post_validate is not None and not self.post_validate(data):
            raise ValidationError('JSON 结构校验未通过')

        return data
