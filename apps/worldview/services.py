"""
Worldview services - 级联软删除 / 恢复到顶

三锚点（WorldView / Outline / VolumeVersion）唯一存储删除标记（`is_deleted` +
`deleted_at`），下游（卷 / 章节 / 角色 / 时间线 / 图谱）不额外打标，
删除态 = 所属 `VolumeVersion.is_deleted`。

删除（向下传播）：删锚点 → 打标自身 + 全部直接子锚点。
恢复（向上到顶 + 向下直属子）：钉死不变式「不存在祖先已删、后代未删」，
保证未来定时任务 CASCADE 物理删除绝对安全。
"""
from django.utils import timezone
from django.db import transaction
from loguru import logger

from apps.knowledge.services import sync_outline_index, sync_worldview_index

from apps.outline.models import Outline  # noqa: F401 — isinstance 类型判断
from apps.worldview.models import WorldView  # noqa: F401 — isinstance 类型判断


def _now():
    return timezone.now()


@transaction.atomic
def soft_delete_volume_version(volume_version):
    """软删卷版本（下游卷 / 章节 / 角色 / 时间线 / 图谱跟随本实体删除态）"""
    volume_version.is_deleted = True
    volume_version.deleted_at = _now()
    volume_version.save(update_fields=['is_deleted', 'deleted_at', 'updated_at'])
    logger.info(f"[级联软删] 卷版本 v{volume_version.version} 打标删除")


@transaction.atomic
def soft_delete_outline(outline):
    """软删大纲：打标自身 + 其下全部卷版本（连带下游）"""
    from apps.volume.models import VolumeVersion

    now = _now()
    outline.is_deleted = True
    outline.deleted_at = now
    outline.save(update_fields=['is_deleted', 'deleted_at', 'updated_at'])

    VolumeVersion.objects.filter(outline=outline).update(is_deleted=True, deleted_at=now)
    logger.info(f"[级联软删] 大纲 v{outline.version} 及其卷版本打标删除")


@transaction.atomic
def soft_delete_worldview(worldview):
    """软删世界观：打标自身 + 其下全部大纲（连带这些大纲的卷版本）"""
    from apps.outline.models import Outline
    from apps.volume.models import VolumeVersion

    now = _now()
    worldview.is_deleted = True
    worldview.deleted_at = now
    worldview.save(update_fields=['is_deleted', 'deleted_at', 'updated_at'])

    outline_ids = list(
        Outline.objects.filter(worldview=worldview).values_list('pk', flat=True)
    )
    Outline.objects.filter(pk__in=outline_ids).update(is_deleted=True, deleted_at=now)
    if outline_ids:
        VolumeVersion.objects.filter(outline_id__in=outline_ids).update(
            is_deleted=True, deleted_at=now
        )
    logger.info(f"[级联软删] 世界观 v{worldview.version} 及其大纲/卷版本打标删除")


def _clear_flag(obj):
    obj.is_deleted = False
    obj.deleted_at = None
    obj.save(update_fields=['is_deleted', 'deleted_at', 'updated_at'])


@transaction.atomic
def restore_volume_version(volume_version):
    """恢复卷版本：向上清祖先链到顶（卷→大纲→世界观），向下不动（兄弟卷保持删态）"""
    ancestors = []
    outline = volume_version.outline_id and volume_version.outline
    if outline is not None:
        ancestors.append(outline)
        wv = outline.worldview_id and outline.worldview
        if wv is not None:
            ancestors.append(wv)

    _clear_flag(volume_version)
    for anchor in ancestors:
        if anchor.is_deleted:
            _clear_flag(anchor)

    # 恢复后同步索引（仅锁定再入，幂等）
    for anchor in ancestors:
        if isinstance(anchor, WorldView) and anchor.is_locked:
            sync_worldview_index(anchor)
        elif isinstance(anchor, Outline) and anchor.is_locked:
            sync_outline_index(anchor)
    logger.info(f"[级联恢复] 卷版本 v{volume_version.version} 及其祖先链恢复到顶")
    return volume_version


@transaction.atomic
def restore_outline(outline):
    """恢复大纲：向上到顶 + 向下其全部卷版本"""
    from apps.volume.models import VolumeVersion

    if outline.worldview_id and outline.worldview.is_deleted:
        _clear_flag(outline.worldview)
    _clear_flag(outline)
    VolumeVersion.objects.filter(outline=outline).update(is_deleted=False, deleted_at=None)

    if outline.is_locked:
        sync_outline_index(outline)
    if outline.worldview_id and outline.worldview.is_locked:
        sync_worldview_index(outline.worldview)
    logger.info(f"[级联恢复] 大纲 v{outline.version}（向上到顶 + 向下卷版本）")
    return outline


@transaction.atomic
def restore_worldview(worldview):
    """恢复世界观：无祖先；向下全部大纲（连带卷）"""
    from apps.outline.models import Outline
    from apps.volume.models import VolumeVersion

    _clear_flag(worldview)

    outlines = Outline.objects.filter(worldview=worldview)
    outline_ids = list(outlines.values_list('pk', flat=True))
    outlines.update(is_deleted=False, deleted_at=None)
    if outline_ids:
        VolumeVersion.objects.filter(outline_id__in=outline_ids).update(
            is_deleted=False, deleted_at=None
        )

    if worldview.is_locked:
        sync_worldview_index(worldview)
    for oid in outline_ids:
        o = Outline.objects.filter(pk=oid).first()
        if o is not None and o.is_locked:
            sync_outline_index(o)
    logger.info(f"[级联恢复] 世界观 v{worldview.version}（向下大纲/卷版本）")
    return worldview