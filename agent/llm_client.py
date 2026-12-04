"""
统一 LLM 客户端（封装层核心）

对外契约（见 LLM_REFACTOR_PLAN.md 2.2 / 2.3）：

    client = get_llm_client(user=user, scene="outline_build", project=project)
    resp = client.invoke(messages, response_format=ResponseFormat.JSON,
                         preferred_keys=("patch_list",), post_validate=validate_patch_data)
    for item in client.stream(messages, response_format=ResponseFormat.TEXT):
        ...

必守约束：
- token 每次调用都记录（无论成败），失败记录 `is_success=False` + `error_message`（D4）
- 计费使用**实际命中**的 `LLMConfig`（D15 / P35）
- 保留独立 `task_type`，默认取 `scene`（D17）
- 通用 JSON 修复 / 降温度重生成子调用同样记 token（`task_type` 加后缀）
- 流式：未产出 chunk 前可重试、产出后不重试（D14）；用 try/finally 保证中断也记录（P4）
- 异步：`ainvoke` 与同步 `invoke` 契约一致；token 记录通过 `sync_to_async` 桥接回
  Django 的同步执行线程（plan 12.4 并发批量调用）
"""
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Generator, Iterable, List, Optional
from uuid import uuid4

from asgiref.sync import sync_to_async
from loguru import logger

from agent.adapters import (
    OUTPUT_CAP_JSON_SCHEMA,
    OUTPUT_CAP_NONE,
    BaseAdapter,
    _cap_rank,
    get_adapter,
    output_capability,
)
from agent.config import (
    ResolvedConfig,
    parse_output_limit_from_error,
    remember_model_cap,
    resolve_config,
)
from agent.failure import classify_exception
from agent.parsers import (
    JSONResponseParser,
    ParseError,
    RepeatedParseError,
    TextResponseParser,
    TruncatedError,
)
from agent.retry import call_with_retry, call_with_retry_async
from agent.thinking import thinking_kwargs
from agent.trace import get_trace_id

#: 流式中断时的错误信息
INTERRUPTED_MESSAGE = '生成被中断'


def _interrupted_error() -> RuntimeError:
    """中断出口用的占位异常（`classify_exception` 按消息文本归为 `interrupted`）"""
    return RuntimeError(INTERRUPTED_MESSAGE)


def _mark_final_failure(log_id: Optional[int]) -> None:
    """把某条用量记录标记为「该 request 的最终失败」

    只在**最终失败**出口调用（重试耗尽 / 流式已产出后出错 / 三轮全败 / 中断）。
    `is_final_failure` 是幂等布尔赋值，重复执行无副作用（不改 `retry.py` 契约）。
    """
    if not log_id:
        return
    try:
        from apps.llm.models import TokenUsageLog
        TokenUsageLog.objects.filter(id=log_id).update(is_final_failure=True)
    except Exception as e:  # pragma: no cover - 标记失败不应影响主流程
        logger.debug(f'[_mark_final_failure] 标记最终失败失败: {e}')


class ResponseFormat:
    """响应格式"""

    JSON = 'json'
    TEXT = 'text'


#: 子调用任务类型后缀
REPAIR_TASK_SUFFIX = '_repair'
REGEN_TASK_SUFFIX = '_retry'

#: 通用 JSON 修复提示词（框架内建，替代各 app 的领域专用修复 prompt）
JSON_REPAIR_PROMPT = """\
你是 JSON 格式修复专家。以下 JSON 存在语法错误，请修复为合法 JSON 后只输出修复结果。

解析错误：
{error}

原始内容：
---
{raw_content}
---

规则：
1. 只修复 JSON 语法（未转义引号、多余逗号、缺少括号等），不改业务内容
2. 只输出修复后的纯 JSON，不要输出任何解释或 Markdown 标记"""


@dataclass
class LLMResponse:
    """统一返回格式

    type:
        - "chunk"  → 流式片段，`data` 为文本片段
        - "status" → 进度提示，`data` 为提示文本
        - "json"   → 解析后的 dict
        - "text"   → 解析后的 str
    """

    type: str
    data: Any = None
    raw_content: str = ''
    usage: Optional[Dict[str, int]] = None
    model: Optional[str] = None
    finish_reason: Optional[str] = None
    response_metadata: Dict[str, Any] = field(default_factory=dict)


def _stream_collect(adapter: BaseAdapter, messages: List[Any],
                    state: Dict[str, Any], **kwargs) -> Generator[LLMResponse, None, None]:
    """流式调用子任务，逐块 yield `chunk`，并把完整文本 / usage / model 累积进 `state`

    专门给 repair / regen 子调用使用：子调用**必须推流**，否则前端在子调用期间
    收不到任何事件，表现为「只看到一条 status 提示后长时间静默」，直到 SSE 超时
    （见 `sse_response` 的超时语义：超时只在下一个事件产出时才被检测到）。

    `state` 初始键：`raw` / `usage` / `model` / `finish_reason`，
    流结束后调用方直接读取即可。`**kwargs` 用于透传响应格式约束（如 json_object）给底层。
    """
    parts: List[str] = []
    for item in adapter.stream(list(messages), **kwargs):
        piece = item.get('content') or ''
        if item.get('usage'):
            state['usage'] = item['usage']
        if item.get('model'):
            state['model'] = item['model']
        if item.get('finish_reason'):
            state['finish_reason'] = item['finish_reason']
        # 推理增量同样推流（推理模型思考阶段只有 reasoning，没有 content）
        if item.get('reasoning'):
            yield LLMResponse(type='chunk', data=item['reasoning'], raw_content=state['raw'], model=state['model'])
        if piece:
            parts.append(piece)
            state['raw'] = ''.join(parts)
            yield LLMResponse(type='chunk', data=piece, raw_content=state['raw'], model=state['model'])


# ==================== token 记录 ====================


