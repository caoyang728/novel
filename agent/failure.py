"""LLM 失败归因分类层

职责：把「一次失败」的原始证据（异常对象 + `finish_reason` + 原始输出 + token 用量 +
生效 `max_tokens`）映射成一个稳定的**分类枚举值**，供落库与聚合使用。

设计要点：
- **纯 Python，不依赖 Django**，与 `agent/retry.py` 同级，可独立单测
- 分类时机在**异常产生处就近进行**（吃异常对象），不做事后字符串匹配
- 规则**单点维护**：新增供应商 SDK 异常只需在 `classify_exception` 判定表里补一行
- 唯一的例外是 `classify_error_message`：老表没有 `error_type` 列，历史数据只能从
  错误文本反推，供一次性回填命令使用，**不参与新数据的分类路径**
"""
import re
from typing import Optional

from agent.adapters.base import AdapterError
from agent.parsers import (
    ParseError,
    RepeatedParseError,
    TruncatedError,
    ValidationError,
)

#: 流式中断时的错误信息（与 `agent/llm_client.py::INTERRUPTED_MESSAGE` 同值）
#: 此处独立定义避免与 llm_client 形成循环依赖
INTERRUPTED_MESSAGE = '生成被中断'


class FailureType:
    """失败分类枚举（存库取值，勿随意改名）"""

    TRUNCATED = 'truncated'              # 输出被 token 上限截断
    JSON_PARSE = 'json_parse'            # 找不到 JSON / JSON 语法错误 / 三轮反复格式异常
    VALIDATE_FAILED = 'validate_failed'  # JSON 结构校验未通过（parser 内建 schema 校验；后续亦覆盖 post_validate）
    EMPTY_OUTPUT = 'empty_output'        # 模型空输出
    INTERRUPTED = 'interrupted'          # 用户中断 / SSE 超时中断
    TIMEOUT = 'timeout'
    RATE_LIMIT = 'rate_limit'
    CONNECTION = 'connection'
    SERVER_ERROR = 'server_error'
    AUTH = 'auth'
    BAD_REQUEST = 'bad_request'
    NOT_FOUND = 'not_found'
    UNKNOWN = 'unknown'


#: 全部合法取值（供校验 / 前端展示用）
ALL_FAILURE_TYPES = (
    FailureType.TRUNCATED,
    FailureType.JSON_PARSE,
    FailureType.VALIDATE_FAILED,
    FailureType.EMPTY_OUTPUT,
    FailureType.INTERRUPTED,
    FailureType.TIMEOUT,
    FailureType.RATE_LIMIT,
    FailureType.CONNECTION,
    FailureType.SERVER_ERROR,
    FailureType.AUTH,
    FailureType.BAD_REQUEST,
    FailureType.NOT_FOUND,
    FailureType.UNKNOWN,
)

#: HTTP 状态码 → 分类
_STATUS_CODE_MAP = {
    400: FailureType.BAD_REQUEST,
    401: FailureType.AUTH,
    403: FailureType.AUTH,
    404: FailureType.NOT_FOUND,
    422: FailureType.BAD_REQUEST,
    429: FailureType.RATE_LIMIT,
}

#: 异常类名兜底 → 分类（与 `agent/retry.py` 维护的名字集合保持一致）
_EXCEPTION_NAME_MAP = {
    'AuthenticationError': FailureType.AUTH,
    'PermissionDeniedError': FailureType.AUTH,
    'NotFoundError': FailureType.NOT_FOUND,
    'BadRequestError': FailureType.BAD_REQUEST,
    'UnprocessableEntityError': FailureType.BAD_REQUEST,
    'RateLimitError': FailureType.RATE_LIMIT,
    'APITimeoutError': FailureType.TIMEOUT,
    'APIConnectionError': FailureType.CONNECTION,
    'InternalServerError': FailureType.SERVER_ERROR,
    'ServiceUnavailableError': FailureType.SERVER_ERROR,
    'ConnectTimeout': FailureType.TIMEOUT,
    'ReadTimeout': FailureType.TIMEOUT,
    'Timeout': FailureType.TIMEOUT,
    'TimeoutException': FailureType.TIMEOUT,
    'TimeoutError': FailureType.TIMEOUT,
    'ConnectionError': FailureType.CONNECTION,
    'ConnectionResetError': FailureType.CONNECTION,
    'BrokenPipeError': FailureType.CONNECTION,
}


def _status_code(exc: BaseException) -> Optional[int]:
    """尽力从异常中取出 HTTP 状态码（与 `agent/retry.py::_status_code` 同逻辑）"""
    status = getattr(exc, 'status_code', None)
    if status is None:
        response = getattr(exc, 'response', None)
        status = getattr(response, 'status_code', None)
    return status


