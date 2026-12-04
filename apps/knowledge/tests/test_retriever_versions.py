"""
知识库检索的「版本收窄」测试

同一份文档在向量库里可能存有多个版本（大纲多版本、世界观多定稿版本），
检索时必须按版本过滤，否则多个版本会一起进 LLM 上下文。

覆盖范围：
- `retriever.resolve_default_version_filters`：默认版本口径
- `KnowledgeRetriever._filter_by_version`：按 `metadata.version` 收窄（缺字段的历史向量保留）
- `KnowledgeRetriever._content_with_metadata_label`：检索结果标签前缀
- `KnowledgeIndexer`：世界观索引写入 version 元数据

运行命令:
    python manage.py test apps.knowledge.tests.test_retriever_versions --keepdb
"""
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase

from apps.knowledge.indexer import KnowledgeIndexer
from apps.knowledge.models import KnowledgeVector
from apps.knowledge.retriever import (
    KnowledgeRetriever,
    KnowledgeSearchResult,
    resolve_default_version_filters,
)
from apps.project.models import ProjectList

EMBEDDING_DIM = 1024


def _fake_embedding():
    return [0.1] * EMBEDDING_DIM


class _FakeEmbedder:
    """测试用 Embedder：不发起任何网络请求"""

    def embed(self, text):
        return _fake_embedding()

    def embed_batch(self, texts):
        return [_fake_embedding() for _ in texts]


def _patch_embedder():
    return patch(
        'apps.knowledge.indexer.EmbedderFactory.create',
        return_value=_FakeEmbedder(),
    )


def _result(doc_type, content, version=None):
    metadata = {} if version is None else {'version': version}
    return KnowledgeSearchResult(
        doc_type=doc_type, content=content, relevance_score=0.9, metadata=metadata,
    )


class VersionFilterTest(TestCase):
    """`_filter_by_version`：只收窄目标 doc_type，缺 version 的历史向量保留"""

    def test_keeps_only_target_version(self):
        """同名文档多个版本 → 只保留目标版本；其他 doc_type 不受影响"""
        results = [
            _result('worldview', 'v2 内容', version=2),
            _result('worldview', 'v1 内容', version=1),
            _result('chapter', '章节片段'),
        ]
        kept = KnowledgeRetriever._filter_by_version(results, 'worldview', 2)
        self.assertEqual([r.content for r in kept], ['v2 内容', '章节片段'])

    def test_keeps_legacy_results_without_version(self):
        """改造前的历史向量没有 version 字段 → 保留（避免部署即检索缺失）"""
        results = [
            _result('worldview', '历史世界观向量'),
            _result('worldview', '新世界观 v3', version=3),
            _result('worldview', '旧世界观 v2', version=2),
        ]
        kept = KnowledgeRetriever._filter_by_version(results, 'worldview', 3)
        self.assertEqual([r.content for r in kept], ['历史世界观向量', '新世界观 v3'])


def _vv_result(doc_type, content, volume_version_id):
    """构造带卷版本元数据的检索结果（`None` 表示未绑定 / 未标注）"""
    metadata = {} if volume_version_id is None else {'volume_version_id': volume_version_id}
    return KnowledgeSearchResult(
        doc_type=doc_type, content=content, relevance_score=0.9, metadata=metadata,
    )