def _extract_usage(usage: Optional[Dict[str, int]]):
    """把 `usage_metadata` 拆成 (input, output, cache_hit, cache_miss)"""
    if not usage:
        return 0, 0, 0, 0
    input_tokens = usage.get('input_tokens', 0) or 0
    output_tokens = usage.get('output_tokens', 0) or 0
    details = usage.get('input_token_details')
    cache_hit = 0
    if isinstance(details, dict):
        cache_hit = details.get('cached_tokens', 0) or details.get('cache_read', 0) or 0
    cache_miss = max(0, input_tokens - cache_hit)
    return input_tokens, output_tokens, cache_hit, cache_miss


def log_usage_record(*, task_type: str, usage: Optional[Dict[str, int]] = None,
                     model_name: str = '', user=None, project=None, llm_config=None,
                     is_success: bool = True, error_message: str = '',
                     input_tokens: int = 0, output_tokens: int = 0,
                     error_type: str = '', finish_reason: str = '',
                     max_tokens: int = 0, attempt: int = 1,
                     request_id: str = '', is_final_failure: bool = False,
                     trace_id: str = '') -> Optional[int]:
    """写入 `TokenUsageLog`，返回新建记录 id（失败返回 `None`）

    - 有 usage 时按精确值记录（含缓存命中 / 未命中）
    - 无 usage 且传入 input/output 时按手动值记录
    - 无任何 token 且调用失败时，仍写一条失败记录（便于排查，token 记 0）

    新增的 6 个失败归因参数**全部带默认值**：`apps/project/base.py::log_token_usage`
    是以位置/关键字转发的公共 API，无默认值会让该转发器崩（见方案 2.4 第 8 行）。

    `trace_id` 同样带默认值：未显式传入时**回落到当前上下文的 trace_id**
    （`agent/trace.py`）。这样签名固定的旧转发器（`apps/project/base.py::log_token_usage`、
    `agent/llm.py::log_token_usage`）无需改动即可带上请求级标识。
    """
    from apps.llm.models import TokenUsageLog
    from apps.user.models import LLMConfig as UserLLMBaseConfig

    in_tokens, out_tokens, cache_hit, cache_miss = _extract_usage(usage)
    if usage:
        input_tokens, output_tokens = in_tokens, out_tokens
    elif input_tokens or output_tokens:
        cache_hit = 0
        cache_miss = input_tokens
    else:
        cache_hit = 0
        cache_miss = 0

    # 计费：优先使用实际命中的 LLMConfig（D15 / P35）
    config_for_cost = llm_config
    if config_for_cost is None and user is not None:
        try:
            config_for_cost = UserLLMBaseConfig.objects.filter(
                user=user, is_default=True, is_active=True
            ).first()
        except Exception as e:
            logger.debug(f'[log_usage_record] 查询默认 LLMConfig 失败: {e}')

    cost = 0
    if config_for_cost:
        input_price = getattr(config_for_cost, 'input_price', 0) or 0
        output_price = getattr(config_for_cost, 'output_price', 0) or 0
        cache_hit_price = getattr(config_for_cost, 'cache_hit_price', 0) or 0
        if input_price > 0 or output_price > 0 or cache_hit_price > 0:
            cost = (
                cache_miss * input_price
                + cache_hit * cache_hit_price
                + output_tokens * output_price
            ) / 1_000_000
            cost = round(cost, 4)

    try:
        record = TokenUsageLog.objects.create(
            user=user,
            project=project,
            llm_config=config_for_cost,
            task_type=task_type,
            model_name=(getattr(config_for_cost, 'model_name', '') or model_name or ''),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=input_tokens + output_tokens,
            input_cache_hit_tokens=cache_hit,
            input_cache_miss_tokens=cache_miss,
            cost=cost,
            is_success=is_success,
            error_message=(error_message or '')[:500],
            error_type=(error_type or '')[:32],
            finish_reason=(finish_reason or '')[:32],
            max_tokens=max_tokens or 0,
            attempt=attempt or 1,
            request_id=(request_id or '')[:36],
            trace_id=(trace_id or get_trace_id() or '')[:36],
            is_final_failure=is_final_failure,
        )
        return record.id
    except Exception as e:
        logger.error(f'记录Token使用失败: {e}', exc_info=True)
        return None


# ==================== LLMClient ====================


