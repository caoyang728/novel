"""LLM 域数据模型

- `TokenUsageLog`：用量 + 失败归因日志（原 `apps/user/models.py::TokenUsageLog` 迁入）
- `ApiRequestLog`：全量 API 请求日志（请求级追踪，见 `agent/trace.py`）
- `ProviderPreset` / `ProviderModel`：服务商预设（原 `apps/user/provider_presets.py` 常量入库）

注意：本模块**禁止 import `apps.user.models`**，外键一律字符串 / 惰性引用，
避免与 `apps/user`（其用量接口需读本 app 的模型）形成循环依赖。
"""
from django.conf import settings
from django.db import models


class TokenUsageLog(models.Model):
    """Token 使用日志（含失败归因与生效参数快照）

    设计要点：
    - 每次模型调用都记一条，无论成败（D4）
    - `is_success=False` 的记录即「因失败而白白消耗的 token」，无需额外埋点
    - `request_id` 串联一次逻辑请求内的「首轮 + repair + regen + 重试」
    - `max_tokens` 存**裁剪后的生效值**，不存配置值（否则调参会越调越迷惑）
    """

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name='token_usage_logs', verbose_name='用户')
    project = models.ForeignKey('project.ProjectList', on_delete=models.CASCADE,
                                related_name='token_usage_logs', null=True, blank=True,
                                verbose_name='项目')
    llm_config = models.ForeignKey('user.LLMConfig', on_delete=models.SET_NULL,
                                   related_name='token_usage_logs', null=True, blank=True,
                                   verbose_name='LLM配置')
    model_name = models.CharField(max_length=200, verbose_name='模型名称')
    input_tokens = models.IntegerField(default=0, verbose_name='输入Token数')
    output_tokens = models.IntegerField(default=0, verbose_name='输出Token数')
    total_tokens = models.IntegerField(default=0, verbose_name='总Token数')
    input_cache_hit_tokens = models.IntegerField(default=0, verbose_name='输入缓存命中Token数')
    input_cache_miss_tokens = models.IntegerField(default=0, verbose_name='输入缓存未命中Token数')
    cost = models.DecimalField(max_digits=10, decimal_places=4, default=0, verbose_name='费用')
    task_type = models.CharField(max_length=50, blank=True, verbose_name='任务类型')
    is_success = models.BooleanField(default=True, verbose_name='是否成功')
    error_message = models.CharField(max_length=500, blank=True, default='', verbose_name='错误信息')

    # ---- 失败归因与上下文快照（均为新增字段，全部带默认值，无需数据回填） ----
    error_type = models.CharField(max_length=32, blank=True, default='', db_index=True, verbose_name='失败分类')
    finish_reason = models.CharField(max_length=32, blank=True, default='', verbose_name='终止原因')
    max_tokens = models.IntegerField(default=0, verbose_name='生效max_tokens')
    attempt = models.PositiveSmallIntegerField(default=1, verbose_name='第几次模型调用')
    request_id = models.CharField(max_length=36, blank=True, default='', db_index=True, verbose_name='请求标识')
    #: 任务 / 请求级标识（`agent/trace.py`）：一次前端 HTTP 请求内产生的所有调用共享同一个值，
    #: 与调用级的 `request_id` 并存 —— 前者用于「一次请求 = 一行」的聚合，后者保留调用级口径
    trace_id = models.CharField(max_length=36, blank=True, default='', db_index=True, verbose_name='任务标识')
    is_final_failure = models.BooleanField(default=False, verbose_name='是否最终失败')

    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')

    class Meta:
        db_table = 'llm_token_usage_log'
        verbose_name = 'Token使用日志'
        verbose_name_plural = 'Token使用日志'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['created_at']),
            models.Index(fields=['user', 'created_at']),
            models.Index(fields=['created_at', 'error_type']),
            # 按任务（trace_id）聚合：先按 trace 收窄再按时间过滤
            models.Index(fields=['trace_id', 'created_at'], name='llm_usage_trace_time_idx'),
        ]

    def __str__(self):
        return f'{self.user.username} - {self.total_tokens} tokens'

    @classmethod
    def get_daily_usage(cls, user):
        """获取用户今日使用量（仅统计成功调用，D25）

        使用 `timezone.localdate()` 而非 `timezone.now().date()`：
        后者返回 UTC 日期，与 `created_at__date`（按当前时区换算）不一致，
        会在当地 00:00~08:00 期间漏统计。
        """
        from django.utils import timezone
        today = timezone.localdate()
        logs = cls.objects.filter(user=user, created_at__date=today, is_success=True)
        return logs.aggregate(
            total_tokens=models.Sum('total_tokens'),
            input_tokens=models.Sum('input_tokens'),
            output_tokens=models.Sum('output_tokens'),
            input_cache_hit_tokens=models.Sum('input_cache_hit_tokens'),
            input_cache_miss_tokens=models.Sum('input_cache_miss_tokens'),
            count=models.Count('id')
        )


