"""生成任务模型（跨 app 共用）

设计依据（plan-chapter.md 第 12.5 / 13.5 节）：

- 「一次生成 = 一个任务」，前端只做观察者（REST 轮询读 `status` / `progress` / `result`）；
- 章节侧**不建 SSE 订阅通道**，事件表只承担「进度日志 + 存活心跳」两件事；
- 表结构按**章节 / 卷共用**设计（`task_kind` 区分），避免 AI 编排时再建一套；
- 唯一约束「同卷 + 同类型同时只允许一个 running」（C10），且必须落 DB 层，
  不能只靠前端禁用按钮。
"""
from django.contrib.auth.models import User
from django.db import models


class GenerationTask(models.Model):
    """生成任务运行记录（一次生成 = 一个任务）

    粒度口径（E7）：**任务 = 卷**，后端在任务内按幕 / 按章循环；
    单幕 / 单章重跑通过 `scope` 里的范围参数表达（另建一个任务）。
    """

    STATUS_RUNNING = 'running'
    STATUS_COMPLETED = 'completed'
    STATUS_STOPPED = 'stopped'
    STATUS_FAILED = 'failed'

    STATUS_CHOICES = [
        (STATUS_RUNNING, '运行中'),
        (STATUS_COMPLETED, '已完成'),
        (STATUS_STOPPED, '已停止'),
        (STATUS_FAILED, '失败'),
    ]

    #: 章节概述生成（按幕循环）
    KIND_CHAPTER_SUMMARY = 'chapter_summary'
    #: 章节正文生成（按章循环，起止区间）
    KIND_CHAPTER_CONTENT = 'chapter_content'
    #: 卷大纲生成（JSON 化后按幕循环，暂未启用）
    KIND_VOLUME_PLAN = 'volume_plan'

    TASK_KIND_CHOICES = [
        (KIND_CHAPTER_SUMMARY, '章节概述生成'),
        (KIND_CHAPTER_CONTENT, '章节正文生成'),
        (KIND_VOLUME_PLAN, '卷大纲生成'),
    ]

    CREATED_BY_HUMAN = 'human'
    CREATED_BY_AUTO = 'auto'

    CREATED_BY_CHOICES = [
        (CREATED_BY_HUMAN, '人工发起'),
        (CREATED_BY_AUTO, 'AI 编排'),
    ]

    project = models.ForeignKey(
        'project.ProjectList', on_delete=models.CASCADE,
        related_name='generation_tasks', verbose_name='项目',
    )
    user = models.ForeignKey(
        User, on_delete=models.CASCADE,
        related_name='generation_tasks', verbose_name='用户',
    )
    task_kind = models.CharField(
        max_length=32, choices=TASK_KIND_CHOICES, db_index=True, verbose_name='任务类型',
    )
    #: 唯一约束（同卷 + 同类型）的载体；卷大纲任务与章节任务都会落到具体卷上
    volume = models.ForeignKey(
        'volume.Volume', on_delete=models.CASCADE, null=True, blank=True,
        related_name='generation_tasks', verbose_name='目标卷',
    )
    #: 任务范围（如 {'volume_id': 12, 'act_from': 1, 'act_to': 8} / {'start_chapter': 5, 'end_chapter': 14}）
    scope = models.JSONField(default=dict, help_text='任务范围快照')
    status = models.CharField(
        max_length=20, choices=STATUS_CHOICES, default=STATUS_RUNNING,
        db_index=True, verbose_name='状态',
    )
    #: 进度快照（如 {'done_acts': 3, 'total_acts': 8, 'current_act': 4}）
    progress = models.JSONField(default=dict, blank=True, help_text='进度快照')
    #: 最近一次心跳时间（进度推进时刷新；回收任务据此判死）
    heartbeat_at = models.DateTimeField(null=True, blank=True, verbose_name='最近心跳')
    #: 机器可读的依赖声明（AI 编排用；现在「卷 N 完成才能跑卷 N+1」是为人工约定留的位）
    depends_on = models.JSONField(default=list, blank=True, help_text='依赖的任务 id 列表')
    result = models.JSONField(default=dict, blank=True, help_text='终态结果快照')
    error = models.TextField(blank=True, default='', verbose_name='错误信息')
    stop_reason = models.CharField(max_length=100, blank=True, default='', verbose_name='终止原因')
    celery_task_id = models.CharField(max_length=255, blank=True, default='', verbose_name='Celery 任务 id')
    #: 请求级追踪标识（`agent/trace.py`）：任务创建时从发起请求继承，
    #: Celery worker 侧据此把任务内每次 LLM 调用归到同一个 trace（worker 无 HTTP 上下文）
    trace_id = models.CharField(max_length=36, blank=True, default='', db_index=True, verbose_name='任务标识')
    created_by = models.CharField(max_length=16, choices=CREATED_BY_CHOICES, default=CREATED_BY_HUMAN, verbose_name='发起方')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')
    completed_at = models.DateTimeField(null=True, blank=True, verbose_name='结束时间')

    class Meta:
        db_table = 'generation_task'
        verbose_name = '生成任务'
        verbose_name_plural = '生成任务'
        ordering = ['-created_at']
        constraints = [
            # C10：同卷 + 同类型同时只允许一个 running（R3：开两个标签页并发提交会互相覆盖）
            models.UniqueConstraint(
                fields=['volume', 'task_kind'],
                condition=models.Q(status='running'),
                name='uniq_running_gen_task_per_volume_kind',
            ),
        ]
        indexes = [
            models.Index(fields=['project', 'status'], name='gen_task_project_status_idx'),
        ]

    def __str__(self):
        return f'Task#{self.pk} {self.task_kind} [{self.status}]'


class GenerationTaskEvent(models.Model):
    """任务步骤事件（进度日志 + 存活心跳）

    事件只追加不修改。前端轮询时按 `id` 倒序取最近若干条即可得到「正在做什么」；
    回收任务（`reap_stale_generation_tasks`）以「最新事件时间」判定任务是否僵死
    （Worker 被 kill 时任务不会自己写终态）。
    """

    STEP_PREPARE = 'prepare'
    STEP_ACT = 'act'
    STEP_CHAPTER = 'chapter'
    STEP_FINISH = 'finish'

    STEP_CHOICES = [
        (STEP_PREPARE, '准备'),
        (STEP_ACT, '幕'),
        (STEP_CHAPTER, '章'),
        (STEP_FINISH, '收尾'),
    ]

    STATUS_STARTED = 'started'
    STATUS_DONE = 'done'
    STATUS_FAILED = 'failed'

    STATUS_CHOICES = [
        (STATUS_STARTED, '开始'),
        (STATUS_DONE, '完成'),
        (STATUS_FAILED, '失败'),
    ]

    task = models.ForeignKey(
        GenerationTask, on_delete=models.CASCADE,
        related_name='events', verbose_name='任务',
    )
    step = models.CharField(max_length=20, choices=STEP_CHOICES, verbose_name='步骤')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, verbose_name='步骤状态')
    message = models.CharField(max_length=200, blank=True, default='', help_text='一句话说明')
    detail = models.JSONField(default=dict, blank=True, help_text='步骤附加数据（章节号 / 幕号等）')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'generation_task_event'
        verbose_name = '生成任务步骤事件'
        verbose_name_plural = '生成任务步骤事件'
        ordering = ['id']
        indexes = [
            models.Index(fields=['task', 'id'], name='gen_task_event_task_idx'),
        ]

    def __str__(self):
        return f'Task#{self.task_id} {self.step}[{self.status}]'