class LLMClient:
    """统一 LLM 客户端"""

    def __init__(self, adapter: BaseAdapter, parser=None, config: Optional[ResolvedConfig] = None,
                 user=None, project=None, scene: Optional[str] = None,
                 task_type: Optional[str] = None, log_usage: bool = True,
                 response_format: str = ResponseFormat.TEXT,
                 preferred_keys: Iterable[str] = (), post_validate=None,
                 timeout: Optional[int] = None, model: str = '',
                 json_schema: Optional[dict] = None,
                 thinking: Optional[str] = None,
                 trace_id: Optional[str] = None):
        self.adapter = adapter
        self.parser = parser
        self.config = config or ResolvedConfig()
        self.user = user
        self.project = project
        self.scene = scene
        self.task_type = task_type
        self.log_usage = log_usage
        self.response_format = response_format
        self.preferred_keys = tuple(preferred_keys)
        self.post_validate = post_validate
        self.timeout = timeout or self.config.timeout
        self.model = model or self.config.model
        # JSON Schema 约束：由调用方（各 app）在构造时显式传入，无隐式回退
        self.json_schema = json_schema
        # 思考档位（`none` / `low` / `medium` / `high`）；None 表示不注入（保持供应商默认）
        # 构造入参优先，未传则回落到 config（与 `model` 同一口径）
        self.thinking = thinking if thinking is not None else self.config.thinking
        # 请求级追踪标识（`agent/trace.py`）：显式传入优先，未传则取当前上下文。
        # **固化到实例属性**而非每次读 contextvar —— SSE 会把内层生成器丢到工作线程执行
        # （`agent/llm_sse.py::_can_offload_to_worker`），contextvar 不跨线程传播，实例属性会。
        self.trace_id = trace_id or get_trace_id()
        # 保留构造适配器的参数，供"降温度重生成"重建适配器
        self._params: Dict[str, Any] = dict(self.config.params)

    # ---------- 内部工具 ----------

    @property
    def task_name(self) -> str:
        """token 记录用的任务类型（默认取 scene，D17）"""
        return self.task_type or self.scene or 'default'

    @property
    def runnable(self):
        """底层 LangChain 模型，供 chain 风格调用组合 `prompt | client.runnable`（D13）"""
        return self.adapter.llm

    def _get_parser(self, response_format: Optional[str] = None):
        if self.parser is not None and response_format is None:
            return self.parser
        fmt = response_format or self.response_format
        if fmt == ResponseFormat.JSON:
            return JSONResponseParser(
                preferred_keys=self.preferred_keys,
                post_validate=self.post_validate,
            )
        return TextResponseParser()

    def _apply_output_constraint(self, response_format: Optional[str],
                                 kwargs: Dict[str, Any],
                                 schema: Optional[dict] = None) -> Dict[str, Any]:
        """统一翻译「响应约束 → provider 参数」，收口到一处

        仅在本响应要求 JSON 且 provider 能力足够时注入；text / 能力不足（anthropic）
        原样返回（降级到纯提示词 + parse 兜底，而非兼容旧代码）。

        - 能力 ≥ `json_object`：注入 `response_format={"type":"json_object"}`
          （OpenAI 兼容端点经 langchain 透传进请求 body 顶层）
        - 能力 = `json_schema` 且显式传了 `schema`（调用时经 `get_llm_client(json_schema=...)`
          由各 app 传入）：
          走 `{"type":"json_schema","json_schema":schema}`，在语法层强约束输出结构
          （如 `patch_list` 元素必须是对象，模型无法生成裸字符串）
        """
        if response_format != ResponseFormat.JSON:
            return kwargs
        if schema is None:
            schema = getattr(self, 'json_schema', None)
        cap = output_capability(self.config.provider)
        if cap == OUTPUT_CAP_NONE:
            return kwargs
        if schema is not None and _cap_rank(cap) >= _cap_rank(OUTPUT_CAP_JSON_SCHEMA):
            return {**kwargs, 'response_format': {'type': 'json_schema', 'json_schema': schema}}
        return {**kwargs, 'response_format': {'type': 'json_object'}}

    def _apply_thinking(self, kwargs: Dict[str, Any],
                        thinking: Optional[str] = None) -> Dict[str, Any]:
        """统一翻译「思考档位 → provider 参数」，与格式约束同一收口处

        档位由 `get_llm_client(thinking=...)`（或场景默认 `default_thinking`）给出，
        翻译规则见 `agent/thinking.py`。不支持的组合返回原 kwargs（静默跳过）。

        调用方已显式传入 `extra_body` 时**按键合并**（调用方优先），不整体覆盖。
        """
        level = self.thinking if thinking is None else thinking
        if not level:
            return kwargs
        extra = thinking_kwargs(self.config.provider, self.config.model or self.model, level)
        body = extra.get('extra_body')
        if not body:
            return kwargs
        merged = dict(kwargs)
        existing = merged.get('extra_body')
        merged['extra_body'] = {**body, **existing} if isinstance(existing, dict) else body
        return merged

    def _constraint_kwargs(self, response_format: Optional[str],
                           kwargs: Dict[str, Any],
                           schema: Optional[dict] = None) -> Dict[str, Any]:
        """入口统一包装：以「实际生效的响应格式」应用约束注入（格式化默认可来自场景）

        同时收口**思考档位**注入 —— 六条入口（invoke / ainvoke / stream /
        invoke_chain / stream_chain / stream_structured）全部经此处，故只需一处。
        """
        constrained = self._apply_output_constraint(
            response_format or self.response_format, kwargs, schema=schema)
        return self._apply_thinking(constrained)

    def _billing_config(self):
        if getattr(self.config, 'llm_config', None) is not None:
            return self.config.llm_config
        return None

    def _log_token_usage(self, usage: Optional[Dict[str, int]], model: str = '',
                         is_success: bool = True, error: Optional[BaseException] = None,
                         task_type: Optional[str] = None,
                         finish_reason: Optional[str] = None, raw_content: str = '',
                         attempt: int = 1, request_id: str = '',
                         is_final_failure: bool = False) -> Optional[int]:
        """记一条用量记录，返回记录 id（供最终失败标记用）

        `error` 传**异常对象**而非字符串：分类在异常产生处就近进行，
        由 `classify_exception` 统一归因，避免事后字符串匹配（见方案 2.2）。
        `max_tokens` / `finish_reason` / `output_tokens` 为分类所需的证据快照。
        """
        if not self.log_usage:
            return None
        error_type = ''
        if error is not None:
            _, out_tokens, _, _ = _extract_usage(usage)
            error_type = classify_exception(
                error,
                finish_reason=finish_reason,
                raw_content=raw_content,
                output_tokens=out_tokens,
                max_tokens=self.config.max_tokens or 0,
            )
        return log_usage_record(
            task_type=task_type or self.task_name,
            usage=usage,
            model_name=model or self.model,
            user=self.user,
            project=self.project,
            llm_config=self._billing_config(),
            is_success=is_success,
            error_message=(str(error) if error is not None else ''),
            error_type=error_type,
            finish_reason=finish_reason or '',
            max_tokens=self.config.max_tokens or 0,
            attempt=attempt,
            request_id=request_id,
            trace_id=self.trace_id,
            is_final_failure=is_final_failure,
        )

    def _with_error_feedback(self, messages: List[Any], error: str) -> List[Any]:
        """把上一轮错误反馈注入消息，供重试时纠正输出（P58 / D29）"""
        msgs = list(messages)
        if not error:
            return msgs
        hint = (
            f'[系统提醒] 你上一次的输出无法被解析（原因：{error}）。'
            f'本次务必严格只输出合法 JSON：字段完整、字符串内部的引号必须转义、'
            f'不要输出 JSON 以外的任何文字。'
        )
        try:
            from langchain_core.messages import HumanMessage
            msgs.append(HumanMessage(content=hint))
        except Exception:  # pragma: no cover - 极端环境下兜底
            msgs.append({'role': 'user', 'content': hint})
        return msgs

    def _retry_params(self):
        from django.conf import settings
        max_retries = int(getattr(settings, 'LLM_RETRY', 3) or 3)
        base_wait = int(getattr(settings, 'LLM_RETRY_INTERVAL', 2) or 2)
        return max(1, max_retries), max(1, base_wait)

    def _build_adapter(self, temperature: Optional[float] = None) -> BaseAdapter:
        """用相同参数重建适配器（可覆盖 temperature），用于降温度重生成"""
        params = dict(self._params)
        if temperature is not None:
            params['temperature'] = temperature
        return get_adapter(self.config.provider, **params)

    #: 单次调用内因「输出上限超限」自适应下调的最大次数
    MAX_ADAPTIVE_CLIP_ROUNDS = 2

    def _shrink_max_tokens_on_limit_error(self, exc: Optional[BaseException]) -> bool:
        """从厂商「输出上限超限」报错中学习真实上限并下调 `max_tokens`

        返回 `True` 表示已成功下调（调用方应立即重试一次）。

        厂商在报错里直接给出真实上限（如 `supports at most 131072 completion
        tokens`），因此这是**被动学习**而非猜测，对任意未知模型都适用；
        学到后记入进程内缓存，后续 `resolve_config` 会据此主动裁剪。
        """
        limit = parse_output_limit_from_error(str(exc) if exc else '')
        if not limit:
            return False
        current = self._params.get('max_tokens')
        if current and current <= limit:
            return False
        self._params['max_tokens'] = limit
        self.config.params['max_tokens'] = limit
        # chain 风格（`prompt | client.runnable`）已把底层 llm 绑定进 chain，
        # 重建适配器不会影响它，必须**就地**下调已绑定的 llm
        bound_llm = getattr(self.adapter, 'llm', None)
        if bound_llm is not None and getattr(bound_llm, 'max_tokens', None) is not None:
            try:
                bound_llm.max_tokens = limit
            except Exception as e:  # pragma: no cover - 个别实现可能不可变
                logger.debug(f'[LLMClient] 就地下调 llm.max_tokens 失败（chain 风格将退回重建适配器）: {e}')
        self.adapter = self._build_adapter()
        remember_model_cap(self.model, limit)
        logger.warning(
            f'[LLMClient] 模型 {self.model} 输出上限为 {limit}（厂商报错告知），'
            f'max_tokens 已由 {current} 下调并重试'
        )
        return True

    # ---------- 非流式 ----------

    def invoke(self, messages: List[Any], response_format: Optional[str] = None,
               **kwargs) -> LLMResponse:
        """非流式调用：调用 → 记 token → 解析（失败按策略重试）"""
        parser = self._get_parser(response_format)
        max_retries, base_wait = self._retry_params()
        request_id = uuid4().hex
        state = {'error': '', 'attempt': 0, 'last_log_id': None}
        call_kwargs = self._constraint_kwargs(response_format, kwargs)

        def _on_retry(attempt_number, exc):
            state['error'] = str(exc) if exc else ''
            logger.warning(f'[LLMClient.invoke] 第 {attempt_number} 次尝试失败: {state["error"]}')

        def _run() -> LLMResponse:
            # attempt 在 _run 入口自增（不能在 _on_retry 里加：它只在该次尝试失败后才被调用）
            state['attempt'] += 1
            msgs = self._with_error_feedback(messages, state['error'])
            try:
                result = self.adapter.invoke(msgs, **call_kwargs)
            except Exception as e:
                # 调用级失败（401 / 超时 / 限流…）无 usage，也要落一条 token=0 的记录（D4）
                state['last_log_id'] = self._log_token_usage(
                    None, self.model, is_success=False, error=e,
                    attempt=state['attempt'], request_id=request_id,
                )
                raise
            usage = result.get('usage')
            model = result.get('model') or self.model
            finish_reason = result.get('finish_reason')
            content = result.get('content') or ''
            try:
                data = parser.parse(content, finish_reason)
            except Exception as e:
                state['last_log_id'] = self._log_token_usage(
                    usage, model, is_success=False, error=e,
                    finish_reason=finish_reason, raw_content=content,
                    attempt=state['attempt'], request_id=request_id,
                )
                raise
            state['last_log_id'] = self._log_token_usage(
                usage, model, is_success=True, finish_reason=finish_reason,
                attempt=state['attempt'], request_id=request_id,
            )
            return LLMResponse(
                type=parser.result_type,
                data=data,
                raw_content=content,
                usage=usage,
                model=model,
                finish_reason=finish_reason,
                response_metadata=result.get('response_metadata') or {},
            )

        rounds = 0
        while True:
            try:
                return call_with_retry(_run, max_retries=max_retries, base_wait=base_wait,
                                       on_retry=_on_retry)
            except Exception as e:
                # 厂商告知输出上限超限 → 下调后重试（400 不可重试，故在重试器外兜住）
                if (rounds < self.MAX_ADAPTIVE_CLIP_ROUNDS
                        and self._shrink_max_tokens_on_limit_error(e)):
                    rounds += 1
                    continue
                # 重试耗尽 → 最后一次尝试即该 request 的最终失败
                _mark_final_failure(state['last_log_id'])
                raise

    # ---------- 非流式（异步，plan 12.4） ----------

    async def ainvoke(self, messages: List[Any], response_format: Optional[str] = None,
                      **kwargs) -> LLMResponse:
        """非流式异步调用：契约与 `invoke` 完全一致

        用于并发批量调用（如提示词优化的「多样本 × 多评审」），
        重试语义与错误反馈注入沿用 `invoke`，仅执行器换成 `AsyncRetrying`。

        注意：token 记录是同步 ORM 写，这里通过 `sync_to_async` 桥接到 Django 的
        同步执行线程，避免在事件循环内直接访问 ORM（会触发 `SynchronousOnlyOperation`）。
        """
        parser = self._get_parser(response_format)
        max_retries, base_wait = self._retry_params()
        # request_id 必须在进入异步前生成：写库经 sync_to_async 桥回同步线程
        request_id = uuid4().hex
        state = {'error': '', 'attempt': 0, 'last_log_id': None}
        call_kwargs = self._constraint_kwargs(response_format, kwargs)
        log_usage = sync_to_async(self._log_token_usage, thread_sensitive=True)
        mark_final = sync_to_async(_mark_final_failure, thread_sensitive=True)

        def _on_retry(attempt_number, exc):
            state['error'] = str(exc) if exc else ''
            logger.warning(f'[LLMClient.ainvoke] 第 {attempt_number} 次尝试失败: {state["error"]}')

        async def _run() -> LLMResponse:
            state['attempt'] += 1
            msgs = self._with_error_feedback(messages, state['error'])
            try:
                result = await self.adapter.ainvoke(msgs, **call_kwargs)
            except Exception as e:
                # 调用级失败无 usage，也要落一条 token=0 的记录（D4）
                state['last_log_id'] = await log_usage(
                    None, self.model, is_success=False, error=e,
                    attempt=state['attempt'], request_id=request_id,
                )
                raise
            usage = result.get('usage')
            model = result.get('model') or self.model
            finish_reason = result.get('finish_reason')
            content = result.get('content') or ''
            try:
                data = parser.parse(content, finish_reason)
            except Exception as e:
                state['last_log_id'] = await log_usage(
                    usage, model, is_success=False, error=e,
                    finish_reason=finish_reason, raw_content=content,
                    attempt=state['attempt'], request_id=request_id,
                )
                raise
            state['last_log_id'] = await log_usage(
                usage, model, is_success=True, finish_reason=finish_reason,
                attempt=state['attempt'], request_id=request_id,
            )
            return LLMResponse(
                type=parser.result_type,
                data=data,
                raw_content=content,
                usage=usage,
                model=model,
                finish_reason=finish_reason,
                response_metadata=result.get('response_metadata') or {},
            )

        rounds = 0
        while True:
            try:
                return await call_with_retry_async(
                    _run, max_retries=max_retries, base_wait=base_wait, on_retry=_on_retry,
                )
            except Exception as e:
                # 厂商告知输出上限超限 → 下调后重试（400 不可重试，故在重试器外兜住）
                if (rounds < self.MAX_ADAPTIVE_CLIP_ROUNDS
                        and self._shrink_max_tokens_on_limit_error(e)):
                    rounds += 1
                    continue
                await mark_final(state['last_log_id'])
                raise

    # ---------- 流式 ----------

    def stream(self, messages: List[Any], response_format: Optional[str] = None,
               **kwargs) -> Generator[LLMResponse, None, None]:
        """流式调用

        - 逐块 yield `LLMResponse(type="chunk")`
        - 流结束后解析，成功 yield `LLMResponse(type="json"|"text")`
        - D14：仅"未产出任何 chunk 前"可重试；产出后出错直接抛异常
        - P4：`try/finally` 保证生成器被中断也记录 token
        """
        parser = self._get_parser(response_format)
        max_retries, base_wait = self._retry_params()
        request_id = uuid4().hex
        call_kwargs = self._constraint_kwargs(response_format, kwargs)
        last_error = ''
        attempt = 0

        while attempt < max_retries:
            attempt += 1
            msgs = self._with_error_feedback(messages, last_error)
            usage: Optional[Dict[str, int]] = None
            model = self.model
            finish_reason: Optional[str] = None
            parts: List[str] = []
            produced = False
            logged = False

            try:
                try:
                    for item in self.adapter.stream(msgs, **call_kwargs):
                        piece = item.get('content') or ''
                        if item.get('usage'):
                            usage = item['usage']
                        if item.get('model'):
                            model = item['model']
                        if item.get('finish_reason'):
                            finish_reason = item['finish_reason']
                        # 推理增量推给前端；不置 produced，思考阶段出错仍可按原语义重试
                        if item.get('reasoning'):
                            yield LLMResponse(
                                type='chunk',
                                data=item['reasoning'],
                                raw_content=''.join(parts),
                                model=model,
                            )
                        if piece:
                            produced = True
                            parts.append(piece)
                            yield LLMResponse(
                                type='chunk',
                                data=piece,
                                raw_content=''.join(parts),
                                model=model,
                            )
                    # 流正常结束 → 解析
                    content = ''.join(parts)
                    data = parser.parse(content, finish_reason)
                except Exception as e:
                    if produced:
                        # 已产出 chunk：不再重试，避免重复内容
                        self._log_token_usage(usage, model, is_success=False, error=e,
                                              finish_reason=finish_reason,
                                              raw_content=''.join(parts), attempt=attempt,
                                              request_id=request_id, is_final_failure=True)
                        logged = True
                        raise
                    last_error = str(e)
                    # 厂商告知输出上限超限 → 下调后立即重试，不占用正常重试预算、不等退避
                    adapted = self._shrink_max_tokens_on_limit_error(e)
                    if adapted:
                        max_retries += 1
                    is_last = attempt >= max_retries
                    self._log_token_usage(usage, model, is_success=False, error=e,
                                          finish_reason=finish_reason,
                                          raw_content=''.join(parts), attempt=attempt,
                                          request_id=request_id, is_final_failure=is_last)
                    logged = True
                    if is_last:
                        raise
                    if adapted:
                        continue
                    wait = base_wait * (2 ** (attempt - 1))
                    logger.warning(f'[LLMClient.stream] 第 {attempt} 次尝试失败，{wait}s 后重试: {last_error}')
                    time.sleep(wait)
                    continue

                self._log_token_usage(usage, model, is_success=True,
                                      finish_reason=finish_reason, attempt=attempt,
                                      request_id=request_id)
                logged = True
                yield LLMResponse(
                    type=parser.result_type,
                    data=data,
                    raw_content=''.join(parts),
                    usage=usage,
                    model=model,
                    finish_reason=finish_reason,
                )
                return
            finally:
                if not logged:
                    # 生成器被中断 / 关闭（P4）：中断即该 request 的最终失败
                    self._log_token_usage(usage, model, is_success=False,
                                          error=_interrupted_error(),
                                          finish_reason=finish_reason,
                                          raw_content=''.join(parts), attempt=attempt,
                                          request_id=request_id, is_final_failure=True)

    # ---------- chain 风格（D13） ----------

    @staticmethod
    def _extract_from_message(message: Any) -> Dict[str, Any]:
        """从 LCEL 返回结果中提取统一契约字段"""
        return {
            'content': BaseAdapter._chunk_text(message),
            'usage': BaseAdapter._usage_dict(message),
            'model': BaseAdapter._model_name(message),
            'finish_reason': BaseAdapter._finish_reason(message),
            'response_metadata': dict(getattr(message, 'response_metadata', None) or {}),
        }

    def invoke_chain(self, chain, input_vars: Optional[Dict[str, Any]] = None,
                     response_format: Optional[str] = None, **kwargs) -> LLMResponse:
        """兼容 LCEL chain 调用风格（chapter / timeline 在用）"""
        parser = self._get_parser(response_format)
        max_retries, base_wait = self._retry_params()
        request_id = uuid4().hex
        state = {'attempt': 0, 'last_log_id': None}
        call_kwargs = self._constraint_kwargs(response_format, kwargs)

        def _run() -> LLMResponse:
            state['attempt'] += 1
            try:
                message = chain.invoke(input_vars or {}, **call_kwargs)
            except Exception as e:
                # 调用级失败无 usage，也要落一条 token=0 的记录（D4）
                state['last_log_id'] = self._log_token_usage(
                    None, self.model, is_success=False, error=e,
                    attempt=state['attempt'], request_id=request_id,
                )
                raise
            extracted = self._extract_from_message(message)
            usage = extracted['usage']
            model = extracted['model'] or self.model
            try:
                data = parser.parse(extracted['content'], extracted['finish_reason'])
            except Exception as e:
                state['last_log_id'] = self._log_token_usage(
                    usage, model, is_success=False, error=e,
                    finish_reason=extracted['finish_reason'],
                    raw_content=extracted['content'], attempt=state['attempt'],
                    request_id=request_id,
                )
                raise
            state['last_log_id'] = self._log_token_usage(
                usage, model, is_success=True, finish_reason=extracted['finish_reason'],
                attempt=state['attempt'], request_id=request_id,
            )
            return LLMResponse(
                type=parser.result_type,
                data=data,
                raw_content=extracted['content'],
                usage=usage,
                model=model,
                finish_reason=extracted['finish_reason'],
                response_metadata=extracted['response_metadata'],
            )

        rounds = 0
        while True:
            try:
                return call_with_retry(_run, max_retries=max_retries, base_wait=base_wait)
            except Exception as e:
                # 厂商告知输出上限超限 → 就地下调底层 llm 后重试
                if (rounds < self.MAX_ADAPTIVE_CLIP_ROUNDS
                        and self._shrink_max_tokens_on_limit_error(e)):
                    rounds += 1
                    continue
                _mark_final_failure(state['last_log_id'])
                raise

    def stream_chain(self, chain, input_vars: Optional[Dict[str, Any]] = None,
                     response_format: Optional[str] = None,
                     **kwargs) -> Generator[LLMResponse, None, None]:
        """兼容 LCEL chain 的流式调用风格"""
        parser = self._get_parser(response_format)
        max_retries, base_wait = self._retry_params()
        request_id = uuid4().hex
        call_kwargs = self._constraint_kwargs(response_format, kwargs)
        attempt = 0

        while attempt < max_retries:
            attempt += 1
            usage: Optional[Dict[str, int]] = None
            model = self.model
            finish_reason: Optional[str] = None
            parts: List[str] = []
            produced = False
            logged = False

            try:
                try:
                    for chunk in chain.stream(input_vars or {}, **call_kwargs):
                        piece = BaseAdapter._chunk_text(chunk)
                        chunk_usage = BaseAdapter._usage_dict(chunk)
                        if chunk_usage:
                            usage = chunk_usage
                        chunk_model = BaseAdapter._model_name(chunk)
                        if chunk_model:
                            model = chunk_model
                        chunk_finish = BaseAdapter._finish_reason(chunk)
                        if chunk_finish:
                            finish_reason = chunk_finish
                        if piece:
                            produced = True
                            parts.append(piece)
                            yield LLMResponse(type='chunk', data=piece,
                                              raw_content=''.join(parts), model=model)
                    content = ''.join(parts)
                    data = parser.parse(content, finish_reason)
                except Exception as e:
                    if produced:
                        self._log_token_usage(usage, model, is_success=False, error=e,
                                              finish_reason=finish_reason,
                                              raw_content=''.join(parts), attempt=attempt,
                                              request_id=request_id, is_final_failure=True)
                        logged = True
                        raise
                    # 厂商告知输出上限超限 → 就地下调底层 llm 后立即重试
                    adapted = self._shrink_max_tokens_on_limit_error(e)
                    if adapted:
                        max_retries += 1
                    is_last = attempt >= max_retries
                    self._log_token_usage(usage, model, is_success=False, error=e,
                                          finish_reason=finish_reason,
                                          raw_content=''.join(parts), attempt=attempt,
                                          request_id=request_id, is_final_failure=is_last)
                    logged = True
                    if is_last:
                        raise
                    if adapted:
                        continue
                    time.sleep(base_wait * (2 ** (attempt - 1)))
                    continue

                self._log_token_usage(usage, model, is_success=True,
                                      finish_reason=finish_reason, attempt=attempt,
                                      request_id=request_id)
                logged = True
                yield LLMResponse(
                    type=parser.result_type,
                    data=data,
                    raw_content=''.join(parts),
                    usage=usage,
                    model=model,
                    finish_reason=finish_reason,
                )
                return
            finally:
                if not logged:
                    self._log_token_usage(usage, model, is_success=False,
                                          error=_interrupted_error(),
                                          finish_reason=finish_reason,
                                          raw_content=''.join(parts), attempt=attempt,
                                          request_id=request_id, is_final_failure=True)

    # ---------- 三轮容错（截断跳过 repair，regen 带错误上下文） ----------

    def stream_structured(self, messages: List[Any], *, max_rounds: int = 3,
                          post_validate=None, preferred_keys: Iterable[str] = (),
                          repair_temperature: float = 0.2,
                          regen_temperature: float = 0.4,
                          schema: Optional[dict] = None,
                          **kwargs) -> Generator[LLMResponse, None, None]:
        """流式 + 结构化解析容错

        流程：
            1. 流式收集（逐块 yield chunk）→ 解析（含截断检测 / `post_validate`）
            2. 截断（TruncatedError）→ 跳过 repair，直接第 3 轮 regen
            3. 语法错误（ParseError）→ 内建通用 repair prompt 修复（同样推流）
            4. repair 失败或截断 → 降温度 regen（原 prompt + 错误上下文，同样推流）
            5. 全部失败 → 抛 `ParseError`

        三轮**全部推流**：子调用若静默，前端会长时间收不到事件，
        直到 SSE 超时才报错（见 `agent/llm_sse.py::sse_response`）。

        Yields:
            `LLMResponse(type="chunk")` / `LLMResponse(type="status")`；
            成功时最后 yield `LLMResponse(type="json")`
        """
        parser = JSONResponseParser(preferred_keys=preferred_keys, post_validate=post_validate)
        request_id = uuid4().hex
        last_error = ''
        is_truncated = False
        last_log_id: Optional[int] = None
        # 第 1 轮沿用调用方 kwargs（如 timeout）；repair / regen 子调用基于空 kwargs + 约束
        call_kwargs = self._constraint_kwargs(ResponseFormat.JSON, kwargs, schema=schema)
        sub_constraint = self._constraint_kwargs(ResponseFormat.JSON, {}, schema=schema)

        # ---- 第 1 轮：流式收集（唯一一次推流） ----
        usage: Optional[Dict[str, int]] = None
        model = self.model
        finish_reason: Optional[str] = None
        parts: List[str] = []
        logged = False
        try:
            try:
                for item in self.adapter.stream(list(messages), **call_kwargs):
                    piece = item.get('content') or ''
                    if item.get('usage'):
                        usage = item['usage']
                    if item.get('model'):
                        model = item['model']
                    if item.get('finish_reason'):
                        finish_reason = item['finish_reason']
                    # 推理增量推给前端（不并入 parts：思考文本不能污染 JSON 解析）
                    if item.get('reasoning'):
                        yield LLMResponse(type='chunk', data=item['reasoning'], raw_content=''.join(parts), model=model)
                    if piece:
                        parts.append(piece)
                        yield LLMResponse(type='chunk', data=piece, raw_content=''.join(parts), model=model)
                content = ''.join(parts)
                data = parser.parse(content, finish_reason)
            except TruncatedError as e:
                last_error = str(e)
                is_truncated = True
                last_log_id = self._log_token_usage(
                    usage, model, is_success=False, error=e, finish_reason=finish_reason,
                    raw_content=''.join(parts), attempt=1, request_id=request_id,
                )
                logged = True
            except Exception as e:
                last_error = str(e)
                # 厂商告知输出上限超限 → 下调，供后续 repair / regen 子调用使用
                self._shrink_max_tokens_on_limit_error(e)
                last_log_id = self._log_token_usage(
                    usage, model, is_success=False, error=e, finish_reason=finish_reason,
                    raw_content=''.join(parts), attempt=1, request_id=request_id,
                )
                logged = True
            else:
                self._log_token_usage(usage, model, is_success=True,
                                      finish_reason=finish_reason, attempt=1,
                                      request_id=request_id)
                logged = True
                yield LLMResponse(type=parser.result_type, data=data, raw_content=content,
                                  usage=usage, model=model, finish_reason=finish_reason)
                return
        finally:
            if not logged:
                # 中断即该 request 的最终失败
                self._log_token_usage(usage, model, is_success=False,
                                      error=_interrupted_error(),
                                      finish_reason=finish_reason,
                                      raw_content=''.join(parts), attempt=1,
                                      request_id=request_id, is_final_failure=True)

        content = ''.join(parts)

        # ---- 第 2 轮：通用 JSON 修复（仅非截断的语法错误，跳过截断） ----
        if not is_truncated:
            yield LLMResponse(type='status', data='输出格式异常，正在尝试修复…')
            try:
                repair_adapter = self._build_adapter(temperature=repair_temperature)
                repair_text = JSON_REPAIR_PROMPT.format(error=last_error, raw_content=content)
                repair_messages = [
                    ('system', '你是 JSON 格式修复专家，只输出修复后的 JSON，不要输出任何解释。'),
                    ('user', repair_text),
                ]
                repair_state: Dict[str, Any] = {'raw': '', 'usage': None, 'model': model,
                                                'finish_reason': None}
                yield from _stream_collect(repair_adapter, repair_messages, repair_state,
                                           **sub_constraint)
                raw = repair_state['raw']
                repair_usage = repair_state['usage']
                repair_model = repair_state['model'] or model
                try:
                    repaired = parser.parse(raw, repair_state['finish_reason'])
                except Exception as e:
                    last_error = str(e)
                    last_log_id = self._log_token_usage(
                        repair_usage, repair_model, is_success=False, error=e,
                        finish_reason=repair_state['finish_reason'], raw_content=raw,
                        task_type=self.task_name + REPAIR_TASK_SUFFIX, attempt=2,
                        request_id=request_id,
                    )
                else:
                    self._log_token_usage(repair_usage, repair_model, is_success=True,
                                          finish_reason=repair_state['finish_reason'],
                                          task_type=self.task_name + REPAIR_TASK_SUFFIX,
                                          attempt=2, request_id=request_id)
                    yield LLMResponse(type=parser.result_type, data=repaired, raw_content=raw,
                                      usage=repair_usage, model=repair_model,
                                      finish_reason=repair_state['finish_reason'])
                    return
            except Exception as e:
                logger.warning(f'[LLMClient.stream_structured] JSON 修复子调用失败: {e}')

        # ---- 第 3 轮：降温度重生成（原 prompt + 错误上下文） ----
        if max_rounds >= 2:
            yield LLMResponse(type='status', data='输出格式异常，正在重新生成…')
            try:
                regen_adapter = self._build_adapter(temperature=regen_temperature)
                regen_messages = list(messages) + [
                    ('user', f'上一次输出格式异常（{last_error}），请严格按照要求的 JSON 格式重新输出。'),
                ]
                regen_state: Dict[str, Any] = {'raw': '', 'usage': None, 'model': model,
                                               'finish_reason': None}
                yield from _stream_collect(regen_adapter, regen_messages, regen_state, **sub_constraint)
                raw = regen_state['raw']
                regen_usage = regen_state['usage']
                regen_model = regen_state['model'] or model
                try:
                    regenerated = parser.parse(raw, regen_state['finish_reason'])
                except Exception as e:
                    last_error = str(e)
                    last_log_id = self._log_token_usage(
                        regen_usage, regen_model, is_success=False, error=e,
                        finish_reason=regen_state['finish_reason'], raw_content=raw,
                        task_type=self.task_name + REGEN_TASK_SUFFIX, attempt=3,
                        request_id=request_id,
                    )
                else:
                    self._log_token_usage(regen_usage, regen_model, is_success=True,
                                          finish_reason=regen_state['finish_reason'],
                                          task_type=self.task_name + REGEN_TASK_SUFFIX,
                                          attempt=3, request_id=request_id)
                    yield LLMResponse(type=parser.result_type, data=regenerated, raw_content=raw,
                                      usage=regen_usage, model=regen_model,
                                      finish_reason=regen_state['finish_reason'])
                    return
            except Exception as e:
                logger.warning(f'[LLMClient.stream_structured] 重生成子调用失败: {e}')

        # 三轮全败 → 标记最终失败，并抛 RepeatedParseError（归因 json_parse，见方案 2.3）
        _mark_final_failure(last_log_id)
        raise RepeatedParseError('AI 多次输出格式异常，请重新发送消息或稍后再试')


