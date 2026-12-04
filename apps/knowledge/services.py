"""知识库索引的显式触发入口（主动触发方案）

触发职责划分：

- **信号只负责「删除」**：硬删走 `post_delete`，软删在 `post_save` 内分流
  （见 `apps/knowledge/signals.py`、`apps/graph/signals.py`）
- **索引一律由写入方显式触发**：内容变更后调用本模块，收口到一处便于审查与测试

每个 `sync_*` 函数内部按对象当前状态决定「建索引」还是「清索引」，
调用方无需自己判断。**只在与索引文本相关的字段变更时调用**：

| 模型 | 应调用（内容变更） | 不应调用 |
|------|------------------|---------|
| ChapterList | `content` 写入 | 标题 / summary / status / state(lock,publish,archive) |
| Character | name / role_type / gender / age / identity / faction / content / relationships | `dynamic_states` |
| WorldView | `content`、锁定状态变更 | 未锁定的逐轮 patch |
| Outline | `content`、锁定状态变更 | 槽位行（`version=0`）的保存 |
| TimelineEvent | 标题 / 描述 / 时间 / 地点 / `characters`(M2M) | — |

> Volume 与 Note **不参与向量检索**，故无对应入口。
"""
from . import tasks as _tasks


# ================================================================
# 章节
# ================================================================
def sync_chapter_index(chapter):
    """章节索引同步：有正文且未软删 → 建索引；否则清空

    索引文本只取正文，因此仅修改标题 / 概述 / 状态时**不要**调用本函数。
    """
    if chapter.is_deleted or not (chapter.content or '').strip():
        _tasks._enqueue(_tasks.delete_chapter_task, chapter.pk)
        return
    _tasks._enqueue(_tasks.index_chapter_task, chapter.pk)


# ================================================================
# 角色（知识库 + 图谱一起同步）
# ================================================================
def sync_character_index(character):
    """角色索引同步：软删 → 清索引；否则重建知识库索引 + 图谱节点

    `dynamic_states` 不在索引文本也不在图谱属性中，因此仅更新动态状态时
    **不要**调用本函数（应改用 `QuerySet.update` 直接绕过信号）。
    """
    from apps.graph.tasks import delete_character_task, sync_character_task

    if character.is_deleted:
        # 知识库与图谱一起下线：走 QuerySet.update 的软删不会触发 post_save，
        # 因此这里同时补图谱删除，保证两条存储同步清理
        _tasks._enqueue(_tasks.delete_character_task, character.pk)
        _tasks._enqueue(delete_character_task, character.pk)
        return
    _tasks._enqueue(_tasks.index_character_task, character.pk)
    _tasks._enqueue(sync_character_task, character.pk)


def sync_characters_delete_bulk(character_ids):
    """批量清理角色索引（软删走 QuerySet.update、信号不触发时的兜底）

    与 `sync_characters_bulk` 的区别：本函数**只做删除**，不会重建图谱节点，
    因此可安全用于「批量软删」场景。
    """
    from apps.graph.tasks import delete_character_task

    if not character_ids:
        return
    for cid in character_ids:
        _tasks._enqueue(_tasks.delete_character_task, cid)
        _tasks._enqueue(delete_character_task, cid)


# ================================================================
# 世界观
# ================================================================
def sync_worldview_index(worldview):
    """世界观索引同步：仅「已定稿且未删除」入向量库，其余情况清索引"""
    if worldview.is_locked and not worldview.is_deleted:
        _tasks._enqueue(_tasks.index_worldview_task, worldview.pk)
    else:
        _tasks._enqueue(_tasks.delete_worldview_task, worldview.pk)


# ================================================================
# 大纲
# ================================================================
def sync_outline_index(outline):
    """大纲索引同步：仅「已定稿且未删除」入向量库，其余情况清索引"""
    if outline.is_locked and not outline.is_deleted:
        _tasks._enqueue(_tasks.index_outline_task, outline.pk)
    else:
        _tasks._enqueue(_tasks.delete_outline_task, outline.pk)


def delete_outlines_index(outline_ids):
    """批量清理大纲向量（例如定稿切换到新版本时，旧定稿需同步下线）"""
    for oid in outline_ids or []:
        _tasks._enqueue(_tasks.delete_outline_task, oid)


