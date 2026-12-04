"""请求级追踪标识（trace_id）

用途：把「一次前端 HTTP 请求」内产生的所有记录串起来 ——
`ApiRequestLog`（请求日志）、`GenerationTask`（异步任务）、`TokenUsageLog`（每次 LLM 调用）
共享同一个 `trace_id`，从而支持「一次请求 = 一行 = N 次调用求和」的统计口径。

与调用级 `request_id` 的分工（见 `agent/llm_client.py`）：

- `request_id`：**一次 LLM 调用**的标识，覆盖该次调用内的「首轮 + repair + regen + 重试」；
- `trace_id`：**一次请求 / 一个任务**的标识，覆盖其下 N 次 LLM 调用。

本模块**不依赖 Django**，便于在 Celery / 纯脚本 / 单测中直接使用。

contextvar 承担「请求侧已设好、调用点无需显式透传」的兜底路径 —— 例如
`apps/project/base.py::log_token_usage` 这类签名固定的旧转发器，以及
`agent/llm.py` 里直接建 `TokenUsageLog` 的老路径。

注意：contextvar **不跨线程传播**。SSE 把内层生成器丢到工作线程执行时
（见 `agent/llm_sse.py` 的 `_can_offload_to_worker`），工作线程读不到主线程设的值，
故 `LLMClient` 还会在构造时把 trace_id 固化到**实例属性**上（实例随调用链传递）。
"""
import contextvars
import re
import uuid

#: 允许的字符集与长度：与 `TokenUsageLog.trace_id` / `ApiRequestLog.trace_id`
#: 的 `max_length=36` 对齐（前端 `crypto.randomUUID()` 去横线后是 32 位 hex）。
_VALID_TRACE_ID = re.compile(r'^[A-Za-z0-9_-]{8,36}$')

_TRACE_ID: contextvars.ContextVar = contextvars.ContextVar('trace_id', default='')


def new_trace_id() -> str:
    """生成一个新的 trace_id（32 位 hex，无横线，便于放进 URL / 日志）"""
    return uuid.uuid4().hex


def normalize_trace_id(raw) -> str:
    """校验外部传入的 trace_id，非法返回空串（由调用方兜底生成）

    前端回传的 `X-Trace-Id` 属于**外部输入**，必须在此收口：超长会撑爆
    `max_length=36` 的字段，非法字符会污染后续的日志查询与聚合。
    """
    value = str(raw or '').strip()
    if not value:
        return ''
    if not _VALID_TRACE_ID.match(value):
        return ''
    return value


def set_trace_id(value) -> None:
    """设置当前上下文（请求 / 任务）的 trace_id；传空 / 非法值表示清除"""
    _TRACE_ID.set(normalize_trace_id(value))


def get_trace_id() -> str:
    """读取当前上下文的 trace_id，未设置返回空串"""
    return _TRACE_ID.get()
