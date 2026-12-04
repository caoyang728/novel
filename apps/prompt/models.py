"""apps.prompt 合并模型文件

整合自两个模块：
- PromptRevision：提示词版本快照（只存档，不参与运行时取词）
- 提示词自动优化系统的数据模型（PromptTemplate 已冻结为只读历史表）

设计要点：
- 各 app 的 `prompts.py` 常量是提示词的唯一运行时真源；
  优化结果落库到 PromptRevision，仅供人工复制采纳。
- PromptOptimizationRun / Round / Sample 三层记录优化全过程，便于复盘与对比。
- PromptTemplate 已冻结，不再接受新记录，仅保留以兼容历史数据查询。
"""
from django.contrib.auth import get_user_model
from django.db import models

User = get_user_model()


# ── 提示词版本快照模型 ──────────────────────────────────────────────

class PromptRevision(models.Model):
    """提示词版本快照（同 key 多版本，按 `version` 递增）"""

    SOURCE_MANUAL = 'manual'
    SOURCE_OPTIMIZATION = 'optimization'
    SOURCE_CHOICES = [
        (SOURCE_MANUAL, '手动录入'),
        (SOURCE_OPTIMIZATION, '优化产出'),
    ]

    key = models.CharField(max_length=100, db_index=True, help_text='与注册表 key 一致，如 note.polish')
    version = models.IntegerField(help_text='同 key 递增（含已软删除的版本号，不复用）')

    # 提示词内容
    system_prompt = models.TextField(help_text='System 提示词')
    user_prompt_template = models.TextField(help_text='User 提示词模板')

    # 来源
    source = models.CharField(max_length=20, choices=SOURCE_CHOICES, default=SOURCE_OPTIMIZATION)
    note = models.CharField(max_length=200, blank=True, default='', help_text='本次修改说明')
    score = models.FloatField(default=0, help_text='来自优化流程时带出的评分')
    source_run_id = models.PositiveIntegerField(null=True, blank=True, help_text='优化来源 run id（整数非 FK）')
    source_round = models.IntegerField(null=True, blank=True, help_text='优化来源轮次')

    # 状态
    is_deleted = models.BooleanField(default=False, help_text='软删除标记')

    # 审计与时间
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='+', verbose_name='创建人',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'prompt_revision'
        verbose_name = '提示词版本'
        verbose_name_plural = '提示词版本'
        ordering = ['key', '-version']
        unique_together = [('key', 'version')]

    def __str__(self):
        return f'{self.key} v{self.version}'


# ── 提示词优化系统模型 ──────────────────────────────────────────────

class PromptTemplate(models.Model):
    """优化后的提示词模板（同一 scene 可有多版本）

    ⚠️ **已冻结为只读历史表**：
    写入方已全部迁移到 `PromptRevision`，本表不再接受新记录，
    仅保留以兼容历史数据查询。**不要再新增任何 `PromptTemplate.objects.create` 调用。**
    无「激活 / 生效」语义，故 `is_active` / `applied_at` 字段已移除。
    """

    scene = models.CharField(max_length=50, db_index=True, help_text='关联的场景key，如 chapter_content_generate')
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='prompt_templates', verbose_name='用户')
    version = models.IntegerField(default=1, help_text='版本号，同 scene 递增')

    # 提示词内容
    system_prompt = models.TextField(help_text='优化后的 System Prompt')
    user_prompt_template = models.TextField(help_text='优化后的 User Prompt 模板')

    # 来源
    source_run = models.ForeignKey(
        'PromptOptimizationRun', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='templates', verbose_name='来源运行',
    )
    source_round = models.IntegerField(null=True, blank=True, help_text='来源的轮次')

    # 评分
    score = models.FloatField(default=0, help_text='该版本的评分')

    # 时间
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'prompt_template'
        verbose_name = '提示词模板'
        verbose_name_plural = '提示词模板'
        ordering = ['scene', '-version']
        unique_together = [('user', 'scene', 'version')]

    def __str__(self):
        return f'{self.scene} v{self.version} ({self.score})'


