# 实施计划：trace_id 任务级聚合 + 全量 API 请求日志

## 一、Context（为什么做）

**问题**：`TokenUsageLog`（`apps/llm/models.py`）是**每次 LLM 调用写一条**，`request_id` 是**每个 LLM 入口方法内部现生成的 uuid**（`agent/llm_client.py` 的 6 个入口，L488 / L565 / L643 / L757 / L818 / L922），只覆盖「一次调用内的首轮 + repair + regen + 重试」。统计层 `apps/llm/services.py` 用 `Count('request_id', distinct=True)` 当"请求数"。

于是「章节概述生成」这种**一个前端请求内部按幕 × 每批 3 章循环调用几十次**的任务，在统计页会裂成几十条"请求"。实测项目 64 卷 492（110 章）一次任务产生 **68 条日志 / 68 个 distinct request_id**。

**目标**（两层口径并存）：
- **调用级 `request_id`**：保持现状**完全不动**（语义、口径、现有测试全部不能破坏）。
- **任务/请求级 `trace_id`（新增）**：一次前端 HTTP 请求一个 trace_id，贯穿「HTTP 请求 → 异步生成任务 → 每次 LLM 调用」，实现「一次请求 = 一行 = N 条调用记录求和」。

**同时新增全量 API 请求日志**，补上目前"只有 LLM 调用日志、没有请求级日志"的三处缺口：同步请求无请求级记录、未走到 LLM 就失败的请求（401 / 400 / 组装异常）完全无痕、中间件只做鉴权不记日志。

## 二、已拍板的决策

| 项 | 决定 |
|---|---|
| 请求日志范围 | 全量记录 `/api/` 请求，但**排除** `/generation-tasks/`（前端高频轮询）与日志查询接口自身 |
| trace_id 来源 | **前端生成并随 `X-Trace-Id` 回传，后端兜底生成**；响应头回传同值供对账 |
| 保留天数 | **30 天**，Celery Beat 每日清理 |
| SSE 耗时 | 记**首字节耗时**（TTFB），用 `is_streaming` 标记，前端标注「首字节」 |
| 查看入口 | 合并到现有「Token 统计」页，新增两个 tab |
| 存量数据 | `trace_id=''` 不排除，自然坍缩成一行「未分组」，不做回填 |

## 三、数据模型改动

统一放 `apps/llm/`（已装 `INSTALLED_APPS`、已有 `0001_initial`、`TokenUsageLog` 已在此），**不新建 app**。

### 1. `TokenUsageLog`（`apps/llm/models.py`）
新增：
```python
trace_id = models.CharField(max_length=36, blank=True, default='', db_index=True,
                            verbose_name='任务标识')
```
`Meta.indexes` 追加 `models.Index(fields=['trace_id', 'created_at'], name='llm_usage_trace_time_idx')`。

### 2. `GenerationTask`（`apps/generation/models.py`）
新增同名字段 `trace_id`（`max_length=36, blank=True, default='', db_index=True`）。

### 3. 新表 `ApiRequestLog`（`apps/llm/models.py`，`db_table='llm_api_request_log'`）
| 字段 | 定义 |
|---|---|
| `trace_id` | `CharField(36, blank=True, default='', db_index=True)` |
| `user` | `ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=SET_NULL, related_name='api_request_logs')` |
| `project` | `ForeignKey('project.ProjectList', null=True, blank=True, on_delete=SET_NULL, related_name='api_request_logs')` |
| `method` | `CharField(8)` |
| `path` | `CharField(255, db_index=True)` |
| `status_code` | `PositiveSmallIntegerField(default=0)` |
| `duration_ms` | `IntegerField(default=0)`（SSE 为 TTFB） |
| `is_streaming` | `BooleanField(default=False)` |
| `error` | `CharField(500, blank=True, default='')` |
| `created_at` | `DateTimeField(auto_now_add=True, db_index=True)` |

