from django.db import models
from apps.project.models import ProjectList
from apps.outline.models import Outline


class VolumeVersion(models.Model):
    """卷版本 —— 一个「故事编排方案」的载体

    身份 = (项目, version)，绑定一条大纲版本。下游数据（角色 / 时间线 / 轨迹 /
    图谱）统一挂到本实体，形成单外键的树状结构；挂本实体即间接挂大纲版本。
    """

    project = models.ForeignKey(ProjectList, on_delete=models.CASCADE, related_name='volume_versions', verbose_name='项目')
    outline = models.ForeignKey(Outline, on_delete=models.CASCADE, related_name='volume_versions', verbose_name='关联大纲')
    version = models.PositiveIntegerField(verbose_name='版本号')
    is_deleted = models.BooleanField(default=False, db_index=True, verbose_name='是否删除')
    deleted_at = models.DateTimeField(null=True, blank=True, verbose_name='删除时间')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')

    class Meta:
        db_table = 'volume_version'
        verbose_name = '卷版本'
        verbose_name_plural = '卷版本'
        ordering = ['-version']
        constraints = [
            models.UniqueConstraint(
                fields=['project', 'version'], condition=models.Q(is_deleted=False), name='uq_volume_version_project_version',
            ),
        ]

    def __str__(self):
        return f'{self.project.title} - 卷版本 v{self.version}'


class Volume(models.Model):
    """卷 - 归属于某个卷版本（VolumeVersion）"""
    project = models.ForeignKey(ProjectList, on_delete=models.CASCADE, related_name='volumes', verbose_name='项目')
    volume_version = models.ForeignKey(VolumeVersion, on_delete=models.CASCADE, related_name='volumes', verbose_name='所属卷版本')
    volume_number = models.IntegerField(verbose_name='卷号')
    title = models.CharField(max_length=255, verbose_name='卷标题')
    summary = models.TextField(blank=True, verbose_name='卷摘要')
    content = models.TextField(blank=True, default='', verbose_name='卷大纲')
    #: 卷大纲结构化真源（E2）：结构见 plan 12.3；`content` 降级为 plan 的 Markdown 渲染快照，
    #: 由后端在保存 plan 时生成，前端只读（不开放独立写入路径，见风险 R9）。
    plan = models.JSONField(default=dict, blank=True, verbose_name='卷大纲结构化数据')
    chapter_count = models.IntegerField(default=0, verbose_name='预估章节数')
    #: Phase 1（卷结构分析）落库的**预估区间**（±20%，由后端按预估章数派生）。
    #: Phase 2「看着剧情定稿」时，定稿章数必须落在 `[min, max]` 内。
    #: 仅作 Phase 1 的快照——定稿写回 `chapter_count` 后**不重算**（重算即自证无约束）；
    #: 手工新建的空白卷无预估，置 NULL 表示「无区间约束」。
    chapter_budget_min = models.IntegerField(null=True, blank=True, default=None, verbose_name='预估章数下限')
    chapter_budget_max = models.IntegerField(null=True, blank=True, default=None, verbose_name='预估章数上限')
    is_locked = models.BooleanField(default=False, verbose_name='是否锁定（定稿）')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')

    class Meta:
        db_table = 'volume'
        verbose_name = '卷'
        verbose_name_plural = '卷'
        unique_together = [('volume_version', 'volume_number')]
        ordering = ['volume_version__version', 'volume_number']

    def __str__(self):
        return f'{self.project.title} - V{self.volume_version.version} 第{self.volume_number}卷 {self.title}'