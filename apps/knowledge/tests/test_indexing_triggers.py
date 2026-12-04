"""
主动触发方案 - 索引触发链路测试

覆盖范围：
- `knowledge/services.py`：各 `sync_*` 在「应索引 / 应清索引」两种状态下的任务分发
- `knowledge/signals.py`：信号只负责删除（软删 + 硬删），内容变更不再触发索引
- `knowledge/tasks.py`：新增任务 + `delete_*` 的对象不存在时按元数据兜底
- `knowledge/indexer.py`：批量方法、`delete_by_metadata`、`_format_event_text`

运行命令:
    python manage.py test apps.knowledge.tests.test_indexing_triggers --keepdb
"""
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.test import TestCase

from apps.knowledge import tasks as knowledge_tasks
from apps.knowledge.indexer import KnowledgeIndexer
from apps.knowledge.models import KnowledgeVector
from apps.knowledge.retriever import INDEXED_DOC_TYPES, KnowledgeRetriever
from apps.knowledge.services import (
    delete_outlines_index,
    delete_project_stores,
    delete_volume_version_stores,
    sync_chapter_index,
    sync_character_index,
    sync_character_trajectories,
    sync_characters_bulk,
    sync_characters_delete_bulk,
    sync_outline_index,
    sync_timeline_event_delete,
    sync_timeline_event_index,
    sync_timeline_events_bulk,
    sync_worldview_index,
)
from apps.project.models import ProjectList

EMBEDDING_DIM = 1024


def _fake_embedding(seed=0.1):
    """构造固定维度的假向量"""
    return [seed] * EMBEDDING_DIM


class _FakeEmbedder:
    """测试用 Embedder：不发起任何网络请求"""

    def embed(self, text):
        return _fake_embedding()

    def embed_batch(self, texts):
        return [_fake_embedding() for _ in texts]


def _patch_embedder():
    """统一打桩 EmbedderFactory，避免测试触达真实 embedding 服务"""
    return patch(
        'apps.knowledge.indexer.EmbedderFactory.create',
        return_value=_FakeEmbedder(),
    )


def _patch_retriever_embedder():
    """检索侧的打桩目标与索引侧不同，需单独打桩"""
    return patch(
        'apps.knowledge.retriever.EmbedderFactory.create',
        return_value=_FakeEmbedder(),
    )


def _create_user(username='index_user', password='pass12345'):
    return User.objects.create_user(username=username, password=password)


def _create_project(user, title='触发测试项目'):
    return ProjectList.objects.create(user=user, title=title, genre='xuanhuan')


def _create_outline(project, version=1, content='大纲内容', is_locked=False, is_deleted=False):
    from apps.outline.models import Outline
    return Outline.objects.create(
        project=project, version=version, content=content,
        is_locked=is_locked, is_deleted=is_deleted,
    )


def _create_volume(project, outline, volume_number=1, content='卷内容'):
    from apps.volume.tests.factory import make_volume
    return make_volume(
        project, outline, version=1, volume_number=volume_number,
        title=f'第{volume_number}卷', content=content,
    )


def _create_chapter(volume, chapter_number=1, content='章节正文', is_deleted=False):
    from apps.chapter.models import ChapterList
    return ChapterList.objects.create(
        volume=volume, chapter_number=chapter_number,
        title=f'第{chapter_number}章', content=content, is_deleted=is_deleted,
    )


def _create_character(project, name='林风', is_deleted=False):
    from apps.characters.models import Character
    return Character.objects.create(project=project, name=name, is_deleted=is_deleted)


def _create_worldview(project, version=1, content='世界观内容', is_locked=False, is_deleted=False):
    from apps.worldview.models import WorldView
    return WorldView.objects.create(
        project=project, version=version, content=content,
        is_locked=is_locked, is_deleted=is_deleted,
    )


def _create_event(project, title='某事件', is_active=True):
    from apps.timeline.models import TimelineEvent
    return TimelineEvent.objects.create(
        project=project, title=title, description='事件描述',
        start_year=1, is_active=is_active,
    )


def _create_note(user, project, title='随手记', content='一些灵感', is_deleted=False):
    from apps.note.models import Note
    return Note.objects.create(
        user=user, project=project, title=title, content=content, is_deleted=is_deleted,
    )


