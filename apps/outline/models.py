from django.db import models
from apps.project.models import ProjectList


class Outline(models.Model):
    """大纲

    身份 = （项目, 世界观锁定版本）+ 版本号：
    - `worldview` 是大纲身份的一部分，一旦有内容即永久固化（无改绑接口）
    - `version=0` 为「世界观槽位行」，承载该 (project, worldview) 下的 AI 对话与聊天历史，
      不出现在版本列表 / 版本下拉中；首次保存时原地升级为项目内下一个全局版本号
    - `worldview` 为 NULL 表示「未绑定（历史）」：项目尚无锁定世界观时的存量大纲，
      只读、可删除、可作复制源，不可继续生成/锁定
    """

    project = models.ForeignKey(ProjectList, on_delete=models.CASCADE, related_name='outlines', verbose_name='项目')
    worldview = models.ForeignKey(
        'worldview.WorldView',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='outlines',
        verbose_name='关联世界观版本',
    )
    version = models.IntegerField(default=1, verbose_name='版本号')
    content = models.TextField(verbose_name='大纲内容')
    is_locked = models.BooleanField(default=False, verbose_name='是否锁定')
    is_deleted = models.BooleanField(default=False, verbose_name='是否删除')
    deleted_at = models.DateTimeField(null=True, blank=True, verbose_name='删除时间')
    last_question = models.TextField(blank=True, default='', verbose_name='最后一条 AI 问题')
    last_options = models.JSONField(default=list, blank=True, verbose_name='最后一条 AI 选项')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='更新时间')

    class Meta:
        db_table = 'outline'
        verbose_name = '大纲'
        verbose_name_plural = '大纲'
        ordering = ['-version']
        constraints = [
            models.UniqueConstraint(
                fields=['project', 'worldview', 'version'],
                condition=models.Q(is_deleted=False),
                nulls_distinct=False,
                name='uq_outline_project_worldview_version',
            ),
        ]

    def __str__(self):
        return f'{self.project.title} - 大纲 v{self.version}'

    @property
    def is_slot(self):
        """是否为世界观槽位行（未升级为正式版本）"""
        return self.version == 0

    @classmethod
    def get_or_create_building(cls, project, worldview=None):
        """获取或创建世界观槽位行（version=0）

        `worldview` 必须是**已锁定**的世界观版本；调用方负责前置校验。
        """
        if worldview is None:
            raise ValueError('创建大纲槽位行必须指定已锁定的世界观版本')
        obj, created = cls.objects.get_or_create(
            project=project,
            worldview=worldview,
            version=0,
            defaults={
                'content': '',
                'is_locked': False,
            }
        )
        return obj

    @classmethod
    def next_version_number(cls, project):
        """项目内下一个全局版本号（跨世界观分组递增，避免各组同名 v1）"""
        latest = cls.objects.filter(project=project, is_deleted=False).order_by('-version').first()
        return (latest.version + 1) if latest and latest.version >= 1 else 1


class OutlineChatHistory(models.Model):
    """大纲聊天历史"""
    ROLE_CHOICES = [
        ('user', '用户'),
        ('assistant', '助手'),
    ]
    outline = models.ForeignKey(Outline, on_delete=models.CASCADE, related_name='chat_histories', verbose_name='所属大纲')
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, verbose_name='角色')
    content = models.TextField(verbose_name='内容')
    is_deleted = models.BooleanField(default=False, verbose_name='是否删除')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='创建时间')

    class Meta:
        db_table = 'outline_chat_history'
        verbose_name = '大纲聊天历史'
        verbose_name_plural = '大纲聊天历史'
        ordering = ['created_at']

    def __str__(self):
        return f'{self.outline.project.title} - {self.role}'