# ==================== 工厂 ====================


def get_llm_client(user=None, scene: Optional[str] = None, project=None,
                   llm_config=None, response_format: Optional[str] = None,
                   preferred_keys: Iterable[str] = (), post_validate=None,
                   task_type: Optional[str] = None, log_usage: bool = True,
                   json_schema: Optional[dict] = None,
                   trace_id: Optional[str] = None,
                   **overrides) -> LLMClient:
    """解析配置并创建 `LLMClient`

    Args:
        user: 当前用户
        scene: 场景标识
        project: 项目（token 记录用）
        llm_config: 指定使用的 LLMConfig
        response_format: "json" | "text"（默认取场景配置）
        preferred_keys: JSON 解析优先查找的顶层键
        post_validate: JSON 结构校验回调
        task_type: 独立任务类型（默认取 scene，D17）
        json_schema: 可选 JSON Schema（provider 侧形态 `{"name","strict","schema"}`）。
            由**各 app 就近定义**（`apps/<app>/schemas.py`）并在调用时传入；provider 能力
            达 `json_schema` 档（见 `adapters.output_capability`）时在语法层强约束输出结构，
            否则自动落到 `json_object` 档。
        trace_id: 请求级追踪标识（`agent/trace.py`）。**显式命名参数**，刻意不放进
            `**overrides` —— 否则会流进 `resolve_config` 并可能被用户配置覆盖，污染统计口径。
            不传则回落到当前上下文的 trace_id（HTTP 请求由中间件设置，Celery 由任务层设置）。
        **overrides: 临时覆盖参数（temperature / max_tokens / timeout / model /
            thinking ...）。`thinking` 取 `none` / `low` / `medium` / `high`，
            由 `agent/thinking.py` 翻译成各 provider 的请求参数；不传则用场景默认
            （`llm_scenes.LLM_SCENES[scene]['default_thinking']`），场景未登记即不注入。

    Raises:
        ConfigurationError: 未配置服务商或模型
    """
    resolved = resolve_config(user=user, scene=scene, llm_config=llm_config, **overrides)
    adapter_params = dict(resolved.params)
    if resolved.timeout:
        adapter_params.setdefault('timeout', resolved.timeout)
    adapter = get_adapter(resolved.provider, **adapter_params)
    return LLMClient(
        adapter=adapter,
        parser=None,
        config=resolved,
        user=user,
        project=project,
        scene=scene,
        task_type=task_type,
        log_usage=log_usage,
        response_format=response_format or resolved.response_format,
        preferred_keys=preferred_keys,
        post_validate=post_validate,
        timeout=resolved.timeout,
        model=resolved.model,
        json_schema=json_schema,
        thinking=resolved.thinking,
        trace_id=trace_id,
    )