class VolumeVersionFilterTest(TestCase):
    """卷版本维度：严格收窄，未标注版本的下游文档一律不进上下文

    `keep_unlabeled=False` 是有意为之——未绑定的存量数据同样会造成跨版本污染
    （见 `plan-volume-version-tree.md` §1.2 / §7.1）。
    """

    def test_strict_filter_drops_unlabeled_downstream_docs(self):
        """未标注卷版本的角色 / 事件被剔除，其他 doc_type 不受影响"""
        results = [
            _vv_result('character', 'v1 角色', 1),
            _vv_result('character', 'v2 角色', 2),
            _vv_result('character', '未绑定角色', None),
            _vv_result('timeline_event', 'v1 事件', 1),
            _vv_result('timeline_event', 'v2 事件', 2),
            _vv_result('chapter', '章节片段', None),
        ]

        kept = KnowledgeRetriever._filter_by_version(
            results, ('character', 'timeline_event'), 1,
            metadata_key='volume_version_id', keep_unlabeled=False,
        )

        self.assertEqual(
            [r.content for r in kept], ['v1 角色', 'v1 事件', '章节片段']
        )

    def test_search_project_with_scores_scopes_downstream_docs(self):
        """`search_project_with_scores` 传卷版本 → 只保留该版本的角色 / 事件"""
        results = [
            _vv_result('character', 'v1 角色', 1),
            _vv_result('character', 'v2 角色', 2),
            _vv_result('timeline_event', 'v2 事件', 2),
        ]
        retriever = KnowledgeRetriever.__new__(KnowledgeRetriever)
        retriever.reranker = None

        with patch.object(KnowledgeRetriever, 'search', return_value=results):
            out = retriever.search_project_with_scores(
                project_id=1, query='林风', volume_version_id=1, threshold=0.0,
            )

        self.assertEqual([content for _dt, _score, content in out], ['v1 角色'])

    def test_search_project_with_scores_without_version_keeps_all(self):
        """不传卷版本 → 不做下游收窄（上游阶段行为不变）"""
        results = [
            _vv_result('character', 'v1 角色', 1),
            _vv_result('character', 'v2 角色', 2),
        ]
        retriever = KnowledgeRetriever.__new__(KnowledgeRetriever)
        retriever.reranker = None

        with patch.object(KnowledgeRetriever, 'search', return_value=results):
            out = retriever.search_project_with_scores(
                project_id=1, query='林风', threshold=0.0,
            )

        self.assertEqual(len(out), 2)


class UpstreamVersionFilterTest(TestCase):
    """`search_project_with_scores` 的大纲 / 世界观版本过滤分支"""

    @staticmethod
    def _retriever():
        """绕开 `__init__` 的 embedder / reranker 构造（本组只测过滤分支）"""
        retriever = KnowledgeRetriever.__new__(KnowledgeRetriever)
        retriever.reranker = None
        return retriever

    def test_outline_version_filter_keeps_only_target(self):
        """只保留目标大纲版本的 chunks，其他 doc_type 不受影响"""
        results = [
            KnowledgeSearchResult(
                doc_type='outline', content='大纲v1', relevance_score=0.9,
                metadata={'outline_version_id': 1},
            ),
            KnowledgeSearchResult(
                doc_type='outline', content='大纲v2', relevance_score=0.8,
                metadata={'outline_version_id': 2},
            ),
            _result('character', '角色'),
        ]

        with patch.object(KnowledgeRetriever, 'search', return_value=results):
            out = self._retriever().search_project_with_scores(
                project_id=1, query='林风', outline_version_id=1, threshold=0.0,
            )

        self.assertEqual([content for _dt, _score, content in out], ['[大纲]大纲v1', '角色'])

    def test_worldview_version_filter_keeps_only_target(self):
        """只保留目标世界观版本的 chunks"""
        results = [
            _result('worldview', '世界观v1', version=1),
            _result('worldview', '世界观v2', version=2),
        ]

        with patch.object(KnowledgeRetriever, 'search', return_value=results):
            out = self._retriever().search_project_with_scores(
                project_id=1, query='林风', worldview_version=1, threshold=0.0,
            )

        self.assertEqual([content for _dt, _score, content in out], ['世界观v1'])


