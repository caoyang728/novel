"""
Django Signals - 角色变更时清理图谱

触发职责划分（主动触发方案）：
- **本模块只负责删除**：硬删（`post_delete`）+ 软删（`post_save` 内按 `is_deleted` 分流）
- **图谱同步由写入方显式触发**，统一走 `apps/knowledge/services.py`
  （`sync_character_index` / `sync_characters_bulk` / `sync_timeline_event_index`）

为什么删除必须靠信号：删除路径分散且常有级联，`post_delete` 是唯一可靠的兜底点。
"""
from django.db.models.signals import post_save, post_delete
from django.dispatch import receiver
from loguru import logger

from . import tasks as _tasks


@receiver(post_save, sender='characters.Character')
def on_character_saved(sender, instance, created, **kwargs):
    """角色软删除 → 删图谱节点；其余变更由写入方显式触发同步"""
    if instance.is_deleted:
        _tasks._enqueue(_tasks.delete_character_task, instance.pk)


@receiver(post_delete, sender='characters.Character')
def on_character_deleted(sender, instance, **kwargs):
    """角色硬删除时：删除图谱节点"""
    _tasks._enqueue(_tasks.delete_character_task, instance.pk)