def classify_exception(exc: BaseException, *, finish_reason: Optional[str] = None,
                       raw_content: str = '', output_tokens: int = 0,
                       max_tokens: int = 0) -> str:
    """把异常归因成一个 `FailureType` 取值

    判定优先级（从上到下，先命中先返回，见方案 2.2 判定表）：

    | 序 | 条件 | 结果 |
    |----|------|------|
    | 1  | 消息等于 `生成被中断` | `interrupted` |
    | 2  | `TruncatedError` | `truncated` |
    | 3  | `ValidationError` | `validate_failed` |
    | 4  | `RepeatedParseError`（必须先于第 5 条） | `json_parse` |
    | 5  | `ParseError` 且 `raw_content` 为空 | `empty_output` |
    | 6  | `ParseError` 且（`finish_reason == 'length'` 或 `output_tokens >= max_tokens`） | `truncated` |
    | 7  | 其余 `ParseError` | `json_parse` |
    | 8  | `AdapterError.status_code` 映射 | 对应值 |
    | 9  | 非适配器异常且类名在兜底表内 | 对应值 |
    | 10 | `status_code`（含 `exc.response`）映射 | 对应值 |
    | 11 | 其余 | `unknown` |

    Args:
        exc: 捕获到的异常对象
        finish_reason: 上游返回的终止原因（可能为 None，OpenAI 兼容流式常不返回）
        raw_content: 模型原始输出（用于区分「空输出」与「格式错误」）
        output_tokens: 本次实际输出 token 数
        max_tokens: 本次**实际生效**的 `max_tokens`（0 表示未知）
    """
    # 1. 用户中断 / SSE 超时中断（不是系统问题）
    if str(exc) == INTERRUPTED_MESSAGE:
        return FailureType.INTERRUPTED

    # 2. 截断（含括号配平兜底）
    if isinstance(exc, TruncatedError):
        return FailureType.TRUNCATED

    # 3. 结构校验失败（本期唯一来源为 parser 的 schema 校验）
    if isinstance(exc, ValidationError):
        return FailureType.VALIDATE_FAILED

    # 4. 三轮全败：新建异常、不带 raw_content，必须先于「空输出」判定
    if isinstance(exc, RepeatedParseError):
        return FailureType.JSON_PARSE

    # 5~7. 其余解析异常
    if isinstance(exc, ParseError):
        if not raw_content:
            return FailureType.EMPTY_OUTPUT
        if finish_reason == 'length' or (max_tokens > 0 and output_tokens >= max_tokens):
            return FailureType.TRUNCATED
        return FailureType.JSON_PARSE

    # 8. 适配器异常：优先看 HTTP 状态码
    if isinstance(exc, AdapterError):
        status = _status_code(exc)
        if status is not None:
            mapped = _STATUS_CODE_MAP.get(status)
            if mapped:
                return mapped
            if 500 <= status < 600:
                return FailureType.SERVER_ERROR
        return _EXCEPTION_NAME_MAP.get(type(exc).__name__, FailureType.UNKNOWN)

    # 9. 非适配器异常：先按类名兜底（供应商 SDK 异常 / 标准库网络异常）
    mapped = _EXCEPTION_NAME_MAP.get(type(exc).__name__)
    if mapped:
        return mapped

    # 10. 再按状态码兜底（挂在 exc 或 exc.response 上）
    status = _status_code(exc)
    if status is not None:
        mapped = _STATUS_CODE_MAP.get(status)
        if mapped:
            return mapped
        if 500 <= status < 600:
            return FailureType.SERVER_ERROR

    # 11. 其余
    return FailureType.UNKNOWN


#: 错误消息特征词 → 分类（**仅供历史数据回填**，按声明顺序先命中先返回）
_MESSAGE_HINTS = (
    ('JSON 解析失败', FailureType.JSON_PARSE),
    ('JSON 结构校验未通过', FailureType.VALIDATE_FAILED),
    ('输出被截断', FailureType.TRUNCATED),
    ('生成被中断', FailureType.INTERRUPTED),
    ('peer closed', FailureType.CONNECTION),
    ('remote end closed', FailureType.CONNECTION),
    ('rate limit', FailureType.RATE_LIMIT),
    ('timed out', FailureType.TIMEOUT),
    ('timeout', FailureType.TIMEOUT),
)


def classify_error_message(message: str, *, finish_reason: str = '',
                           output_tokens: int = 0, max_tokens: int = 0) -> str:
    """按错误文本反推 `FailureType`（**历史数据回填专用**）

    新数据一律走 `classify_exception`（就近吃异常对象）；老表没有 `error_type` 列，
    只能从 `error_message` 反推，否则历史失败全落进 `unknown`，聚合页面形同虚设。

    判定顺序：
    1. 消息中直接出现枚举值字面量（按词边界匹配，如 `json_parse` / `truncated`）
    2. 消息命中 `_MESSAGE_HINTS` 中文 / 供应商特征词
    3. 消息为空且 `finish_reason == 'length'`（或输出撞满 `max_tokens`）→ `truncated`
    4. 其余 → `unknown`
    """
    text = str(message or '').strip()
    if not text:
        if finish_reason == 'length' or (max_tokens > 0 and output_tokens >= max_tokens):
            return FailureType.TRUNCATED
        return FailureType.UNKNOWN

    lowered = text.lower()
    for failure_type in ALL_FAILURE_TYPES:
        if re.search(rf'\b{re.escape(failure_type)}\b', lowered):
            return failure_type
    for hint, failure_type in _MESSAGE_HINTS:
        if hint.lower() in lowered:
            return failure_type
    return FailureType.UNKNOWN
