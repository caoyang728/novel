"""
Django Signals - 索引的「删除」兜底

触发职责划分（主动触发方案）：
- **本模块只负责删除**：硬删（`post_delete`）+ 软删（`post_save` 内按标记分流）
- **索引由写入方显式触发**，统一走 `apps/knowledge/services.py`

为什么删除必须靠信号：删除路径分散且常有级联（删项目 / 删卷），
写入方无法逐一覆盖，`post_delete` 是唯一可靠的兜底点。

在模型保存/删除时提交 Celery 异步任务更新 pgvector（若 broker 不可用则降级同步）。
不再使用后台线程：因为 gunicorn 下线程共享连接池可能泄漏，Celery 自带 retry/监控更稳。
"""
from django.db.models.signals import post_save, post_delete
from django.dispatch import receiver
from loguru import logger

from . import tasks as _tasks


# ====================================================================
# 章节
# ====================================================================
@receiver(post_save, sender='chapter.ChapterList')
def on_chapter_saved(sender, instance, created, **kwargs):  # noqa: ARG001
    """只处理软删除；正文索引由写入方显式触发（services.sync_chapter_index）

    注意：概述阶段（无正文）、标题 / 状态 / 序号变更都不在此处触发索引。
    """
    if instance.is_deleted:
        _tasks._enqueue(_tasks.delete_chapter_task, instance.pk)


@receiver(post_delete, sender='chapter.ChapterList')
def on_chapter_deleted(sender, instance, **kwargs):  # noqa: ARG001
    _tasks._enqueue(_tasks.delete_chapter_task, instance.pk)


# ====================================================================
# 角色
# ====================================================================
@receiver(post_save, sender='characters.Character')
def on_character_saved(sender, instance, created, **kwargs):  # noqa: ARG001
    """只处理软删除；其余变更由写入方显式触发（services.sync_character_index）

    `dynamic_states` 变更既不进向量也不进图谱，本层不再做任何索引触发。
    """
    if instance.is_deleted:
        _tasks._enqueue(_tasks.delete_character_task, instance.pk)


@receiver(post_delete, sender='characters.Character')
def on_character_deleted(sender, instance, **kwargs):  # noqa: ARG001
    _tasks._enqueue(_tasks.delete_character_task, instance.pk)


# ====================================================================
# 大纲
# ====================================================================
@receiver(post_save, sender='outline.Outline')
def on_outline_saved(sender, instance, created, **kwargs):  # noqa: ARG001
    """只处理软删除；定稿 / 取消定稿由写入方显式触发（services.sync_outline_index）"""
    if instance.is_deleted:
        _tasks._enqueue(_tasks.delete_outline_task, instance.pk)


@receiver(post_delete, sender='outline.Outline')
def on_outline_deleted(sender, instance, **kwargs):  # noqa: ARG001
    _tasks._enqueue(_tasks.delete_outline_task, instance.pk)


# ====================================================================
# 世界观
# ====================================================================
@receiver(post_save, sender='worldview.WorldView')
def on_worldview_saved(sender, instance, created, **kwargs):  # noqa: ARG001
    """只处理软删除；定稿 / 内容变更由写入方显式触发（services.sync_worldview_index）"""
    if instance.is_deleted:
        _tasks._enqueue(_tasks.delete_worldview_task, instance.pk)


@receiver(post_delete, sender='worldview.WorldView')
def on_worldview_deleted(sender, instance, **kwargs):  # noqa: ARG001
    _tasks._enqueue(_tasks.delete_worldview_task, instance.pk)


# ====================================================================
# 时间线事件
# ====================================================================
@receiver(post_save, sender='timeline.TimelineEvent')
def on_timeline_event_saved(sender, instance, created, **kwargs):  # noqa: ARG001
    """只处理停用；新建 / 更新由写入方显式触发（services.sync_timeline_event_index）"""
    if not instance.is_active:
        _tasks._enqueue(_tasks.delete_timeline_event_task, instance.pk)


@receiver(post_delete, sender='timeline.TimelineEvent')
def on_timeline_event_deleted(sender, instance, **kwargs):  # noqa: ARG001
    _tasks._enqueue(_tasks.delete_timeline_event_task, instance.pk)
