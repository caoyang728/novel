"""
统一 SSE 工厂（替代 5 种旧实现）

对外契约（见 LLM_REFACTOR_PLAN.md 2.9 / 3.1）：

    response = llm_sse_response(client, messages=messages,
                                response_format=ResponseFormat.TEXT)

要点：
- **三个响应头**必须保留（P44）：`text/event-stream` / `no-cache` / `X-Accel-Buffering: no`
- 超时语义等价：`threading.Timer` + `stop_event`（默认 600s）
- 流式剥离 `<think>`（未遇到 `</think>` 前不推送，P50 / D24）
- `complete` 为**扁平**结构（D18）；结构化结果直接平铺，文本结果放 `content`
- 解析失败发 `error`（D26 方案 A'：不重复推流）
- 上游静默期由**工作线程 + 队列轮询**兜底：按时推 `ping` 心跳、按时超时中断
  （旧实现只在「下一个事件产出时」才检查 `stop_event`，上游挂起会永久卡住）
"""
import json
import queue
import threading
import uuid
from typing import Any, Callable, Dict, Generator, Iterable, List, Optional

from django.http import StreamingHttpResponse
from loguru import logger

from agent.llm_client import LLMClient, LLMResponse
from agent.parsers import ParseError

#: `<think>` 标签
THINK_OPEN = '<think>'
THINK_CLOSE = '</think>'


#: 默认超时提示文案（`{timeout}` 会被替换为实际秒数）
DEFAULT_TIMEOUT_MSG = ('生成超时（{timeout}秒），本次生成已中断，'
                       '已生成的内容未保存，请稍后重试')

#: 卷 / 章节批量生成场景的超时提示（这类场景超时主因是单卷章节数过多）
VOLUME_TIMEOUT_MSG = ('生成超时（{timeout}秒），本次生成已中断，'
                      '已生成的内容未保存，请减少单卷章节数或稍后重试')


def _format_timeout_msg(timeout_msg: Optional[str], timeout: int) -> str:
    """把 `{timeout}` 占位替换为实际秒数（用 replace 而非 format，避免文案含花括号时报错）"""
    return (timeout_msg or DEFAULT_TIMEOUT_MSG).replace('{timeout}', str(timeout))


def sse_event(event_type: str, data: Optional[Dict[str, Any]] = None, **kwargs) -> str:
    """格式化 SSE 事件（与 `BaseAPIView.sse_event` 语义一致：data 平铺到顶层）"""
    payload: Dict[str, Any] = {'type': event_type}
    if data:
        payload.update(data)
    payload.update(kwargs)
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _close_thread_connections() -> None:
    """关闭**本线程**的 DB 连接

    工作线程持有独立的 DB 连接，线程结束后不会走 Django 的 `request_finished`
    回收，需自行关闭，否则每个卡住的 SSE 请求都会遗留一条连接。
    """
    try:
        from django.db import connections
        connections.close_all()
    except Exception as e:  # pragma: no cover - 非 Django 环境 / 关闭失败均无碍
        logger.warning(f'[llm_sse] 关闭工作线程 DB 连接失败: {e}')


def _can_offload_to_worker() -> bool:
    """当前线程能否把内层生成器搬到工作线程迭代

    工作线程会拿到**独立的 DB 连接**：看不到本线程尚未提交的数据，也可能与未提交行
    互相等锁。命中场景：Django `TestCase`（整例包在一个事务里）、`ATOMIC_REQUESTS`
    或视图内显式 `atomic` 块 —— 实测会退化为「`outline_chat_history` 外键报错」或
    「请求整体挂死」。因此这类情况一律退化为同线程迭代（代价：静默期没有 ping 心跳）。
    """
    try:
        from django.db import connections
    except Exception:  # pragma: no cover - 非 Django 环境（纯单测脚本）无 DB 语义可破坏
        return True
    try:
        return not any(getattr(c, 'in_atomic_block', False)
                       for c in connections.all(initialized_only=True))
    except Exception as e:  # pragma: no cover - 探测失败时保守退化
        logger.warning(f'[llm_sse] 探测事务状态失败，退化为同线程迭代: {e}')
        return False