class PromptOptimizationRun(models.Model):
    """优化运行记录（一次完整的优化任务）"""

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

    # 基本信息
    scene = models.CharField(max_length=50, db_index=True, help_text='优化的场景，如 chapter_content_generate')
    project = models.ForeignKey(
        'project.ProjectList', on_delete=models.CASCADE, null=True, blank=True,
        related_name='prompt_optimization_runs', verbose_name='项目',
    )
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='prompt_optimization_runs', verbose_name='用户')

    # 提示词（快照，记录优化开始时的原始提示词）
    original_prompt_system = models.TextField(help_text='原始System Prompt快照')
    original_prompt_user = models.TextField(help_text='原始User Prompt模板快照')

    # 运行参数（sample_count / max_rounds / early_stop_rounds / llm 配置等）
    config = models.JSONField(default=dict, help_text='运行参数快照')

    # 状态
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_RUNNING)
    current_round = models.IntegerField(default=0)
    best_score = models.FloatField(default=0)
    best_round = models.IntegerField(default=0)
    stop_reason = models.CharField(max_length=100, blank=True)

    # token 消耗（累计）
    input_tokens = models.IntegerField(default=0, help_text='累计输入Token')
    output_tokens = models.IntegerField(default=0, help_text='累计输出Token')
    estimated_cost = models.FloatField(default=0, help_text='预估费用（元，按各 LLMConfig 单价累计）')

    # 优化基线来源（Phase 9）
    baseline_revision_id = models.PositiveIntegerField(
        null=True, blank=True,
        help_text='优化基线来源：null=代码版本；非空=该存档版本的 ID（非 FK）',
    )

    # 关联（现在同属一个 app，直接使用类名引用）
    best_template = models.ForeignKey(
        'PromptRevision', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='+', verbose_name='最优模板',
    )

    # 时间
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'prompt_optimization_run'
        verbose_name = '提示词优化运行'
        verbose_name_plural = '提示词优化运行'
        ordering = ['-created_at']

    def __str__(self):
        return f'Run#{self.pk} {self.scene} [{self.status}]'


class PromptOptimizationRound(models.Model):
    """每轮优化记录（一轮 = 一个候选提示词的完整评估）"""

    run = models.ForeignKey(PromptOptimizationRun, on_delete=models.CASCADE, related_name='rounds', verbose_name='运行')
    round_number = models.IntegerField(verbose_name='轮次')

    # 本轮的提示词变体
    prompt_system = models.TextField(help_text='本轮使用的System Prompt')
    prompt_user = models.TextField(help_text='本轮使用的User Prompt模板')
    variant_strategy = models.CharField(max_length=50, blank=True, help_text='变体策略类型')
    variant_analysis = models.TextField(blank=True, help_text='变体分析/自我反思说明')
    optimization_notes = models.TextField(blank=True, help_text='优化说明')
    changes = models.TextField(blank=True, help_text='相比上一版的具体改动')

    # 评分结果
    score_total = models.FloatField(default=0)
    score_content_quality = models.FloatField(default=0)
    score_instruction_follow = models.FloatField(default=0)
    score_consistency = models.FloatField(default=0)
    score_structure = models.FloatField(default=0)
    score_stability = models.FloatField(default=0)

    # 优化反馈
    feedback_summary = models.TextField(blank=True, help_text='评分反馈汇总')

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'prompt_optimization_round'
        verbose_name = '提示词优化轮次'
        verbose_name_plural = '提示词优化轮次'
        ordering = ['round_number']
        unique_together = [('run', 'round_number')]

    def __str__(self):
        return f'Run#{self.run_id} Round{self.round_number} ({self.score_total})'


class PromptOptimizationSample(models.Model):
    """每轮的生成样本"""

    round = models.ForeignKey(PromptOptimizationRound, on_delete=models.CASCADE, related_name='samples', verbose_name='轮次')
    sample_index = models.IntegerField(help_text='样本编号')

    # 输入
    input_context = models.JSONField(default=dict, help_text='输入的上下文数据')

    # 输出
    generated_content = models.TextField(blank=True, default='', help_text='LLM生成的内容')

    # 各LLM评分
    scores = models.JSONField(default=dict, help_text='各LLM的评分详情')

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'prompt_optimization_sample'
        verbose_name = '提示词优化样本'
        verbose_name_plural = '提示词优化样本'
        ordering = ['sample_index']

    def __str__(self):
        return f'Round{self.round_id} Sample{self.sample_index}'


