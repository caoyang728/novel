"""
统一重试策略（tenacity）

- 区分**可重试**（超时 / 连接 / 429 / 5xx / 解析失败）与**不可重试**（401 / 403 / 404 / 400 / 422）
- 流式重试语义（D14）由 `LLMClient` 控制：仅未产出 chunk 前重试
- 错误反馈（P58 / D29）通过 `on_retry` 回调实现：`LLMClient` 在回调里追加错误提示消息
- 异步版本（`build_async_retry` / `call_with_retry_async`）与同步版共用同一套
  可重试判定与退避参数，仅执行器由 `Retrying` 换成 `AsyncRetrying`（plan 12.4）
"""
from typing import Any, Callable, Optional

from tenacity import (
    AsyncRetrying,
    Retrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

# 不可重试的 HTTP 状态码
NON_RETRYABLE_STATUS = {400, 401, 403, 404, 422}

# 依据异常类名兜底判定（避免强依赖各 SDK 的异常类型）
NON_RETRYABLE_EXCEPTION_NAMES = {
    'AuthenticationError',
    'PermissionDeniedError',
    'NotFoundError',
    'BadRequestError',
    'UnprocessableEntityError',
}
RETRYABLE_EXCEPTION_NAMES = {
    'RateLimitError',
    'APITimeoutError',
    'APIConnectionError',
    'InternalServerError',
    'ServiceUnavailableError',
    'ConnectTimeout',
    'ReadTimeout',
    'Timeout',
    'TimeoutException',
}


def _status_code(exc: BaseException) -> Optional[int]:
    """尽力从异常中取出 HTTP 状态码"""
    status = getattr(exc, 'status_code', None)
    if status is None:
        response = getattr(exc, 'response', None)
        status = getattr(response, 'status_code', None)
    return status


def is_retryable(exc: BaseException) -> bool:
    """异常是否可重试"""
    # 延迟导入避免循环依赖
    from agent.parsers.base import ParseError
    from agent.adapters.base import NonRetryableAdapterError, RetryableAdapterError

    if isinstance(exc, NonRetryableAdapterError):
        return False
    if isinstance(exc, RetryableAdapterError):
        return True
    # 解析失败需要重试（重新生成）
    if isinstance(exc, ParseError):
        return True

    if isinstance(exc, (TimeoutError, ConnectionError, ConnectionResetError, BrokenPipeError)):
        return True

    status = _status_code(exc)
    if status is not None:
        if status in NON_RETRYABLE_STATUS:
            return False
        return status == 429 or 500 <= status < 600

    name = type(exc).__name__
    if name in NON_RETRYABLE_EXCEPTION_NAMES:
        return False
    if name in RETRYABLE_EXCEPTION_NAMES:
        return True

    # 未知异常：保持与旧实现一致的"默认重试"行为，避免误判导致功能退化
    return True


def build_retry(max_retries: int = 3, base_wait: int = 2, max_wait: int = 30,
                on_retry: Optional[Callable[[int, Optional[BaseException]], None]] = None) -> Retrying:
    """构造 tenacity 重试器

    Args:
        max_retries: 最大尝试次数（含首次）
        base_wait: 退避基数（秒）
        max_wait: 退避上限（秒）
        on_retry: 每次失败后的回调 `(attempt_number, exception)`，用于注入错误反馈
    """

    def _before_sleep(retry_state) -> None:
        if on_retry is None:
            return
        exc = retry_state.outcome.exception() if retry_state.outcome else None
        on_retry(retry_state.attempt_number, exc)

    return Retrying(
        stop=stop_after_attempt(max(1, int(max_retries))),
        wait=wait_exponential(multiplier=1, min=base_wait, max=max_wait),
        retry=retry_if_exception(is_retryable),
        before_sleep=_before_sleep,
        reraise=True,
    )


def call_with_retry(fn: Callable, *args: Any, max_retries: int = 3, base_wait: int = 2,
                    max_wait: int = 30,
                    on_retry: Optional[Callable[[int, Optional[BaseException]], None]] = None,
                    **kwargs: Any) -> Any:
    """带重试地调用 `fn(*args, **kwargs)`；重试耗尽后抛出最后一次异常"""
    retrying = build_retry(max_retries=max_retries, base_wait=base_wait,
                           max_wait=max_wait, on_retry=on_retry)
    return retrying(fn, *args, **kwargs)


def build_async_retry(max_retries: int = 3, base_wait: int = 2, max_wait: int = 30,
                      on_retry: Optional[Callable[[int, Optional[BaseException]], None]] = None,
                      ) -> AsyncRetrying:
    """构造 tenacity 异步重试器（参数语义与 `build_retry` 完全一致）"""

    def _before_sleep(retry_state) -> None:
        if on_retry is None:
            return
        exc = retry_state.outcome.exception() if retry_state.outcome else None
        on_retry(retry_state.attempt_number, exc)

    return AsyncRetrying(
        stop=stop_after_attempt(max(1, int(max_retries))),
        wait=wait_exponential(multiplier=1, min=base_wait, max=max_wait),
        retry=retry_if_exception(is_retryable),
        before_sleep=_before_sleep,
        reraise=True,
    )


async def call_with_retry_async(fn: Callable, *args: Any, max_retries: int = 3,
                                base_wait: int = 2, max_wait: int = 30,
                                on_retry: Optional[Callable[[int, Optional[BaseException]], None]] = None,
                                **kwargs: Any) -> Any:
    """`call_with_retry` 的异步版本；重试耗尽后抛出最后一次异常"""
    retrying = build_async_retry(max_retries=max_retries, base_wait=base_wait,
                                 max_wait=max_wait, on_retry=on_retry)
    return await retrying(fn, *args, **kwargs)