class ResolveDefaultVersionFiltersTest(TestCase):
    """`resolve_default_version_filters`：大纲/世界观取最新锁定版本"""

    def setUp(self):
        self.user = User.objects.create_user(username='version_user', password='pass12345')
        self.project = ProjectList.objects.create(user=self.user, title='版本测试项目')

    def _outline(self, version, is_locked, worldview=None):
        from apps.outline.models import Outline
        return Outline.objects.create(
            project=self.project, version=version, content=f'大纲v{version}',
            is_locked=is_locked, worldview=worldview,
        )

    def _worldview(self, version, is_locked):
        from apps.worldview.models import WorldView
        return WorldView.objects.create(
            project=self.project, version=version, content=f'世界观v{version}',
            is_locked=is_locked,
        )

    def test_empty_project_returns_none_filters(self):
        """空项目 → 全部为 None（不过滤）"""
        self.assertEqual(resolve_default_version_filters(self.project), {
            'outline_version_id': None,
            'worldview_version': None,
            'volume_version_id': None,
        })

    def test_picks_latest_locked_outline_and_worldview(self):
        """未锁定的更高版本不参与；已软删的锁定版本也不参与"""
        from apps.outline.models import Outline

        self._outline(1, True)
        latest = self._outline(2, True)
        self._outline(3, False)
        deleted = self._outline(4, True)
        Outline.objects.filter(pk=deleted.pk).update(is_deleted=True)

        self._worldview(1, True)
        wv_latest = self._worldview(2, True)
        self._worldview(3, False)

        filters = resolve_default_version_filters(self.project)
        self.assertEqual(filters['outline_version_id'], latest.pk)
        self.assertEqual(filters['worldview_version'], wv_latest.version)

    def test_explicit_outline_uses_bound_worldview(self):
        """显式传入来源大纲时，世界观版本取该大纲绑定的版本（而非最新锁定）"""
        world_v1 = self._worldview(1, True)
        world_v2 = self._worldview(2, True)
        outline = self._outline(1, True, worldview=world_v1)

        filters = resolve_default_version_filters(self.project, outline=outline)
        self.assertEqual(filters['outline_version_id'], outline.pk)
        self.assertEqual(filters['worldview_version'], world_v1.version)
        self.assertNotEqual(filters['worldview_version'], world_v2.version)

    def test_explicit_outline_without_worldview_falls_back(self):
        """传入的大纲未绑定世界观时，回退「最新锁定世界观」"""
        world_v1 = self._worldview(1, True)
        outline = self._outline(1, True, worldview=None)

        filters = resolve_default_version_filters(self.project, outline=outline)
        self.assertEqual(filters['outline_version_id'], outline.pk)
        self.assertEqual(filters['worldview_version'], world_v1.version)


class IndexerVersionMetadataTest(TestCase):
    """世界观的向量元数据必须写入 version，检索侧才有据可依"""

    def setUp(self):
        self.user = User.objects.create_user(username='meta_user', password='pass12345')
        self.project = ProjectList.objects.create(user=self.user, title='元数据测试项目')

    def test_worldview_vector_has_version(self):
        from apps.worldview.models import WorldView
        worldview = WorldView.objects.create(
            project=self.project, version=3, content='世界观正文', is_locked=True,
        )
        with _patch_embedder():
            KnowledgeIndexer().index_worldview(worldview)
        vectors = KnowledgeVector.objects.filter(
            id__startswith=f'{self.project.pk}_worldview_{worldview.pk}_'
        )
        self.assertTrue(vectors.exists())
        for vector in vectors:
            self.assertEqual(vector.metadata.get('version'), 3)

    def test_outline_vector_has_worldview_version(self):
        """大纲向量元数据写入绑定世界观的 version（P3）"""
        from apps.worldview.models import WorldView
        from apps.outline.models import Outline
        worldview = WorldView.objects.create(
            project=self.project, version=5, content='世界观正文', is_locked=True,
        )
        outline = Outline.objects.create(
            project=self.project, version=1, content='大纲正文',
            is_locked=True, worldview=worldview,
        )
        with _patch_embedder():
            KnowledgeIndexer().index_outline(outline)
        vectors = KnowledgeVector.objects.filter(
            id__startswith=f'{self.project.pk}_outline_{outline.pk}_'
        )
        self.assertTrue(vectors.exists())
        for vector in vectors:
            self.assertEqual(vector.metadata.get('outline_version_id'), outline.pk)
            self.assertEqual(vector.metadata.get('worldview_version'), 5)

    def test_outline_vector_worldview_version_none_when_unbound(self):
        """大纲未绑定世界观时 worldview_version 为 None"""
        from apps.outline.models import Outline
        outline = Outline.objects.create(
            project=self.project, version=1, content='大纲正文', is_locked=True,
        )
        with _patch_embedder():
            KnowledgeIndexer().index_outline(outline)
        vectors = KnowledgeVector.objects.filter(
            id__startswith=f'{self.project.pk}_outline_{outline.pk}_'
        )
        self.assertTrue(vectors.exists())
        for vector in vectors:
            self.assertIsNone(vector.metadata.get('worldview_version'))