`Meta.indexes`：`['created_at']`、`['user', 'created_at']`、`['path', 'created_at']`。

### 4. 迁移
```bash
docker compose exec django python manage.py makemigrations llm generation
docker compose exec django python manage.py migrate
```

## 四、trace_id 生成与贯穿链路

### 1. 新增 `agent/trace.py`（contextvar，纯函数不依赖 Django）
```python
_TRACE = contextvars.ContextVar('trace_id', default='')
_VALID = re.compile(r'^[A-Za-z0-9_-]{8,64}$')
def new_trace_id(): return uuid.uuid4().hex
def normalize(raw):   # 过滤非法/超长，非法返回 ''，交给兜底生成
def set_trace_id(v) / get_trace_id()
```

**关键约束**：trace_id **不走配置层**（`resolve_config` / `**overrides` / `ResolvedConfig` 一律不碰），避免用户配置把它覆盖掉污染口径。

### 2. 兜底设计（省掉两处改动）
`log_usage_record`（`agent/llm_client.py` L172-249）新增 `trace_id: str = ''` 入参，内部 `trace_id = (trace_id or get_trace_id() or '')[:36]`。这样：
- `apps/project/base.py::log_token_usage`（L241 起的**固定签名转发器**，自行生成 request_id）→ **零改动自动带上**
- `agent/llm.py` L482-495 那条**直接建记录**的老路径（`agent/__init__.py` 有引用，非死代码）→ 只需补一行 `trace_id=get_trace_id()`

> 注意：`log_usage_record` 新参数**必须带默认值**，否则 `apps/project/base.py` 的转发器会崩（原 docstring 已警示此坑）。

### 3. `LLMClient` 侧（显式持有，防 contextvar 丢失）
- `LLMClient.__init__`（L258-285）：加 `trace_id: str = ''`，`self.trace_id = trace_id or get_trace_id()`
- `_log_token_usage`（L374-413）：透传 `trace_id=self.trace_id`
- `get_llm_client`（L1071-1121）：加 `trace_id: Optional[str] = None`
- **6 个入口的 `uuid4().hex` 全部不动**

> 为什么要实例属性：项目 SSE 会把内层生成器放到工作线程执行（`_can_offload_to_worker` 护栏），contextvar 不会跨线程传播，但**实例属性会**。

### 4. 中间件（`novel_agent/middleware.py` 新增 `TraceIdMiddleware`）
- 请求阶段：`tid = normalize(request.headers.get('X-Trace-Id')) or new_trace_id()`；`request.trace_id = tid`；`set_trace_id(tid)`
- 响应阶段：`response['X-Trace-Id'] = tid`；写 `ApiRequestLog`

**插入位置：`JWTAuthenticationMiddleware`（`settings.py` L50）之前**，即放在 `CsrfViewMiddleware` 与它之间。理由（响应阶段逆序执行）：
1. JWT 中间件对未登录 `/api/` 请求**直接 `return JsonResponse(401)`、不调 `get_response`**，其响应仍会回穿外层 TraceId → **401 能被记录**；
2. 响应阶段读 `request.user` 时，JWT 已在请求阶段写入；
3. 位于 Csrf 之后，不影响其行为。

### 5. CORS（必须同步，否则前端带自定义头会预检失败）
`settings.py`：
```python
from corsheaders.defaults import default_headers
CORS_ALLOW_HEADERS = (*default_headers, 'x-trace-id', 'x-project-id')
CORS_EXPOSE_HEADERS = ['X-Trace-Id']
```

### 6. 异步任务链路（Celery 无 HTTP 上下文）
| 文件 | 位置 | 改动 |
|---|---|---|
| `apps/generation/services.py` | `create_task` L147-171 | 加 `trace_id: str = ''` 入参，`objects.create(..., trace_id=trace_id)` |
| `apps/chapter/views.py` | L172-177、L229-238 | 传 `trace_id=getattr(request, 'trace_id', '')` |
| `apps/chapter/services.py` | `ChapterSummaryTaskService.run` L1897-1905 后 | `set_trace_id(task.trace_id)`，并给 `get_llm_client(...)`（L1923-1928）传 `trace_id=task.trace_id` |
| `apps/chapter/services.py` | `ChapterContentTaskService.run` 同类位置 | 同上 |