class ProviderPreset(models.Model):
    """LLM 服务商预设

    原为 `apps/user/provider_presets.py::PROVIDER_PRESETS` 代码常量，
    现以 DB 为**运行时真源**，代码常量降级为 seed 源 + 兜底（F18）。
    """

    code = models.CharField(max_length=32, unique=True, verbose_name='服务商标识')
    name = models.CharField(max_length=64, verbose_name='展示名称')
    base_url = models.CharField(max_length=255, blank=True, default='', verbose_name='默认API地址')
    requires_proxy = models.BooleanField(default=False, verbose_name='是否需要代理')
    proxy_note = models.CharField(max_length=255, blank=True, default='', verbose_name='代理提示文案')
    is_active = models.BooleanField(default=True, verbose_name='是否启用')
    sort_order = models.IntegerField(default=0, verbose_name='排序')

    class Meta:
        db_table = 'llm_provider_preset'
        verbose_name = '服务商预设'
        verbose_name_plural = '服务商预设'
        ordering = ['sort_order', 'code']

    def __str__(self):
        return f'{self.code} - {self.name}'


class ProviderModel(models.Model):
    """服务商下的预设模型（含单价与输出上限）

    价格用 `DecimalField` 而非 float：float 累加会在费用统计里累积误差。
    `max_output_tokens` 是 2.9「模型输出硬上限」的真源（空 = 未知，不裁剪）。
    """

    provider = models.ForeignKey(ProviderPreset, on_delete=models.CASCADE,
                                 related_name='models', verbose_name='服务商')
    name = models.CharField(max_length=128, verbose_name='模型名称')
    label = models.CharField(max_length=128, blank=True, default='', verbose_name='展示名称')
    input_price = models.DecimalField(max_digits=10, decimal_places=4, default=0,
                                      verbose_name='输入单价(元/百万Token)')
    output_price = models.DecimalField(max_digits=10, decimal_places=4, default=0,
                                       verbose_name='输出单价(元/百万Token)')
    cache_hit_price = models.DecimalField(max_digits=10, decimal_places=4, default=0,
                                          verbose_name='缓存命中单价(元/百万Token)')
    max_output_tokens = models.IntegerField(null=True, blank=True, verbose_name='输出上限')
    is_active = models.BooleanField(default=True, verbose_name='是否启用')
    sort_order = models.IntegerField(default=0, verbose_name='排序')

    class Meta:
        db_table = 'llm_provider_model'
        verbose_name = '服务商预设模型'
        verbose_name_plural = '服务商预设模型'
        unique_together = ['provider', 'name']
        ordering = ['sort_order', 'name']

    def __str__(self):
        return f'{self.provider.code}/{self.name}'


class ApiRequestLog(models.Model):
    """全量 API 请求日志（请求级追踪）

    由 `novel_agent/middleware.py::TraceIdMiddleware` 在**响应阶段**写入，
    与 `TokenUsageLog` / `GenerationTask` 共享同一个 `trace_id`，因此可以从
    「某个请求」下钻到「它触发了哪些 LLM 调用」。

    设计要点：
    - **每次请求一条**（排除清单内的路径不记，见中间件的 `API_REQUEST_LOG_EXCLUDE_PATHS`），
      用于补齐「未走到 LLM 就失败」的请求（鉴权 401 / 参数 400 / 组装异常）在日志上的空白；
    - `duration_ms` 对 SSE（`StreamingHttpResponse`）只是**首字节耗时（TTFB）**，
      不是整个生成时长，故用 `is_streaming` 标记区分；
    - `user` / `project` 用 `SET_NULL`：删用户 / 删项目不应连带抹掉历史请求日志。
    """

    trace_id = models.CharField(max_length=36, blank=True, default='', db_index=True, verbose_name='任务标识')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, 
                             blank=True, related_name='api_request_logs', verbose_name='用户')
    project = models.ForeignKey('project.ProjectList', on_delete=models.SET_NULL, null=True, 
                             blank=True, related_name='api_request_logs', verbose_name='项目')
    method = models.CharField(max_length=8, blank=True, default='', verbose_name='请求方法')
    path = models.CharField(max_length=255, blank=True, default='', db_index=True, verbose_name='请求路径')
    status_code = models.PositiveSmallIntegerField(default=0, verbose_name='状态码')
    duration_ms = models.IntegerField(default=0, verbose_name='耗时(毫秒)')
    #: SSE / 流式响应：`duration_ms` 只代表首字节耗时
    is_streaming = models.BooleanField(default=False, verbose_name='是否流式响应')
    error = models.CharField(max_length=500, blank=True, default='', verbose_name='错误信息')

    created_at = models.DateTimeField(auto_now_add=True, db_index=True, verbose_name='创建时间')

    class Meta:
        db_table = 'llm_api_request_log'
        verbose_name = 'API请求日志'
        verbose_name_plural = 'API请求日志'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['created_at']),
            models.Index(fields=['user', 'created_at'], name='llm_req_log_user_time_idx'),
            models.Index(fields=['path', 'created_at'], name='llm_req_log_path_time_idx'),
        ]

    def __str__(self):
        return f'{self.method} {self.path} [{self.status_code}]'