def sse_response(generator_func: Callable[[], Generator[str, None, None]],
                 timeout: int = 600,
                 timeout_msg: Optional[str] = None,
                 stop_event: Optional[threading.Event] = None,
                 heartbeat: int = 15) -> StreamingHttpResponse:
    """创建 SSE `StreamingHttpResponse`（复刻三个响应头 + 超时中断 + 空闲心跳）

    内层生成器被放进**工作线程**，主线程只从队列取事件、按 `heartbeat` 秒轮询：

    - 队列空闲超过 `heartbeat` 秒 → 推一帧 `{"type": "ping"}` 心跳，让前端能区分
      「模型还在生成」与「连接已死」（前端据此做空闲看门狗）
    - 每轮轮询都检查 `stop_event` → `timeout` 秒后**无论上游是否静默**都会跳出
      循环并补发一个 `error` 事件；否则前端只会看到最后一帧 `chunk` 后连接无声
      结束，既无 `complete` 也无 `error`，用户无从判断是失败还是卡住

    例外：当前线程**处于事务中**时（`TestCase` / `ATOMIC_REQUESTS` / 视图内 `atomic`）
    退化为同线程迭代 —— 跨线程会拿独立 DB 连接，看不到未提交数据、可能与未提交行
    互相等锁，详见 `_can_offload_to_worker`。代价是这种情况下静默期没有 `ping` 心跳。

    Args:
        timeout_msg: 超时提示文案，`{timeout}` 会被替换为实际秒数；
            默认 `DEFAULT_TIMEOUT_MSG`（通用场景），
            卷 / 章节批量生成场景可传 `VOLUME_TIMEOUT_MSG`。
        stop_event: 可选，外部传入的中断事件。传 `None`（默认）时内部新建。
            需要它的场景是「生成器会阻塞等待子任务」——例如分片并行抽取时主循环
            阻塞在队列上，共享该事件后，外部置位即可让主循环在静默期主动跳出。
        heartbeat: 心跳间隔（秒）。上游静默超过该时长即推一帧 `ping`。

    注意：换线程后不能再从主线程 `close()` 内层生成器（另一线程正在迭代会抛
    `ValueError`），改由工作线程自行关闭；若上游 socket 彻底卡死，工作线程会作为
    守护线程滞留到上游超时 / 断开为止 —— 与改造前「连接一直挂着」的表现一致，
    区别是主线程（以及前端）不再被无限期拖住。
    """
    stop_event = stop_event if stop_event is not None else threading.Event()

    def timed_generator():
        inner = generator_func()

        if not _can_offload_to_worker():
            # 事务中：同线程迭代，保证 DB 可见性与锁语义不被跨线程破坏
            yield from inner
            if stop_event.is_set():
                yield sse_event('error', {
                    'message': _format_timeout_msg(timeout_msg, timeout),
                    'timeout': timeout,
                })
            return

        events: 'queue.Queue' = queue.Queue()
        cancelled = threading.Event()
        end_marker = object()

        def worker():
            try:
                for item in inner:
                    if cancelled.is_set() or stop_event.is_set():
                        break
                    events.put(item)
            except BaseException as exc:  # 异常搬回主线程抛出，保持原有传播语义
                events.put(exc)
            finally:
                # 及时关闭内层生成器，释放其持有的 LLM 流连接
                # （内层可能是 `iter(list)` 等无 close 的迭代器，需容错）
                close = getattr(inner, 'close', None)
                if callable(close):
                    try:
                        close()
                    except Exception as e:  # pragma: no cover - 关闭失败不影响响应
                        logger.warning(f'[llm_sse] 关闭内层生成器失败: {e}')
                _close_thread_connections()
                events.put(end_marker)

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()

        try:
            while True:
                try:
                    item = events.get(timeout=heartbeat)
                except queue.Empty:
                    if stop_event.is_set():
                        break
                    yield sse_event('ping')
                    continue
                if item is end_marker:
                    break
                if isinstance(item, BaseException):
                    raise item
                # 已入队的事件照常推送（它们产生于停止信号之前）；停止信号由
                # 工作线程在投递前检查，队列空后的轮询再兜一次
                yield item
        finally:
            # 通知工作线程停止继续投递（上游卡死时它只能等自己退出）
            cancelled.set()

        if stop_event.is_set():
            yield sse_event('error', {
                'message': _format_timeout_msg(timeout_msg, timeout),
                'timeout': timeout,
            })

    response = StreamingHttpResponse(timed_generator(), content_type='text/event-stream')
    response['Cache-Control'] = 'no-cache'
    response['X-Accel-Buffering'] = 'no'

    timer = threading.Timer(timeout, stop_event.set)
    timer.daemon = True
    timer.start()
    response.close = lambda: (timer.cancel(), StreamingHttpResponse.close(response))  # noqa: E731

    return response


def _hold_partial(text: str, tag: str):
    """把可能是不完整标签尾巴的部分留在缓冲区，避免半个标签被推送出去"""
    for n in range(len(tag) - 1, 0, -1):
        if text.endswith(tag[:n]):
            return text[:-n], text[-n:]
    return text, ''


class ThinkStripper:
    """流式剥离 `<think>...</think>`（D24：不返回 thinking_chunk）"""

    def __init__(self):
        self.in_think = False
        self.buffer = ''

    def feed(self, text: str) -> str:
        """喂入一段文本，返回可对外推送的可见文本（可能为空）"""
        if not text:
            return ''
        buf = self.buffer + text
        self.buffer = ''
        out: List[str] = []

        while buf:
            if self.in_think:
                idx = buf.find(THINK_CLOSE)
                if idx == -1:
                    # 思考内容不推送，整体留在缓冲区等待闭合标签
                    self.buffer = buf
                    break
                buf = buf[idx + len(THINK_CLOSE):]
                self.in_think = False
            else:
                idx = buf.find(THINK_OPEN)
                if idx == -1:
                    visible, partial = _hold_partial(buf, THINK_OPEN)
                    out.append(visible)
                    self.buffer = partial
                    break
                out.append(buf[:idx])
                buf = buf[idx + len(THINK_OPEN):]
                self.in_think = True

        return ''.join(out)

    def flush(self) -> str:
        """流结束：未闭合的思考内容丢弃，正常缓冲区内容返回"""
        if self.in_think:
            self.buffer = ''
            return ''
        out = self.buffer
        self.buffer = ''
        return out


