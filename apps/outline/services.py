"""
Outline services - 大纲业务逻辑

当前仅承载「清理非主线大纲版本」：物理删除项目内除指定大纲外的全部大纲版本
及其下游数据（卷版本 → 卷 → 章节 / 角色 / 时间线 / 图谱）。
世界观版本不在删除范围内。
"""
from loguru import logger
from django.db import transaction

from apps.outline.models import Outline
from apps.volume.models import VolumeVersion, Volume
from apps.chapter.models import ChapterList
from apps.characters.models import Character, CharacterTrajectory
from apps.timeline.models import TimelineEvent
from apps.graph.models import GraphNode, GraphEdge


class OutlineService:
    """大纲服务"""

    @staticmethod
    def _count_downstream(volume_version_ids):
        """统计一组卷版本下的下游数据量（供清理前预览）"""
        return {
            'volume_version_count': len(volume_version_ids),
            'volume_count': Volume.objects.filter(
                volume_version_id__in=volume_version_ids
            ).count(),
            'chapter_count': ChapterList.objects.filter(
                volume__volume_version_id__in=volume_version_ids
            ).count(),
            'character_count': Character.objects.filter(
                volume_version_id__in=volume_version_ids
            ).count(),
            'trajectory_count': CharacterTrajectory.objects.filter(
                volume_version_id__in=volume_version_ids
            ).count(),
            'timeline_event_count': TimelineEvent.objects.filter(
                volume_version_id__in=volume_version_ids
            ).count(),
            'graph_node_count': GraphNode.objects.filter(
                volume_version_id__in=volume_version_ids
            ).count(),
            'graph_edge_count': GraphEdge.objects.filter(
                volume_version_id__in=volume_version_ids
            ).count(),
        }

    @staticmethod
    def get_cleanup_targets(project, keep_outline_id):
        """列出「清理非主线大纲版本」将物理删除的大纲及其下游数据量

        范围：项目内全部未删除的**正式版本**（`version >= 1`），排除
        `keep_outline_id` 指定的当前大纲。跨世界观生效（其它世界观下的大纲同样在
        清理范围内），但世界观本身不动。

        槽位行（`version=0`，世界观草稿 / 对话载体）不属于「版本」，不参与清理，
        避免误删当前世界观的进行中草稿与聊天历史。

        返回 `(keep, targets)`；`keep_outline_id` 无效时返回 `(None, [])`。
        """
        keep = Outline.objects.filter(
            pk=keep_outline_id, project=project, is_deleted=False
        ).first()
        if keep is None:
            return None, []
        targets = []
        for outline in Outline.objects.filter(
            project=project, is_deleted=False, version__gte=1
        ).exclude(pk=keep.pk).select_related('worldview').order_by('-version'):
            vv_ids = list(
                VolumeVersion.objects.filter(
                    outline=outline, is_deleted=False
                ).values_list('pk', flat=True)
            )
            entry = {
                'id': outline.pk,
                'version': outline.version,
                'is_locked': outline.is_locked,
                'worldview_version': outline.worldview.version if outline.worldview else None,
            }
            entry.update(OutlineService._count_downstream(vv_ids))
            targets.append(entry)
        return keep, targets

    @staticmethod
    @transaction.atomic
    def cleanup_versions(project, keep_outline_id):
        """物理删除非主线大纲版本及其全部下游数据（不可恢复）

        删除顺序（`VolumeVersion.outline` 为 `PROTECT`，必须先删卷版本）：
        1. 卷版本（含软删记录，否则 `PROTECT` 会拦住大纲删除）
           → `CASCADE` 带走卷 / 章节 / 角色 / 轨迹 / 时间线 / 图谱节点与边
        2. 大纲 → `CASCADE` 带走大纲聊天历史；`worldview` 为 `PROTECT`，世界观不受影响

        返回被删除的大纲版本号列表。
        """
        keep, targets = OutlineService.get_cleanup_targets(project, keep_outline_id)
        if keep is None:
            return []

        target_ids = [t['id'] for t in targets]
        versions = [t['version'] for t in targets]

        VolumeVersion.objects.filter(outline_id__in=target_ids).delete()
        Outline.objects.filter(pk__in=target_ids).delete()

        logger.info(
            f"[大纲清理] 项目 {project.pk} 物理删除大纲版本：{versions}"
            f"（保留 v{keep.version}，含下游数据，世界观不受影响）"
        )
        return versions