### 7. 同步 SSE 流程：零改动
世界观构建（`apps/worldview/views.py`）、大纲构建/冲突检查（`apps/outline/views.py`）、卷结构分析/卷拆分（`apps/volume/views.py`）、单章 SSE 与校验（`apps/chapter/views.py`）、角色/时间线/随手记等，均在**视图体内**构造 `LLMClient`（早于返回 `StreamingHttpResponse`），此时中间件已设好 contextvar，`get_llm_client` 取到并固化到实例属性。**无需改 `BaseAPIView`，无需改这些视图。**

## 五、请求日志写入策略

- 写入时机：中间件响应阶段，**整体 `try/except` 包裹 + `logger.warning` 兜底**，绝不能让日志失败影响响应。
- `user`：仅 `request.user.is_authenticated` 时落库。
- `project`：从 `X-Project-Id` 头解析正整数（前端在项目上下文请求上携带），非法/缺失则留空；**该头同样要加进 `CORS_ALLOW_HEADERS`**。
- `is_streaming = isinstance(response, StreamingHttpResponse)`；`duration_ms` 记为 TTFB。
- **排除清单**（前缀/子串匹配，集中定义为模块常量方便日后调整）：
  - `/generation-tasks/` —— 任务列表/状态轮询/stop/restart（`apps/generation/urls.py` L14-26）
  - `/api/llm/api-requests/` —— 日志查询接口自身（防自我递归放大）
  - `/api/llm/trace-summary/` —— 新聚合接口自身（双保险）
- **清理**：新增 Celery 任务 `llm.cleanup_request_logs`（删除 `created_at < now - 30d`），注册进 `settings.CELERY_BEAT_SCHEDULE`（L204，每日 03:00）。

## 六、统计层与 API

**平行新增，不碰现有 request_id 口径**（`_metric_annotations` L511-532、`aggregate_failures` L835-893 全部保留、签名不变）。

### `apps/llm/services.py` 新增两个函数
```python
def aggregate_by_trace(*, user, start, end, project_id, page, page_size)
    # 复用 _scope_queryset(L570-589) + _scene_expr(L431-445)
    # values('trace_id').annotate(calls=Count('id'),
    #     input_tokens=Sum, output_tokens=Sum, total_tokens=Sum, cost=Sum,
    #     failed_calls=Count('id', filter=Q(is_success=False)),
    #     last_at=Max('created_at'), project_id=Max('project_id'), scene=Max('task_type'))

def list_api_request_logs(*, user, start, end, project_id, path, status_code, page, page_size)
```

### 新增端点（`apps/llm/views.py` + `urls.py` L18 后）
| 路径 | 视图 | 参数 |
|---|---|---|
| `GET /api/llm/trace-summary/` | `ApiLLMTraceSummaryView` | `start/end/project_id/page/page_size` |
| `GET /api/llm/api-requests/` | `ApiLLMApiRequestsView` | 上列 + `path/status_code` |

均沿用现有 `BaseAPIView` 体系与 `{success, ..., pagination}` 响应约定。

## 七、前端改动（仅 `frontend/`）

1. **注入 trace_id**
   - `frontend/src/api/request.js` L70-78：headers 构造处加 `'X-Trace-Id': newTraceId()`、`'X-Project-Id': <当前项目 id>`
   - `frontend/src/api/sse.js` L130-138：同样注入；**401 重放路径（L188-191）必须沿用同一 trace_id**（生成一次、随 options 透传，`_isRetry` 时复用）
   - 新增 `frontend/src/utils/trace.js`：`newTraceId()`（`crypto.randomUUID().replace(/-/g,'')`，非安全上下文回退 `Math.random`）+ 从任意响应头读回 trace_id 的小工具