def llm_sse_response(client: LLMClient, *, messages: Optional[List[Any]] = None,
                     chain=None, input_vars: Optional[Dict[str, Any]] = None,
                     response_format: Optional[str] = None,
                     structured: bool = False,
                     structured_kwargs: Optional[Dict[str, Any]] = None,
                     timeout: int = 600, error_msg: str = '操作失败，请重试',
                     timeout_msg: Optional[str] = None,
                     post_process: Optional[Callable[[LLMResponse], Any]] = None,
                     emit_raw: bool = True,
                     post_chunks: Optional[Callable[[Any], Optional[Iterable[str]]]] = None,
                     enable_cache: bool = False,
                     cache_key_prefix: str = 'llm_result') -> StreamingHttpResponse:
    """统一的 LLM SSE 响应工厂

    Args:
        client: `LLMClient` 实例
        messages: 消息列表（`messages` 与 `chain` 二选一）
        chain: LCEL chain（与 `input_vars` 配合使用）
        input_vars: chain 的输入变量
        response_format: "json" | "text"
        structured: 是否启用三轮容错（`stream_structured`）
        structured_kwargs: 传给 `stream_structured` 的额外参数（post_validate / preferred_keys ...）
        timeout: SSE 超时（秒）
        error_msg: 错误提示文案
        timeout_msg: 超时提示文案（`{timeout}` 会被替换为实际秒数），默认通用文案
        post_process: 后处理回调，接收最终 `LLMResponse`（含 `raw_content` 与已解析的 `data`），
            返回最终业务值（dict → 扁平 `complete`；其他 → `{'content': value}`）
        emit_raw: 是否把模型原始流作为 `chunk` 推送。
            patch 类应用（worldview / outline）的原始流是 JSON，对外无意义，
            可置 False 并改用 `post_chunks` 推送有意义的派生内容
        post_chunks: 在 `complete` 之前推送派生 `chunk`（接收 `post_process` 的返回值，
            返回字符串迭代器），供"流式刷新文档预览"类交互使用
        enable_cache: 是否缓存结果（供前端解析失败时回退）
        cache_key_prefix: 缓存键前缀
    """
    structured_kwargs = structured_kwargs or {}

    def _stream_iter() -> Generator[LLMResponse, None, None]:
        if chain is not None:
            yield from client.stream_chain(chain, input_vars, response_format)
        elif structured:
            yield from client.stream_structured(messages or [], **structured_kwargs)
        else:
            yield from client.stream(messages or [], response_format)

    def generate():
        task_id = str(uuid.uuid4()) if enable_cache else None
        stripper = ThinkStripper()
        completed = False

        try:
            if task_id:
                yield sse_event('task_id', {'data': {'id': task_id}})

            for item in _stream_iter():
                if item.type == 'status':
                    yield sse_event('status', {'message': item.data})
                    continue
                if item.type == 'chunk':
                    if not emit_raw:
                        continue
                    visible = stripper.feed(item.data or '')
                    if visible:
                        yield sse_event('chunk', {'content': visible})
                    continue

                # 最终结果（json / text）
                tail = stripper.flush()
                if tail:
                    yield sse_event('chunk', {'content': tail})

                value = item.data
                if post_process is not None:
                    value = post_process(item)

                if post_chunks is not None:
                    for piece in (post_chunks(value) or ()):
                        if piece:
                            yield sse_event('chunk', {'content': piece})

                if isinstance(value, dict):
                    yield sse_event('complete', value)
                else:
                    yield sse_event('complete', {'content': value if value is not None else ''})

                if task_id:
                    _cache_set(f'{cache_key_prefix}:{task_id}', {
                        'full_content': item.raw_content,
                        'parsed_data': value,
                        'status': 'completed',
                    })
                completed = True
                break

            if not completed:
                yield sse_event('error', {'message': error_msg})
        except ParseError as e:
            # 三轮容错耗尽：错误信息已是面向用户的文案
            logger.warning(f'[llm_sse] 解析失败: {e}')
            yield sse_event('error', {'message': str(e) or error_msg})
        except Exception as e:
            logger.error(f'[llm_sse] 流式调用异常: {e}')
            if task_id:
                _cache_set(f'{cache_key_prefix}:{task_id}', {'status': 'error', 'error': str(e)})
            yield sse_event('error', {'message': error_msg})

    return sse_response(generate, timeout=timeout, timeout_msg=timeout_msg)


def _cache_set(key: str, value: Any) -> None:
    """写入 Django 缓存（延迟导入，避免非 Django 环境导入失败）"""
    try:
        from django.core.cache import cache
        cache.set(key, value, timeout=300)
    except Exception as e:  # pragma: no cover - 缓存不可用时不影响主流程
        logger.warning(f'[llm_sse] 写缓存失败: {e}')