class PromptOptimizationEvent(models.Model):
    """轮内步骤事件（进度可观测 + 存活心跳）

    优化一轮内含多个步骤（生成候选 / 评委选优 / 并发评估），而
    `PromptOptimizationRun.current_round` 只有轮次级粒度，前端轮询时
    轮内是盲区。本表按步骤追加事件，供：

    - 进度展示：前端能拿到「正在生成候选 / 正在评分」这类轮内粒度；
    - 存活心跳：Celery Worker 被杀时任务不会自己写终态，回收任务
      （`reap_stale_runs_task`）以「最新事件时间」判定运行是否已僵死。

    事件只追加不修改。
    """

    STEP_PREPARE = 'prepare'
    STEP_BASELINE = 'baseline'
    STEP_GENERATE = 'generate'
    STEP_JUDGE = 'judge'
    STEP_EVALUATE = 'evaluate'
    STEP_FINISH = 'finish'
    STEP_CHOICES = [
        (STEP_PREPARE, '准备样本'),
        (STEP_BASELINE, '基准评估'),
        (STEP_GENERATE, '生成候选'),
        (STEP_JUDGE, '评委选优'),
        (STEP_EVALUATE, '并发评估'),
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

    run = models.ForeignKey(
        PromptOptimizationRun, on_delete=models.CASCADE,
        related_name='events', verbose_name='运行',
    )
    round_number = models.IntegerField(default=0, help_text='所属轮次（0 = 轮次未定，如准备阶段）')
    step = models.CharField(max_length=20, choices=STEP_CHOICES, verbose_name='步骤')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, verbose_name='步骤状态')
    message = models.CharField(max_length=200, blank=True, default='', help_text='一句话说明')
    detail = models.JSONField(default=dict, blank=True, help_text='步骤附加数据（分数 / 候选数等）')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'prompt_optimization_event'
        verbose_name = '提示词优化步骤事件'
        verbose_name_plural = '提示词优化步骤事件'
        ordering = ['id']
        indexes = [
            models.Index(fields=['run', 'id'], name='prompt_opt_event_run_idx'),
        ]

    def __str__(self):
        return f'Run#{self.run_id} R{self.round_number} {self.step}[{self.status}]'


class PromptStrategyWeight(models.Model):
    """优化策略的元学习权重（plan 12.8）

    以场景为粒度，按「该策略产出的候选是否成为最优轮次」做指数加权（EWMA）：

        weight = α × reward + (1 - α) × weight，reward 取 1 / 0

    权重高 / 低的策略清单会回喂给变体生成 prompt，动态调整各策略的产出份额。
    """

    scene = models.CharField(max_length=50, db_index=True, help_text='关联的场景key')
    strategy = models.CharField(max_length=50, help_text='变体策略枚举 key')
    weight = models.FloatField(default=0.5, help_text='策略权重（EWMA，0~1）')
    trials = models.PositiveIntegerField(default=0, help_text='参与最优评选的运行次数')
    wins = models.PositiveIntegerField(default=0, help_text='成为最优轮次的次数')

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'prompt_strategy_weight'
        verbose_name = '优化策略权重'
        verbose_name_plural = '优化策略权重'
        ordering = ['scene', '-weight']
        unique_together = [('scene', 'strategy')]

    def __str__(self):
        return f'{self.scene}/{self.strategy}={self.weight}'


# ── 测试集模型 ─────────────────────────────────────────────────────


class PromptTestSample(models.Model):
    """提示词测试样例

    每个提示词 key 维护独立的测试集（默认 5 个样例）。
    优化时全量评估所有活跃样例，不使用项目采样。
    项目数据仅用于最终验证（见 D-16 / D-18）。
    """

    key = models.CharField(max_length=128, db_index=True, help_text='提示词 key')
    label = models.CharField(max_length=256, help_text='人类可读标题')
    input_variables = models.JSONField(default=dict, help_text='输入变量键值对')
    is_active = models.BooleanField(default=True, help_text='False = 已淘汰，不参与评估')

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'prompt_test_sample'
        verbose_name = '提示词测试样例'
        verbose_name_plural = '提示词测试样例'
        unique_together = [('key', 'label')]
        ordering = ['key', 'id']

    def __str__(self):
        status = '活跃' if self.is_active else '已淘汰'
        return f'{self.key} / {self.label} [{status}]'