class KnowledgeServicesTest(TestCase):
    """显式触发入口的分发逻辑"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.outline = _create_outline(self.project)
        self.volume = _create_volume(self.project, self.outline)

        patcher = patch('apps.knowledge.tasks._enqueue')
        self.enqueue = patcher.start()
        self.addCleanup(patcher.stop)

    def _called_tasks(self):
        """取出本次 enqueue 调用的第一个参数（任务函数）"""
        return [c.args[0] for c in self.enqueue.call_args_list]

    # ---------------- 章节 ----------------

    def test_sync_chapter_index_with_content(self):
        """有正文且未删除 → 建索引"""
        chapter = _create_chapter(self.volume, content='有正文')
        self.enqueue.reset_mock()
        sync_chapter_index(chapter)
        self.assertEqual(self._called_tasks(), [knowledge_tasks.index_chapter_task])

    def test_sync_chapter_index_empty_content(self):
        """无正文 → 清索引"""
        chapter = _create_chapter(self.volume, content='')
        self.enqueue.reset_mock()
        sync_chapter_index(chapter)
        self.assertEqual(self._called_tasks(), [knowledge_tasks.delete_chapter_task])

    def test_sync_chapter_index_soft_deleted(self):
        """软删状态 → 清索引"""
        chapter = _create_chapter(self.volume, content='有正文', is_deleted=True)
        self.enqueue.reset_mock()
        sync_chapter_index(chapter)
        self.assertEqual(self._called_tasks(), [knowledge_tasks.delete_chapter_task])

    # ---------------- 角色 ----------------

    def test_sync_character_index_normal(self):
        """正常角色 → 知识库索引 + 图谱同步"""
        from apps.graph.tasks import sync_character_task
        character = _create_character(self.project)
        self.enqueue.reset_mock()
        sync_character_index(character)
        self.assertEqual(
            self._called_tasks(),
            [knowledge_tasks.index_character_task, sync_character_task],
        )

    def test_sync_character_index_deleted(self):
        """软删角色 → 知识库 + 图谱一起下线"""
        from apps.graph.tasks import delete_character_task
        character = _create_character(self.project, is_deleted=True)
        self.enqueue.reset_mock()
        sync_character_index(character)
        self.assertEqual(
            self._called_tasks(),
            [knowledge_tasks.delete_character_task, delete_character_task],
        )

    def test_sync_characters_delete_bulk(self):
        """批量软删 → 只删不建"""
        from apps.graph.tasks import delete_character_task
        c1 = _create_character(self.project, name='甲')
        c2 = _create_character(self.project, name='乙')
        self.enqueue.reset_mock()
        sync_characters_delete_bulk([c1.pk, c2.pk])
        tasks = self._called_tasks()
        self.assertEqual(len(tasks), 4)
        self.assertNotIn(knowledge_tasks.index_character_task, tasks)
        self.assertIn(delete_character_task, tasks)

    def test_sync_characters_delete_bulk_empty(self):
        """空列表不提交任务"""
        self.enqueue.reset_mock()
        sync_characters_delete_bulk([])
        self.enqueue.assert_not_called()

    # ---------------- 世界观 ----------------

    def test_sync_worldview_index_finalized(self):
        """已定稿且未删除 → 建索引"""
        worldview = _create_worldview(self.project, is_locked=True)
        self.enqueue.reset_mock()
        sync_worldview_index(worldview)
        self.assertEqual(self._called_tasks(), [knowledge_tasks.index_worldview_task])

    def test_sync_worldview_index_draft(self):
        """未定稿 → 清索引"""
        worldview = _create_worldview(self.project, is_locked=False)
        self.enqueue.reset_mock()
        sync_worldview_index(worldview)
        self.assertEqual(self._called_tasks(), [knowledge_tasks.delete_worldview_task])

    def test_sync_worldview_index_deleted(self):
        """已删除 → 清索引（即使 is_locked=True）"""
        worldview = _create_worldview(self.project, is_locked=True, is_deleted=True)
        self.enqueue.reset_mock()
        sync_worldview_index(worldview)
        self.assertEqual(self._called_tasks(), [knowledge_tasks.delete_worldview_task])

    # ---------------- 大纲 ----------------

    def test_sync_outline_index_finalized(self):
        """已定稿 → 建索引"""
        outline = _create_outline(self.project, version=2, is_locked=True)
        self.enqueue.reset_mock()
        sync_outline_index(outline)
        self.assertEqual(self._called_tasks(), [knowledge_tasks.index_outline_task])

    def test_sync_outline_index_draft(self):
        """构建中版本 → 清索引"""
        outline = _create_outline(self.project, version=3)
        self.enqueue.reset_mock()
        sync_outline_index(outline)
        self.assertEqual(self._called_tasks(), [knowledge_tasks.delete_outline_task])

    def test_delete_outlines_index(self):
        """批量清理旧定稿向量"""
        self.enqueue.reset_mock()
        delete_outlines_index([1, 2])
        self.assertEqual(self._called_tasks(), [knowledge_tasks.delete_outline_task] * 2)

    def test_delete_outlines_index_empty(self):
        """空列表不提交任务"""
        self.enqueue.reset_mock()
        delete_outlines_index([])
        self.enqueue.assert_not_called()

    # ---------------- 时间线事件 ----------------

    def test_sync_timeline_event_index(self):
        """事件保存 → 知识库 + 图谱双任务"""
        from apps.graph.tasks import sync_timeline_event_task
        event = _create_event(self.project)
        self.enqueue.reset_mock()
        sync_timeline_event_index(event.pk)
        self.assertEqual(
            self._called_tasks(),
            [knowledge_tasks.index_timeline_event_task, sync_timeline_event_task],
        )

    def test_sync_timeline_events_bulk(self):
        """批量事件 → 两个批量任务"""
        from apps.graph.tasks import sync_timeline_events_bulk_task
        self.enqueue.reset_mock()
        sync_timeline_events_bulk([1, 2, 3])
        self.assertEqual(
            self._called_tasks(),
            [knowledge_tasks.index_timeline_events_bulk_task, sync_timeline_events_bulk_task],
        )

    def test_sync_timeline_events_bulk_empty(self):
        """空列表不提交任务"""
        self.enqueue.reset_mock()
        sync_timeline_events_bulk([])
        self.enqueue.assert_not_called()

    def test_sync_timeline_event_delete(self):
        """事件删除 → 知识库 + 图谱一起清理"""
        from apps.graph.tasks import delete_timeline_event_task
        self.enqueue.reset_mock()
        sync_timeline_event_delete(7)
        self.assertEqual(
            self._called_tasks(),
            [knowledge_tasks.delete_timeline_event_task, delete_timeline_event_task],
        )

    def test_sync_characters_bulk(self):
        """批量角色 → 知识库 + 图谱批量任务"""
        from apps.graph.tasks import sync_characters_bulk_task
        self.enqueue.reset_mock()
        sync_characters_bulk([1, 2])
        self.assertEqual(
            self._called_tasks(),
            [knowledge_tasks.index_characters_bulk_task, sync_characters_bulk_task],
        )

    def test_sync_characters_bulk_empty(self):
        """空列表不提交任务"""
        self.enqueue.reset_mock()
        sync_characters_bulk([])
        self.enqueue.assert_not_called()

    # ---------------- 角色轨迹 ----------------

    def test_sync_character_trajectories(self):
        """轨迹变更 → 按角色增量重建图谱 trajectory 边"""
        from apps.graph.tasks import rebuild_character_trajectories_task
        self.enqueue.reset_mock()
        sync_character_trajectories(self.project.pk, [1, 2])
        self.assertEqual(self._called_tasks(), [rebuild_character_trajectories_task])
        self.assertEqual(self.enqueue.call_args.args[1:], (self.project.pk, [1, 2]))

    def test_sync_character_trajectories_empty(self):
        """空角色列表不提交任务"""
        self.enqueue.reset_mock()
        sync_character_trajectories(self.project.pk, [])
        self.enqueue.assert_not_called()

    # ---------------- 项目级 ----------------

    def test_delete_project_stores(self):
        """项目软删 → 向量库与图谱一起清理（外键 CASCADE 只对硬删生效）"""
        from apps.graph.tasks import delete_project_graph_task

        self.enqueue.reset_mock()
        delete_project_stores(self.project.pk)
        self.assertEqual(
            self._called_tasks(),
            [knowledge_tasks.delete_project_knowledge_task, delete_project_graph_task],
        )
        self.assertEqual(self.enqueue.call_args_list[0].args[1:], (self.project.pk,))
        self.assertEqual(self.enqueue.call_args_list[1].args[1:], (self.project.pk,))

    # ---------------- 卷版本级（物理删除时清下游） ----------------

    def test_delete_volume_version_stores(self):
        """卷版本硬删 → 章节清知识库、角色/时间线清知识库 + 图谱"""
        from apps.graph.tasks import delete_character_task, delete_timeline_event_task

        self.enqueue.reset_mock()
        delete_volume_version_stores([11, 12], [21], [31, 32])
        self.assertEqual(
            self._called_tasks(),
            [
                knowledge_tasks.delete_character_task, delete_character_task,
                knowledge_tasks.delete_chapter_task, knowledge_tasks.delete_chapter_task,
                knowledge_tasks.delete_timeline_event_task, delete_timeline_event_task,
                knowledge_tasks.delete_timeline_event_task, delete_timeline_event_task,
            ],
        )
        # 逐个对象 id 透传正确
        chapter_calls = [
            c.args for c in self.enqueue.call_args_list
            if c.args[0] is knowledge_tasks.delete_chapter_task
        ]
        self.assertEqual(chapter_calls, [(knowledge_tasks.delete_chapter_task, 11),
                                         (knowledge_tasks.delete_chapter_task, 12)])

    def test_delete_volume_version_stores_empty(self):
        """三个列表均为空 → 不提交任何任务（不误删全项目向量）"""
        self.enqueue.reset_mock()
        delete_volume_version_stores([], [], [])
        self.enqueue.assert_not_called()


class KnowledgeSignalsTest(TestCase):
    """信号只负责删除；内容变更不再触发索引"""

    def setUp(self):
        self.user = _create_user('signal_user')
        self.project = _create_project(self.user, title='信号测试项目')
        self.outline = _create_outline(self.project)
        self.volume = _create_volume(self.project, self.outline)

        patcher = patch('apps.knowledge.tasks._enqueue')
        self.enqueue = patcher.start()
        self.addCleanup(patcher.stop)
        graph_patcher = patch('apps.graph.tasks._enqueue')
        self.graph_enqueue = graph_patcher.start()
        self.addCleanup(graph_patcher.stop)

    def _called_tasks(self):
        return [c.args[0] for c in self.enqueue.call_args_list]

    def test_chapter_content_save_does_not_trigger_index(self):
        """章节仅保存正文（信号层不触发索引）"""
        self.enqueue.reset_mock()
        _create_chapter(self.volume, content='正文内容')
        self.assertEqual(self._called_tasks(), [])

    def test_chapter_soft_delete_triggers_delete(self):
        """章节软删 → delete_chapter_task"""
        chapter = _create_chapter(self.volume, content='正文内容')
        self.enqueue.reset_mock()
        chapter.is_deleted = True
        chapter.save()
        self.assertEqual(self._called_tasks(), [knowledge_tasks.delete_chapter_task])

    def test_chapter_hard_delete_triggers_delete(self):
        """章节硬删 → post_delete 兜底"""
        chapter = _create_chapter(self.volume, content='正文内容')
        pk = chapter.pk
        self.enqueue.reset_mock()
        chapter.delete()
        self.assertIn(knowledge_tasks.delete_chapter_task, self._called_tasks())
        self.assertEqual(self.enqueue.call_args_list[-1].args[1], pk)

    def test_character_dynamic_states_save_does_not_trigger(self):
        """仅改 dynamic_states 不触发任何索引/图谱任务"""
        from apps.characters.models import Character
        character = _create_character(self.project)
        self.enqueue.reset_mock()
        self.graph_enqueue.reset_mock()
        Character.objects.filter(pk=character.pk).update(dynamic_states={'hp': 1})
        character.refresh_from_db()
        character.dynamic_states = {'hp': 2}
        character.save()
        self.enqueue.assert_not_called()
        self.graph_enqueue.assert_not_called()

    def test_character_soft_delete_triggers_both_channels(self):
        """角色软删 → 知识库 + 图谱都清理"""
        character = _create_character(self.project)
        self.enqueue.reset_mock()
        self.graph_enqueue.reset_mock()
        character.is_deleted = True
        character.save()
        self.assertEqual(self._called_tasks(), [knowledge_tasks.delete_character_task])
        self.assertEqual(len(self.graph_enqueue.call_args_list), 1)

    def test_worldview_draft_save_does_not_trigger(self):
        """未定稿世界观保存不触发索引"""
        self.enqueue.reset_mock()
        _create_worldview(self.project, content='草稿世界观')
        self.assertEqual(self._called_tasks(), [])

    def test_worldview_soft_delete_triggers_delete(self):
        """世界观软删 → delete_worldview_task"""
        worldview = _create_worldview(self.project, is_locked=True)
        self.enqueue.reset_mock()
        worldview.is_deleted = True
        worldview.save()
        self.assertEqual(self._called_tasks(), [knowledge_tasks.delete_worldview_task])

    def test_outline_draft_save_does_not_trigger(self):
        """未定稿大纲保存不触发索引"""
        self.enqueue.reset_mock()
        _create_outline(self.project, version=9, content='草稿大纲')
        self.assertEqual(self._called_tasks(), [])

    def test_timeline_event_inactive_triggers_delete(self):
        """停用事件 → delete_timeline_event_task"""
        event = _create_event(self.project)
        self.enqueue.reset_mock()
        event.is_active = False
        event.save()
        self.assertEqual(self._called_tasks(), [knowledge_tasks.delete_timeline_event_task])

    def test_timeline_event_active_save_does_not_trigger(self):
        """启用事件保存不触发（由写入方显式触发）"""
        self.enqueue.reset_mock()
        _create_event(self.project, title='新事件')
        self.assertEqual(self._called_tasks(), [])

    def test_note_and_volume_changes_do_not_trigger_index(self):
        """随手记 / 卷不参与向量检索"""
        note = _create_note(self.user, self.project)
        volume = _create_volume(self.project, self.outline, volume_number=2)
        self.enqueue.reset_mock()
        note.content = '改过的灵感'
        note.save()
        volume.content = '改过的卷内容'
        volume.save()
        note.delete()
        volume.delete()
        self.assertEqual(self._called_tasks(), [])


class KnowledgeTasksTest(TestCase):
    """新增任务与硬删兜底"""

    def setUp(self):
        self.user = _create_user('task_user')
        self.project = _create_project(self.user, title='任务测试项目')
        self.outline = _create_outline(self.project)
        self.volume = _create_volume(self.project, self.outline)

    def test_delete_project_knowledge_task_clears_vectors(self):
        """项目软删清理：只清该项目向量，其他项目不受影响"""
        other = _create_project(self.user, title='另一个项目')
        chapter = _create_chapter(self.volume, content='章节正文')
        other_char = _create_character(other, name='他项目角色')
        with _patch_embedder():
            KnowledgeIndexer().index_chapter(chapter)
            KnowledgeIndexer().index_character(other_char)
        self.assertTrue(KnowledgeVector.objects.filter(project=self.project).exists())

        deleted = knowledge_tasks.delete_project_knowledge_task(self.project.pk)

        self.assertGreater(deleted, 0)
        self.assertFalse(KnowledgeVector.objects.filter(project=self.project).exists())
        self.assertTrue(KnowledgeVector.objects.filter(project=other).exists())

    def test_delete_chapter_task_falls_back_to_metadata(self):
        """章节已不存在 → 按元数据 event_id 清理向量"""
        with _patch_embedder(), patch.object(
            KnowledgeIndexer, 'delete_by_metadata', return_value=3
        ) as mocked:
            result = knowledge_tasks.delete_chapter_task(999999)
        self.assertEqual(result, 3)
        mocked.assert_called_once_with('chapter_id', 999999)

    def test_delete_timeline_event_task_falls_back_to_metadata(self):
        """事件已不存在 → 按元数据 event_id 清理向量"""
        with _patch_embedder(), patch.object(
            KnowledgeIndexer, 'delete_by_metadata', return_value=2
        ) as mocked:
            result = knowledge_tasks.delete_timeline_event_task(999999)
        self.assertEqual(result, 2)
        mocked.assert_called_once_with('event_id', 999999)

    def test_delete_outline_task_falls_back_to_metadata(self):
        """大纲版本已不存在 → 按元数据 outline_version_id 清理向量"""
        with _patch_embedder(), patch.object(
            KnowledgeIndexer, 'delete_by_metadata', return_value=4
        ) as mocked:
            result = knowledge_tasks.delete_outline_task(999999)
        self.assertEqual(result, 4)
        mocked.assert_called_once_with('outline_version_id', 999999)

    def test_delete_character_task_falls_back_to_metadata(self):
        """角色已不存在 → 按元数据 character_id 清理向量"""
        with _patch_embedder(), patch.object(
            KnowledgeIndexer, 'delete_by_metadata', return_value=5
        ) as mocked:
            result = knowledge_tasks.delete_character_task(999999)
        self.assertEqual(result, 5)
        mocked.assert_called_once_with('character_id', 999999)

    def test_delete_worldview_task_falls_back_to_metadata(self):
        """世界观已不存在 → 按元数据 worldview_id 清理向量"""
        with _patch_embedder(), patch.object(
            KnowledgeIndexer, 'delete_by_metadata', return_value=6
        ) as mocked:
            result = knowledge_tasks.delete_worldview_task(999999)
        self.assertEqual(result, 6)
        mocked.assert_called_once_with('worldview_id', 999999)

    def test_index_characters_bulk_task_empty_ids(self):
        """空 ID 列表直接返回 0，不构造索引器"""
        self.assertEqual(knowledge_tasks.index_characters_bulk_task([]), 0)

    def test_index_characters_bulk_task_no_match(self):
        """ID 全部不存在 → 返回 0"""
        self.assertEqual(knowledge_tasks.index_characters_bulk_task([999999]), 0)

    def test_index_timeline_events_bulk_task_empty_ids(self):
        """空 ID 列表直接返回 0"""
        self.assertEqual(knowledge_tasks.index_timeline_events_bulk_task([]), 0)

    def test_index_timeline_events_bulk_task_no_match(self):
        """ID 全部不存在 → 返回 0"""
        self.assertEqual(knowledge_tasks.index_timeline_events_bulk_task([999999]), 0)

    def test_index_characters_bulk_task_indexes_characters(self):
        """批量索引任务把角色写入向量表"""
        c1 = _create_character(self.project, name='甲')
        c2 = _create_character(self.project, name='乙')
        with _patch_embedder():
            count = knowledge_tasks.index_characters_bulk_task([c1.pk, c2.pk])
        self.assertEqual(count, 2)
        self.assertTrue(
            KnowledgeVector.objects.filter(id=f'{self.project.pk}_character_{c1.pk}').exists()
        )

    def test_index_timeline_events_bulk_task_indexes_events(self):
        """批量索引任务把事件写入向量表；停用事件不入库"""
        active = _create_event(self.project, title='启用事件')
        inactive = _create_event(self.project, title='停用事件', is_active=False)
        with _patch_embedder():
            count = knowledge_tasks.index_timeline_events_bulk_task([active.pk, inactive.pk])
        self.assertEqual(count, 1)
        self.assertTrue(
            KnowledgeVector.objects.filter(id=f'{self.project.pk}_timeline_{active.pk}').exists()
        )
        self.assertFalse(
            KnowledgeVector.objects.filter(id=f'{self.project.pk}_timeline_{inactive.pk}').exists()
        )


class KnowledgeIndexerBatchTest(TestCase):
    """indexer 新增方法的行为"""

    def setUp(self):
        self.user = _create_user('indexer_user')
        self.project = _create_project(self.user, title='索引器测试项目')
        self.outline = _create_outline(self.project)
        self.volume = _create_volume(self.project, self.outline)

    def test_index_characters_bulk_empty(self):
        """空列表返回 0"""
        with _patch_embedder():
            self.assertEqual(KnowledgeIndexer().index_characters_bulk([]), 0)

    def test_index_characters_bulk_skips_deleted(self):
        """软删角色走删除分支，不写向量"""
        active = _create_character(self.project, name='保留')
        deleted = _create_character(self.project, name='已删', is_deleted=True)
        with _patch_embedder():
            count = KnowledgeIndexer().index_characters_bulk([active, deleted])
        self.assertEqual(count, 1)
        self.assertTrue(
            KnowledgeVector.objects.filter(id=f'{self.project.pk}_character_{active.pk}').exists()
        )
        self.assertFalse(
            KnowledgeVector.objects.filter(id=f'{self.project.pk}_character_{deleted.pk}').exists()
        )

    def test_index_characters_bulk_embedding_failure(self):
        """embedding 全失败 → 不写库，返回 0"""
        character = _create_character(self.project, name='失败角色')
        with patch('apps.knowledge.indexer.EmbedderFactory.create',
                   return_value=MagicMock(embed_batch=MagicMock(side_effect=RuntimeError('boom')))):
            count = KnowledgeIndexer().index_characters_bulk([character])
        self.assertEqual(count, 0)

    def test_index_timeline_events_bulk_empty(self):
        """空列表返回 0"""
        with _patch_embedder():
            self.assertEqual(KnowledgeIndexer().index_timeline_events_bulk([]), 0)

    def test_index_timeline_event_deactivated_clears_vectors(self):
        """停用事件的单条索引 → 清空已有向量"""
        event = _create_event(self.project, title='待停用')
        with _patch_embedder():
            KnowledgeIndexer().index_timeline_event(event)
            self.assertTrue(
                KnowledgeVector.objects.filter(id=f'{self.project.pk}_timeline_{event.pk}').exists()
            )
            event.is_active = False
            KnowledgeIndexer().index_timeline_event(event)
        self.assertFalse(
            KnowledgeVector.objects.filter(id=f'{self.project.pk}_timeline_{event.pk}').exists()
        )

    def test_format_event_text_contains_all_parts(self):
        """事件索引文本包含标题 / 时间 / 类型 / 地点 / 人物 / 描述"""
        event = _create_event(self.project, title='大战')
        event.era_unit = '创世'
        event.start_year = 3
        event.end_year = 5
        event.event_type = 'main'
        event.location = '荒原'
        event.save()
        character = _create_character(self.project, name='林风')
        event.characters.set([character])

        with _patch_embedder():
            text = KnowledgeIndexer()._format_event_text(event)
        self.assertIn('事件：大战', text)
        self.assertIn('时间：创世3年 - 创世5年', text)
        self.assertIn('类型：主线', text)
        self.assertIn('地点：荒原', text)
        self.assertIn('相关人物：林风', text)

    def test_delete_by_metadata_hit_and_miss(self):
        """按元数据删除：命中则删，未命中返回 0"""
        chapter = _create_chapter(self.volume, content='正文')
        with _patch_embedder():
            KnowledgeIndexer().index_chapter(chapter)
        prefix = f'{self.project.pk}_chapter_{chapter.pk}'
        self.assertTrue(KnowledgeVector.objects.filter(id__startswith=prefix).exists())

        with _patch_embedder():
            deleted = KnowledgeIndexer().delete_by_metadata('chapter_id', chapter.pk)
            self.assertGreater(deleted, 0)
            self.assertFalse(KnowledgeVector.objects.filter(id__startswith=prefix).exists())
            self.assertEqual(
                KnowledgeIndexer().delete_by_metadata('chapter_id', chapter.pk), 0
            )


class IndexerStateGuardTest(TestCase):
    """indexer 内部的状态防御：与 services 层判定对齐，消除任务排队期间的竞态写入"""

    def setUp(self):
        self.user = _create_user('guard_user')
        self.project = _create_project(self.user, title='状态防御测试项目')
        self.outline = _create_outline(self.project, content='大纲内容')
        self.volume = _create_volume(self.project, self.outline)

    def test_index_outline_unfinalized_clears_vectors(self):
        """取消定稿后再索引 → 清空向量（而非重建）"""
        outline = _create_outline(self.project, version=2, is_locked=True)
        prefix = f'{self.project.pk}_outline_{outline.pk}_'
        with _patch_embedder():
            self.assertGreater(KnowledgeIndexer().index_outline(outline), 0)
            outline.is_locked = False
            KnowledgeIndexer().index_outline(outline)
        self.assertFalse(KnowledgeVector.objects.filter(id__startswith=prefix).exists())

    def test_index_worldview_unfinalized_clears_vectors(self):
        """解锁世界观后再索引 → 清空向量（而非重建）"""
        worldview = _create_worldview(self.project, content='世界观正文', is_locked=True)
        prefix = f'{self.project.pk}_worldview_{worldview.pk}_'
        with _patch_embedder():
            self.assertGreater(KnowledgeIndexer().index_worldview(worldview), 0)
            worldview.is_locked = False
            KnowledgeIndexer().index_worldview(worldview)
        self.assertFalse(KnowledgeVector.objects.filter(id__startswith=prefix).exists())

    def test_index_chapter_soft_deleted_clears_vectors(self):
        """章节被软删后再索引 → 清空向量（而非重建）"""
        chapter = _create_chapter(self.volume, content='章节正文')
        prefix = f'{self.project.pk}_chapter_{chapter.pk}'
        with _patch_embedder():
            KnowledgeIndexer().index_chapter(chapter)
            self.assertTrue(KnowledgeVector.objects.filter(id__startswith=prefix).exists())
            chapter.is_deleted = True
            KnowledgeIndexer().index_chapter(chapter)
        self.assertFalse(KnowledgeVector.objects.filter(id__startswith=prefix).exists())

    def test_index_chapter_ignores_summary(self):
        """只有概述、没有正文 → 不入向量库（概述阶段不索引）"""
        chapter = _create_chapter(self.volume, content='')
        chapter.summary = '只有概述，还没有正文'
        chapter.save(update_fields=['summary'])

        with _patch_embedder():
            self.assertEqual(KnowledgeIndexer().index_chapter(chapter), 0)
        self.assertFalse(
            KnowledgeVector.objects.filter(
                id__startswith=f'{self.project.pk}_chapter_{chapter.pk}'
            ).exists()
        )

    def test_rebuild_project_skips_unfinalized_and_deleted(self):
        """全量重建与显式触发策略一致：未定稿世界观 / 软删章节不入库"""
        _create_worldview(self.project, content='未定稿世界观', is_locked=False)
        active = _create_chapter(self.volume, chapter_number=1, content='正常章节正文')
        deleted = _create_chapter(
            self.volume, chapter_number=2, content='已删章节正文', is_deleted=True
        )
        # rebuild_project 内的 close_old_connections 会关闭测试事务所在的连接，需打桩
        with _patch_embedder(), patch('apps.knowledge.indexer.close_old_connections'):
            KnowledgeIndexer().rebuild_project(self.project.pk)

        self.assertFalse(KnowledgeVector.objects.filter(doc_type='worldview').exists())
        self.assertTrue(
            KnowledgeVector.objects.filter(
                id__startswith=f'{self.project.pk}_chapter_{active.pk}'
            ).exists()
        )
        self.assertFalse(
            KnowledgeVector.objects.filter(
                id__startswith=f'{self.project.pk}_chapter_{deleted.pk}'
            ).exists()
        )


class VolumeNoteRetiredTest(TestCase):
    """卷 / 随手记退出向量检索

    对比测试的关注点是「改造前后行为差异」：即便库里还残留改造前写入的
    volume / note 向量，重建口径与检索结果都必须把它们排除在外。
    """

    def setUp(self):
        self.user = _create_user('retired_user')
        self.project = _create_project(self.user, title='退出检索测试项目')
        self.outline = _create_outline(self.project, content='大纲内容')
        self.volume = _create_volume(self.project, self.outline)

    def test_indexer_has_no_volume_note_entrypoints(self):
        """索引器不再提供卷 / 随手记的写入与删除入口"""
        for name in ('index_volume', 'delete_volume', 'index_note', 'delete_note'):
            self.assertFalse(hasattr(KnowledgeIndexer, name), name)

    def test_rebuild_project_writes_only_indexed_doc_types(self):
        """重建只写入白名单 doc_type：卷 / 随手记不会出现在向量表"""
        _create_chapter(self.volume, content='章节正文')
        _create_note(self.user, self.project, content='灵感一现')

        with _patch_embedder(), patch('apps.knowledge.indexer.close_old_connections'):
            KnowledgeIndexer().rebuild_project(self.project.pk)

        doc_types = set(
            KnowledgeVector.objects.filter(project=self.project).values_list('doc_type', flat=True)
        )
        self.assertTrue(doc_types)
        self.assertEqual(doc_types - set(INDEXED_DOC_TYPES), set())

    def test_legacy_volume_note_vectors_excluded_from_search(self):
        """库里残留的 volume / note 向量不得进入检索结果"""
        for pk, doc_type, content in (
            ('legacy_volume', 'volume', '[第1卷]卷大纲残留'),
            ('legacy_note', 'note', '随手记残留'),
        ):
            KnowledgeVector.objects.create(
                id=f'{self.project.pk}_{pk}', project=self.project, doc_type=doc_type,
                content=content, metadata={}, embedding=_fake_embedding(),
            )
        chapter = _create_chapter(self.volume, content='章节正文')
        with _patch_embedder():
            KnowledgeIndexer().index_chapter(chapter)

        query = '卷大纲残留 随手记残留 章节正文'
        with _patch_retriever_embedder():
            retriever = KnowledgeRetriever()
            searched = {r.doc_type for r in retriever.search(query, self.project.pk, threshold=0.0)}
            scored = {
                doc_type for doc_type, _score, _content
                in retriever.search_project_with_scores(self.project.pk, query, threshold=0.0)
            }

        for doc_types in (searched, scored):
            self.assertIn('chapter', doc_types)
            self.assertNotIn('volume', doc_types)
            self.assertNotIn('note', doc_types)


class GraphSyncGuardTest(TestCase):
    """图谱同步的软删 / 停用防御：与知识库侧 indexer 的删除分支对齐"""

    def setUp(self):
        self.user = _create_user('graph_guard_user')
        self.project = _create_project(self.user, title='图谱防御测试项目')
        # 静音信号层入队，避免测试向真实 broker 投递任务
        for target in ('apps.knowledge.tasks._enqueue', 'apps.graph.tasks._enqueue'):
            patcher = patch(target)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_sync_character_soft_deleted_removes_node(self):
        """软删角色同步 → 删除图谱节点（不再重建幽灵节点）"""
        from apps.graph.models import GraphNode
        from apps.graph.services import GraphService

        character = _create_character(self.project, name='幽灵角色')
        GraphService.sync_character(character.pk)
        self.assertTrue(
            GraphNode.objects.filter(node_type='character', source_id=character.pk).exists()
        )

        character.is_deleted = True
        character.save()
        GraphService.sync_character(character.pk)
        self.assertFalse(
            GraphNode.objects.filter(node_type='character', source_id=character.pk).exists()
        )

    def test_sync_timeline_event_deactivated_removes_node(self):
        """停用事件同步 → 删除图谱节点（不再重建幽灵节点）"""
        from apps.graph.models import GraphNode
        from apps.graph.services import GraphService

        event = _create_event(self.project, title='待停用事件')
        GraphService.sync_timeline_event(event)
        self.assertTrue(
            GraphNode.objects.filter(node_type='event', source_id=event.pk).exists()
        )

        event.is_active = False
        event.save()
        GraphService.sync_timeline_event(event)
        self.assertFalse(
            GraphNode.objects.filter(node_type='event', source_id=event.pk).exists()
        )


class TrajectoryEdgeRebuildTest(TestCase):
    """按角色增量重建 trajectory 边：只重建指定角色，其他角色的边原样保留"""

    def setUp(self):
        self.user = _create_user('traj_user')
        self.project = _create_project(self.user, title='轨迹边测试项目')
        # 静音信号层入队，避免测试向真实 broker 投递任务
        for target in ('apps.knowledge.tasks._enqueue', 'apps.graph.tasks._enqueue'):
            patcher = patch(target)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _add_trajectory(self, character, title):
        from apps.characters.models import CharacterTrajectory
        return CharacterTrajectory.objects.create(
            character=character, project=self.project, source='manual',
            title=title, order=1, details={'location': '某地'},
        )

    def _trajectory_edges(self):
        from apps.graph.models import GraphEdge
        return GraphEdge.objects.filter(
            project_id=self.project.pk, edge_type='trajectory'
        )

    def test_rebuild_only_touches_given_characters(self):
        """只传甲 → 甲的边重建（轨迹数更新），乙的边（原 pk）保持不变"""
        from apps.graph.models import GraphNode
        from apps.graph.services import GraphService

        c1 = _create_character(self.project, name='甲角色')
        c2 = _create_character(self.project, name='乙角色')
        GraphService.sync_character(c1.pk)
        GraphService.sync_character(c2.pk)
        self._add_trajectory(c1, '甲-轨迹1')
        self._add_trajectory(c2, '乙-轨迹1')

        # 每个角色一条自环边（GraphEdge 有 source/target/edge_type 唯一约束）
        GraphService.build_trajectories_for_project(self.project.pk)
        self.assertEqual(self._trajectory_edges().count(), 2)

        c2_node = GraphNode.objects.get(node_type='character', source_id=c2.pk)
        c2_edge_pk = self._trajectory_edges().get(source=c2_node).pk

        # 甲新增一条轨迹后，只重建甲
        self._add_trajectory(c1, '甲-轨迹2')
        GraphService.build_trajectories_for_characters(self.project.pk, [c1.pk])

        c1_node = GraphNode.objects.get(node_type='character', source_id=c1.pk)
        self.assertEqual(self._trajectory_edges().filter(source=c1_node).count(), 1)
        self.assertEqual(
            self._trajectory_edges().get(source=c1_node).properties['trajectory_count'], 2
        )
        # 乙的边未被删除重建（pk 不变）
        self.assertTrue(self._trajectory_edges().filter(pk=c2_edge_pk).exists())

    def test_multiple_trajectories_aggregate_into_one_edge(self):
        """同一角色多条轨迹 → 聚合为一条边（不触发 unique_graph_edge 冲突）"""
        from apps.graph.services import GraphService

        character = _create_character(self.project, name='聚合角色')
        GraphService.sync_character(character.pk)
        self._add_trajectory(character, '轨迹1')
        self._add_trajectory(character, '轨迹2')
        self._add_trajectory(character, '轨迹3')

        GraphService.build_trajectories_for_project(self.project.pk)

        edge = self._trajectory_edges().get()
        self.assertEqual(edge.properties['trajectory_count'], 3)
        self.assertEqual(len(edge.properties['trajectory_ids']), 3)
        self.assertIn('轨迹3', edge.description)

    def test_empty_character_ids_returns_zero(self):
        """空 id 列表 → 直接返回 0，不误删全项目的边"""
        from apps.graph.services import GraphService

        character = _create_character(self.project, name='丙角色')
        GraphService.sync_character(character.pk)
        self._add_trajectory(character, '丙-轨迹1')
        GraphService.build_trajectories_for_project(self.project.pk)
        self.assertEqual(self._trajectory_edges().count(), 1)

        self.assertEqual(
            GraphService.build_trajectories_for_characters(self.project.pk, []), 0
        )
        self.assertEqual(self._trajectory_edges().count(), 1)