2. **`frontend/src/api/tokenUsage.js`**：加 `getTraceSummary(params)`、`getApiRequestLogs(params)`
3. **`frontend/src/views/home/TokenUsageView.vue`**：tab-bar（L62-77）从现有 tab 扩为三个 —— 「按调用」（现有，不改）/「按任务」（新，列：trace_id 截断展示、场景（复用 L442 `getTaskTypeText`）、调用次数、输入/输出/费用、最后时间）/「请求日志」（新，列：时间、方法、路径、状态码、耗时（`is_streaming` 行标注「首字节」）、trace_id、用户）

## 八、测试计划

| 文件 | 用例 | 目标 |
|---|---|---|
| `agent/tests/test_trace.py`（新） | `normalize` 合法/超长/非法字符；contextvar set/get | 文件 ≥90% |
| `novel_agent/tests/test_trace_middleware.py`（新） | 有/无 `X-Trace-Id`；响应头回传；**401 时也写日志且 user 为空**；排除路径不写；`is_streaming=True`；日志抛异常不影响响应；`X-Project-Id` 合法/非法 | 文件 ≥90% |
| `agent/tests/test_llm_client.py` | 新增 `test_trace_id_passed_to_usage_log`、`test_trace_id_falls_back_to_context`；**L780-799 原 request_id 断言保持不变** | ≥90% |
| `apps/llm/tests.py` | `ApiRequestLog` 模型；`aggregate_by_trace` 分组求和 / 未分组行 / 分页；`list_api_request_logs` 筛选；两个新视图正常 + 参数边界 | ≥90% |
| `apps/generation/tests.py` | `create_task(trace_id=...)` 落库 | ≥90% |
| `apps/chapter/tests.py` | `run()` 设 contextvar + 给 client 传 trace_id（mock `LLMClient` 断言） | 单接口 ≥80% |
| 回归 | `apps/llm/tests.py`、`apps/user/tests/test_token_usage_stats.py`、全量 `manage.py test` | 不得红 |

## 九、验证步骤

```bash
# 1. 迁移
docker compose exec django python manage.py makemigrations llm generation
docker compose exec django python manage.py migrate
# 2. 单测 + 覆盖率
docker compose exec django python manage.py test apps.llm.tests apps.generation.tests agent.tests novel_agent.tests --keepdb -v2
docker compose exec django coverage run --source='apps,agent,novel_agent' manage.py test --keepdb
docker compose exec django coverage report -m --fail-under=90
# 3. 全量回归
docker compose exec django python manage.py test --keepdb
# 4. 重启（新中间件/新模型）
docker compose restart django celery-worker celery-beat
```

**端到端人工验证**（浏览器 + `browser_verify` 账号）：
1. 卷页发起「生成章节概述」→ F12 确认请求头带 `X-Trace-Id`、响应头回传同值
2. 任务完成后到「Token 统计」→「按任务」tab，看到**一行**（`calls` ≈ 68 级别，而非 68 行）
3. 「请求日志」tab 中该 trace_id 只对应 **1 条** `POST .../chapters/summary/generate/`
4. 点开 SSE 生成长连（如世界观构建）→ 请求日志中该行 `is_streaming=true` 且标注「首字节」
5. 未登录访问任一 `/api/` → 请求日志出现 401 且 `user` 为空

## 十、明确不做

- 不改 6 个 LLM 入口的 `request_id` 生成逻辑，不动现有 `request_id` 口径与 `aggregate_failures` 签名
- 不包装 `streaming_content` 统计 SSE 真实全程耗时（WSGI 下客户端断开/异常回收复杂）
- 不回填存量 `trace_id`（统一走「未分组」）
- 不改 `static/`、`templates/` 遗留代码