class ContentWithMetadataLabelTest(TestCase):
    """`_content_with_metadata_label`：每种 doc_type 均有对应标签前缀"""

    def test_chapter_with_volume_and_number(self):
        r = KnowledgeSearchResult(
            doc_type='chapter', content='正文', relevance_score=0.9,
            volume_number=2, chapter_number=5,
        )
        result = KnowledgeRetriever._content_with_metadata_label(r)
        self.assertEqual(result, '[第2卷 第5章]正文')

    def test_chapter_without_volume(self):
        r = KnowledgeSearchResult(
            doc_type='chapter', content='正文', relevance_score=0.9,
            chapter_number=3,
        )
        result = KnowledgeRetriever._content_with_metadata_label(r)
        self.assertEqual(result, '[第3章]正文')

    def test_character(self):
        r = KnowledgeSearchResult(
            doc_type='character', content='角色卡', relevance_score=0.9,
            character_name='张三',
        )
        result = KnowledgeRetriever._content_with_metadata_label(r)
        self.assertEqual(result, '[角色[张三]]角色卡')

    def test_worldview(self):
        r = KnowledgeSearchResult(
            doc_type='worldview', content='设定内容', relevance_score=0.9,
            worldview_category='magic_system',
        )
        result = KnowledgeRetriever._content_with_metadata_label(r)
        self.assertEqual(result, '[世界观[magic_system]]设定内容')

    def test_outline(self):
        r = KnowledgeSearchResult(
            doc_type='outline', content='大纲正文', relevance_score=0.9,
        )
        result = KnowledgeRetriever._content_with_metadata_label(r)
        self.assertEqual(result, '[大纲]大纲正文')

    def test_timeline_event(self):
        r = KnowledgeSearchResult(
            doc_type='timeline_event', content='事件描述', relevance_score=0.9,
        )
        result = KnowledgeRetriever._content_with_metadata_label(r)
        self.assertEqual(result, '[时间线事件]事件描述')

    def test_unknown_type_no_prefix(self):
        """未识别的 doc_type 不产生前缀"""
        r = KnowledgeSearchResult(
            doc_type='unknown', content='内容', relevance_score=0.9,
        )
        result = KnowledgeRetriever._content_with_metadata_label(r)
        self.assertEqual(result, '内容')



def temp():


    round = 10

    max_socre = 0
    history_score = []
    for i in range(round):
        pass
        # 步骤1: 生成5个候选提示词, 反思, 然后返回最佳的一个 


        # 步骤2: 评委: 并发使用上一步返回的最佳提示词, 执行, 对执行结果从多维度进行打分, 并给出意见


        # 步骤3: 加权计算总分
        # 
        # 
        # 步骤4: 如果分数 连续3次没有改善, 则退出



        # 步骤5: 将评分+意见发给第一步(跳转到第1步), 或另一个LLM然后对提示词进行优化(跳转到第二步)