# ================================================================
# 时间线事件
# ================================================================
def sync_timeline_event_index(event_id: int):
    """时间线事件索引同步：知识库索引 + 图谱同步（均异步）

    索引文本依赖 M2M `characters`，必须在 `characters.set()` **之后**调用。
    """
    from apps.graph.tasks import sync_timeline_event_task

    _tasks._enqueue(_tasks.index_timeline_event_task, event_id)
    _tasks._enqueue(sync_timeline_event_task, event_id)


def sync_timeline_events_bulk(event_ids):
    """批量同步时间线事件：知识库批量索引 + 图谱批量同步"""
    from apps.graph.tasks import sync_timeline_events_bulk_task

    if not event_ids:
        return
    _tasks._enqueue(_tasks.index_timeline_events_bulk_task, list(event_ids))
    _tasks._enqueue(sync_timeline_events_bulk_task, list(event_ids))


def sync_timeline_event_delete(event_id: int):
    """时间线事件下线：知识库向量 + 图谱节点一起清理

    事件硬删除只走 knowledge 的 `post_delete` 信号，图谱侧没有对应信号
    （图谱事件删除只在显式触发中发生），因此这里统一补上两边。
    """
    from apps.graph.tasks import delete_timeline_event_task

    _tasks._enqueue(_tasks.delete_timeline_event_task, event_id)
    _tasks._enqueue(delete_timeline_event_task, event_id)


# ================================================================
# 角色轨迹（图谱 trajectory 边）
# ================================================================
def sync_character_trajectories(project_id: int, character_ids):
    """角色轨迹变更：按角色增量重建图谱 trajectory 边

    图谱侧没有 `CharacterTrajectory` 的信号，若不显式触发，图谱上的轨迹边会长期停留在
    上一次 `rebuild_graph` 的快照。轨迹边是「角色 -> 自身」的自环边，
    按角色粒度重建的成本远低于全项目重建（见 `GraphService.build_trajectories_for_characters`）。
    """
    from apps.graph.tasks import rebuild_character_trajectories_task

    ids = [cid for cid in (character_ids or []) if cid]
    if not ids:
        return
    _tasks._enqueue(rebuild_character_trajectories_task, project_id, ids)


# ================================================================
# 项目级（软删项目时清空向量 + 图谱）
# ================================================================
def delete_project_stores(project_id: int):
    """项目软删：清空该项目的向量库与知识图谱

    项目软删走 `is_deleted=True`（对象仍在库中），而 `KnowledgeVector` / `GraphNode` /
    `GraphEdge` 的真实外键 ON DELETE CASCADE **只对硬删生效** → 不显式清理则长期残留。
    """
    from apps.graph.tasks import delete_project_graph_task

    _tasks._enqueue(_tasks.delete_project_knowledge_task, project_id)
    _tasks._enqueue(delete_project_graph_task, project_id)


def delete_volume_version_stores(chapter_ids, character_ids, timeline_event_ids):
    """卷版本**物理删除**时清理其下游对象的向量与图谱

    卷版本硬删只对 `GraphNode` / `GraphEdge`（真实外键 ON DELETE CASCADE）自动生效；
    `KnowledgeVector` 的唯一真实外键是 `project`，不显式清理会长期残留。
    本函数投递的 task 在对象已不存在时会退化为按 metadata 清理（见 `tasks.py`），
    因此**与「先删对象还是先投递」的顺序无关**。

    TODO(回收站): 卷版本物理删除的清理范围须与世界观 / 大纲 / 卷版本三锚点的级联
      软删规则保持一致——软删阶段刻意不清索引（保证恢复后下游数据完整可查），
      清理只发生在犹豫期满后的物理删除。若后续引入「犹豫期满自动物理删除」的定时
      任务，必须复用同一套清理逻辑。
    """
    # 角色：知识库 + 图谱一起下线（复用既有批量封装）
    sync_characters_delete_bulk(character_ids)
    # 章节：仅知识库（章节不参与图谱）
    for cid in chapter_ids or []:
        _tasks._enqueue(_tasks.delete_chapter_task, cid)
    # 时间线事件：知识库向量 + 图谱节点一起清理（复用既有封装）
    for eid in timeline_event_ids or []:
        sync_timeline_event_delete(eid)


# ================================================================
# 角色批量（章节生成等批量路径专用）
# ================================================================
def sync_characters_bulk(character_ids):
    """批量同步角色：知识库批量索引 + 图谱批量同步"""
    from apps.graph.tasks import sync_characters_bulk_task

    if not character_ids:
        return
    _tasks._enqueue(_tasks.index_characters_bulk_task, list(character_ids))
    _tasks._enqueue(sync_characters_bulk_task, list(character_ids))
