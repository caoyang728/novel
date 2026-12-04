"""M2 —— 下游存量数据回填卷版本（D3：能精确定位就精确定位，否则归最新）

依赖顺序：本迁移必须晚于 characters / timeline / graph 三个 AddField 迁移。
"""
from django.db import migrations
from loguru import logger


def backfill_downstream_fk(apps, schema_editor):
    VolumeVersion = apps.get_model('volume', 'VolumeVersion')
    ChapterList = apps.get_model('chapter', 'ChapterList')
    Character = apps.get_model('characters', 'Character')
    CharacterTrajectory = apps.get_model('characters', 'CharacterTrajectory')
    TimelineEvent = apps.get_model('timeline', 'TimelineEvent')
    GraphNode = apps.get_model('graph', 'GraphNode')
    GraphEdge = apps.get_model('graph', 'GraphEdge')

    # 项目 → 「最新未删除卷版本」的 pk（升序遍历，最后写入的即最新）
    latest_by_project = {}
    for vv in VolumeVersion.objects.filter(is_deleted=False).order_by('project_id', 'version'):
        latest_by_project[vv.project_id] = vv.pk

    # 章节 → 卷版本（章节经 volume 间接获得）
    chapter_version = dict(
        ChapterList.objects.filter(volume__volume_version__isnull=False)
        .values_list('id', 'volume__volume_version_id')
    )

    stats = {}

    # 1) TimelineEvent：有 chapter_id 则精确定位，否则归最新
    events = TimelineEvent.objects.filter(volume_version__isnull=True)
    fallback_events = []
    for event in events.only('id', 'project_id', 'chapter_id'):
        vv_id = chapter_version.get(event.chapter_id) if event.chapter_id else None
        if vv_id is None:
            vv_id = latest_by_project.get(event.project_id)
        if vv_id is None:
            continue
        TimelineEvent.objects.filter(pk=event.pk).update(volume_version_id=vv_id)
    stats['TimelineEvent'] = events.count() - len(fallback_events)

    # 2) CharacterTrajectory：chapter_ids 首个可解析章节 → 其卷版本；否则归最新
    trajectories = CharacterTrajectory.objects.filter(volume_version__isnull=True)
    traj_count = 0
    for traj in trajectories.only('id', 'project_id', 'chapter_ids'):
        vv_id = None
        for chapter_id in traj.chapter_ids or []:
            if chapter_id in chapter_version:
                vv_id = chapter_version[chapter_id]
                break
        if vv_id is None:
            vv_id = latest_by_project.get(traj.project_id)
        if vv_id is None:
            continue
        CharacterTrajectory.objects.filter(pk=traj.pk).update(volume_version_id=vv_id)
        traj_count += 1
    stats['CharacterTrajectory'] = traj_count

    # 3) Character：无历史信息 → 项目最新未删除卷版本
    char_count = 0
    for char in Character.objects.filter(volume_version__isnull=True).only('id', 'project_id'):
        vv_id = latest_by_project.get(char.project_id)
        if vv_id is None:
            continue
        Character.objects.filter(pk=char.pk).update(volume_version_id=vv_id)
        char_count += 1
    stats['Character'] = char_count

    # 4) GraphNode：跟随 source Character 的卷版本；无 source → 最新
    char_version = dict(
        Character.objects.filter(volume_version__isnull=False)
        .values_list('id', 'volume_version_id')
    )
    node_count = 0
    for node in GraphNode.objects.filter(volume_version__isnull=True).only(
        'id', 'project_id', 'node_type', 'source_id'
    ):
        vv_id = None
        if node.node_type == 'character' and node.source_id:
            vv_id = char_version.get(node.source_id)
        if vv_id is None:
            vv_id = latest_by_project.get(node.project_id)
        if vv_id is None:
            continue
        GraphNode.objects.filter(pk=node.pk).update(volume_version_id=vv_id)
        node_count += 1
    stats['GraphNode'] = node_count

    # 5) GraphEdge：跟随 source 节点
    node_version = dict(
        GraphNode.objects.filter(volume_version__isnull=False)
        .values_list('id', 'volume_version_id')
    )
    edge_count = 0
    for edge in GraphEdge.objects.filter(volume_version__isnull=True).only('id', 'source_id'):
        vv_id = node_version.get(edge.source_id)
        if vv_id is None:
            continue
        GraphEdge.objects.filter(pk=edge.pk).update(volume_version_id=vv_id)
        edge_count += 1
    stats['GraphEdge'] = edge_count

    logger.info(f'[M2] 下游卷版本回填完成：{stats}')


def noop_reverse(apps, schema_editor):
    """回滚不做数据操作（列删除后数据自然消失）"""
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('volume', '0007_volume_version'),
        ('chapter', '0002_chapterlist_is_deleted_alter_chapterlist_state'),
        ('characters', '0006_character_volume_version'),
        ('timeline', '0003_timelineevent_volume_version'),
        ('graph', '0005_graph_volume_version'),
    ]

    operations = [
        migrations.RunPython(backfill_downstream_fk, noop_reverse),
    ]