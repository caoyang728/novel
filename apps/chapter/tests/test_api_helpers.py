"""
chapter 基础辅助方法测试

覆盖 `ChapterContextService` 的查询、相邻上下文、基石缓存与各类上下文的拼接逻辑，
以及知识库角色格式化、角色轨迹上下文、向量检索大纲版本。

运行命令:
    docker compose exec django python manage.py test apps.chapter.tests.test_api_helpers --keepdb
    docker compose exec django python manage.py test apps.chapter.tests.test_api_helpers.ChapterLookupTest --keepdb
"""
from unittest.mock import patch, MagicMock

from django.test import TestCase
from django.contrib.auth.models import User

from apps.project.models import ProjectList
from apps.outline.models import Outline
from apps.chapter.models import ChapterList
from apps.characters.models import Character, CharacterTrajectory
from apps.timeline.models import TimelineEvent
from apps.graph.models import GraphNode, GraphEdge
from apps.chapter.services import ChapterContextService
from apps.knowledge.indexer import KnowledgeIndexer
from utils.constants import PREV_CHAPTER_TAIL_LENGTH

from apps.chapter.tests.base import _TestHelper, _ChapterViewTestCase


# ========================================================================
# 1. 角色轨迹上下文
# ========================================================================

class CharacterTrajectoriesContextTest(TestCase):
    """测试 get_character_trajectories_context 方法"""

    def setUp(self):
        """创建测试所需的基础数据"""
        self.user = User.objects.create_user(username='testuser', password='testpass123')
        self.project = ProjectList.objects.create(
            user=self.user,
            title='测试项目',
            genre='xuanhuan',
        )

    def _create_trajectories(self, character, count=1, start_order=1):
        """批量创建轨迹记录"""
        trajectories = []
        for i in range(count):
            trajectories.append(CharacterTrajectory.objects.create(
                character=character,
                project=self.project,
                source='chapter',
                title=f'轨迹{i + 1}',
                start_time=f'第{i + 1}年',
                order=start_order + i,
                details={'location': f'地点{i + 1}', 'description': f'描述{i + 1}'},
            ))
        return trajectories

    def test_get_trajectories_context_empty(self):
        """无轨迹时返回空字符串"""
        result = ChapterContextService.get_character_trajectories_context(self.project)
        self.assertEqual(result, "")

    def test_get_trajectories_context_single(self):
        """单个角色单条轨迹，验证返回包含角色名和标题的文本"""
        character = Character.objects.create(
            project=self.project,
            name='林风',
            role_type='主角',
            gender='男',
        )
        CharacterTrajectory.objects.create(
            character=character,
            project=self.project,
            source='chapter',
            title='入门',
            start_time='第五年',
            order=1,
            details={'location': '青云城', 'description': '通过考核'},
        )

        result = ChapterContextService.get_character_trajectories_context(self.project)

        self.assertIn('林风', result)
        self.assertIn('入门', result)
        self.assertIn('第五年', result)
        self.assertIn('青云城', result)

    def test_get_trajectories_context_multiple(self):
        """多个角色多条轨迹，验证按角色分组"""
        char1 = Character.objects.create(
            project=self.project,
            name='林风',
            role_type='主角',
            gender='男',
        )
        char2 = Character.objects.create(
            project=self.project,
            name='苏瑶',
            role_type='女主',
            gender='女',
        )
        CharacterTrajectory.objects.create(
            character=char1,
            project=self.project,
            source='chapter',
            title='入门',
            start_time='第一年',
            order=1,
            details={},
        )
        CharacterTrajectory.objects.create(
            character=char2,
            project=self.project,
            source='chapter',
            title='初遇',
            start_time='第二年',
            order=1,
            details={},
        )

        result = ChapterContextService.get_character_trajectories_context(self.project)

        # 两个角色的轨迹都应出现
        self.assertIn('林风', result)
        self.assertIn('苏瑶', result)
        self.assertIn('入门', result)
        self.assertIn('初遇', result)
        # 两个角色轨迹段落用 \n\n 分隔
        self.assertIn('\n\n', result)

    def test_get_trajectories_context_details(self):
        """验证 details 中的 location 被正确提取"""
        character = Character.objects.create(
            project=self.project,
            name='林风',
            role_type='主角',
            gender='男',
        )
        CharacterTrajectory.objects.create(
            character=character,
            project=self.project,
            source='chapter',
            title='远行',
            start_time='第三年',
            order=1,
            details={'location': '青云城'},
        )

        result = ChapterContextService.get_character_trajectories_context(self.project)

        # location 会被格式化为 @地点
        self.assertIn('@青云城', result)

    def test_get_trajectories_context_ordering(self):
        """验证轨迹按 order 排序"""
        character = Character.objects.create(
            project=self.project,
            name='林风',
            role_type='主角',
            gender='男',
        )
        # 先创建 order=3 的轨迹
        CharacterTrajectory.objects.create(
            character=character,
            project=self.project,
            source='chapter',
            title='后期',
            start_time='第三年',
            order=3,
            details={},
        )
        # 再创建 order=1 的轨迹
        CharacterTrajectory.objects.create(
            character=character,
            project=self.project,
            source='chapter',
            title='初期',
            start_time='第一年',
            order=1,
            details={},
        )

        result = ChapterContextService.get_character_trajectories_context(self.project)

        # order=1 的轨迹（初期）应在 order=3 的轨迹（后期）之前
        pos_early = result.index('初期')
        pos_late = result.index('后期')
        self.assertLess(pos_early, pos_late)


# ========================================================================
# 2. 知识库索引格式化
# ========================================================================

class KnowledgeIndexerFormatTest(TestCase):
    """测试 KnowledgeIndexer._format_character 方法"""

    def _make_char(self, **kwargs):
        """构造一个模拟角色对象"""
        char = MagicMock()
        char.name = kwargs.get('name', '测试角色')
        char.role_type = kwargs.get('role_type', '配角')
        char.gender = kwargs.get('gender', '未知')
        char.age = kwargs.get('age', None)
        char.identity = kwargs.get('identity', '')
        char.faction = kwargs.get('faction', '')
        char.content = kwargs.get('content', '')
        char.relationships = kwargs.get('relationships', [])
        return char

    @patch('apps.knowledge.indexer.EmbedderFactory')
    @patch('apps.knowledge.indexer.ensure_backend_ready')
    def _get_indexer(self, mock_ready, mock_factory):
        """获取 indexer 实例（mock 掉初始化依赖）"""
        mock_factory.create.return_value = MagicMock()
        return KnowledgeIndexer()

    def test_format_character_with_content(self):
        """有 content 的角色，验证输出包含 "内容:" 和 content 内容"""
        indexer = self._get_indexer()
        char = self._make_char(
            name='林风',
            role_type='主角',
            content='一个来自青云城的少年，天资过人。',
        )

        result = indexer._format_character(char)

        self.assertIn('姓名: 林风', result)
        self.assertIn('角色类型: 主角', result)
        self.assertIn('内容:', result)
        self.assertIn('一个来自青云城的少年，天资过人。', result)

    def test_format_character_without_content(self):
        """无 content 的角色，验证只包含结构化字段"""
        indexer = self._get_indexer()
        char = self._make_char(
            name='林风',
            role_type='配角',
            content='',
        )

        result = indexer._format_character(char)

        self.assertIn('姓名: 林风', result)
        self.assertIn('角色类型: 配角', result)
        self.assertNotIn('内容:', result)

    def test_format_character_with_relationships(self):
        """有 relationships 的角色，验证输出包含关系信息"""
        indexer = self._get_indexer()
        char = self._make_char(
            name='林风',
            role_type='主角',
            gender='男',
            age=18,
            identity='剑修',
            faction='青云宗',
            relationships=[
                {'targetName': '苏瑶', 'relationshipType': '师妹'},
                {'targetName': '张三', 'relationshipType': '对手'},
            ],
        )

        result = indexer._format_character(char)

        self.assertIn('姓名: 林风', result)
        self.assertIn('角色类型: 主角', result)
        self.assertIn('性别: 男', result)
        self.assertIn('年龄: 18', result)
        self.assertIn('身份: 剑修', result)
        self.assertIn('阵营: 青云宗', result)
        self.assertIn('关系:', result)
        self.assertIn('苏瑶(师妹)', result)
        self.assertIn('张三(对手)', result)


# ========================================================================
# 3. 向量检索大纲版本（修复 is_current 移除导致的恒降级）
# ========================================================================

class VectorRetrievalOutlineVersionTest(TestCase):
    """_get_vector_retrieval_context 取“最新已定稿大纲”版本，不再因 is_current 抛错降级"""

    def setUp(self):
        self.user = User.objects.create_user(username='vec_user', password='testpass123')
        self.project = ProjectList.objects.create(user=self.user, title='向量检索项目')

    @patch('apps.knowledge.retriever.KnowledgeRetriever')
    def test_uses_latest_locked_outline(self, mock_retriever_cls):
        """传入最新的已锁定大纲 pk（未锁定版本不参与）"""
        Outline.objects.create(project=self.project, version=1, content='v1', is_locked=True)
        v2 = Outline.objects.create(project=self.project, version=2, content='v2', is_locked=True)
        Outline.objects.create(project=self.project, version=3, content='draft', is_locked=False)

        mock_search = mock_retriever_cls.return_value.search_project_with_scores
        mock_search.return_value = []

        ChapterContextService.get_vector_retrieval_context(self.project, '查询')

        mock_search.assert_called_once()
        self.assertEqual(mock_search.call_args.kwargs['outline_version_id'], v2.pk)

    @patch('apps.knowledge.retriever.KnowledgeRetriever')
    def test_no_locked_outline_passes_none(self, mock_retriever_cls):
        """无已锁定大纲时传 None（不过滤），且不触发降级"""
        Outline.objects.create(project=self.project, version=1, content='draft', is_locked=False)

        mock_search = mock_retriever_cls.return_value.search_project_with_scores
        mock_search.return_value = []

        ChapterContextService.get_vector_retrieval_context(self.project, '查询')

        mock_search.assert_called_once()
        self.assertIsNone(mock_search.call_args.kwargs['outline_version_id'])

    @patch('apps.knowledge.retriever.KnowledgeRetriever')
    def test_returns_context_text(self, mock_retriever_cls):
        """检索到片段时拼接为 [doc_type] content 文本"""
        Outline.objects.create(project=self.project, version=1, content='v1', is_locked=True)
        mock_retriever_cls.return_value.search_project_with_scores.return_value = [
            ('outline', 0.9, '大纲片段'),
        ]

        context = ChapterContextService.get_vector_retrieval_context(self.project, '查询')

        self.assertIn('[outline] 大纲片段', context)

    @patch('apps.knowledge.retriever.KnowledgeRetriever')
    def test_explicit_outline_uses_bound_worldview(self, mock_retriever_cls):
        """P3：显式传入 outline_version_id 时，世界观版本取该大纲绑定的版本"""
        from apps.worldview.models import WorldView

        wv1 = WorldView.objects.create(project=self.project, version=1, content='wv1')
        wv2 = WorldView.objects.create(project=self.project, version=2, content='wv2')
        # 旧大纲绑定 wv1，但项目最新锁定世界观是 wv2
        v1 = Outline.objects.create(
            project=self.project, version=1, content='v1', is_locked=True, worldview=wv1
        )
        Outline.objects.create(
            project=self.project, version=2, content='v2', is_locked=True, worldview=wv2
        )

        mock_search = mock_retriever_cls.return_value.search_project_with_scores
        mock_search.return_value = []

        ChapterContextService.get_vector_retrieval_context(
            self.project, '查询', outline_version_id=v1.pk
        )

        mock_search.assert_called_once()
        self.assertEqual(mock_search.call_args.kwargs['worldview_version'], 1)

    @patch('apps.knowledge.retriever.KnowledgeRetriever')
    def test_unknown_outline_falls_back_to_latest(self, mock_retriever_cls):
        """P3：outline_version_id 不存在时回退「最新锁定大纲 / 世界观」"""
        from apps.worldview.models import WorldView

        WorldView.objects.create(project=self.project, version=1, content='wv1', is_locked=True)
        WorldView.objects.create(project=self.project, version=2, content='wv2', is_locked=True)
        v1 = Outline.objects.create(
            project=self.project, version=1, content='v1', is_locked=True
        )

        mock_search = mock_retriever_cls.return_value.search_project_with_scores
        mock_search.return_value = []

        ChapterContextService.get_vector_retrieval_context(
            self.project, '查询', outline_version_id=999999
        )

        mock_search.assert_called_once()
        self.assertEqual(mock_search.call_args.kwargs['outline_version_id'], v1.pk)
        self.assertEqual(mock_search.call_args.kwargs['worldview_version'], 2)


# ========================================================================
# 4. 章节查询 / 相邻上下文
# ========================================================================

class ChapterLookupTest(_ChapterViewTestCase):
    """get_chapter_or_error / get_adjacent_context / 增强上下文"""

    def test_get_chapter_missing_id_returns_400(self):
        helper = _TestHelper()
        helper.kwargs = {}
        chapter, err = helper.get_chapter_or_error(self._drf_request({}))
        self.assertIsNone(chapter)
        self.assertEqual(err.status_code, 400)

    def test_get_chapter_not_found_returns_404(self):
        helper = _TestHelper()
        chapter, err = helper.get_chapter_or_error(self._drf_request({}), 999999)
        self.assertIsNone(chapter)
        self.assertEqual(err.status_code, 404)

    def test_get_chapter_success(self):
        helper = _TestHelper()
        chapter, err = helper.get_chapter_or_error(self._drf_request({}), self.chapter.pk)
        self.assertIsNone(err)
        self.assertEqual(chapter.pk, self.chapter.pk)

    def test_get_chapter_from_url_kwargs(self):
        """chapter_id 从 URL path（self.kwargs）获取，不再读 request.data"""
        helper = _TestHelper()
        helper.kwargs = {'chapter_id': self.chapter.pk}
        chapter, err = helper.get_chapter_or_error(self._drf_request({}))
        self.assertIsNone(err)
        self.assertEqual(chapter.pk, self.chapter.pk)

    def test_get_chapter_explicit_id_argument(self):
        """显式传入 chapter_id 参数优先于 kwargs"""
        helper = _TestHelper()
        helper.kwargs = {'chapter_id': 999999}
        chapter, err = helper.get_chapter_or_error(self._drf_request({}), self.chapter.pk)
        self.assertIsNone(err)
        self.assertEqual(chapter.pk, self.chapter.pk)

    def test_get_chapter_of_other_user_returns_404(self):
        """其他用户的章节不可访问"""
        other = User.objects.create_user(username='other_cov_user', password='pwd12345')
        helper = _TestHelper()
        request = self._drf_request({})
        request.user = other
        _chapter, err = helper.get_chapter_or_error(request, self.chapter.pk)
        self.assertEqual(err.status_code, 404)

    def test_get_adjacent_context_with_neighbors(self):
        """上一章末尾 + 下一章概述均存在"""
        # setUp 中的 self.chapter 为第 1 章，改为第 2 章以同时拥有前后章
        self.chapter.chapter_number = 2
        self.chapter.save()
        self._new_chapter(chapter_number=1, title='前置章', content='P' * 800)
        next_ch = self._new_chapter(chapter_number=3, title='后续章', summary='后续概述')

        prev_tail, next_summary = ChapterContextService.get_adjacent_context(self.chapter)

        self.assertIn('【上一章末尾】', prev_tail)
        self.assertEqual(len(prev_tail.split('\n', 1)[1]), PREV_CHAPTER_TAIL_LENGTH)
        self.assertIn('【下一章概述】', next_summary)
        self.assertIn('后续概述', next_summary)
        self.assertEqual(next_ch.title, '后续章')

    def test_get_adjacent_context_without_neighbors(self):
        """无前后章时两段上下文均为空"""
        prev_tail, next_summary = ChapterContextService.get_adjacent_context(self.chapter)
        self.assertEqual(prev_tail, '')
        self.assertEqual(next_summary, '')

    def test_enhanced_adjacent_context_with_title_and_chapters(self):
        """前 N 章优先取正文末尾，正文为空时回退摘要；后 M 章取概述"""
        self.chapter.chapter_number = 2
        self.chapter.save()
        self._new_chapter(
            chapter_number=1, title='前置章', content='', summary='前置摘要',
            status=ChapterList.STATUS_DRAFT,
        )
        self._new_chapter(
            chapter_number=3, title='后续章', summary='后续概述',
            status=ChapterList.STATUS_DRAFT,
        )

        prev_ctx, next_ctx = ChapterContextService.get_enhanced_adjacent_context(
            self.volume, 2, title='当前章'
        )

        self.assertIn('前置摘要', prev_ctx)
        self.assertIn('后续概述', next_ctx)

    def test_enhanced_adjacent_context_title_only(self):
        """无前后章但传入标题时，仅返回标题行"""
        self.chapter.delete()
        prev_ctx, next_ctx = ChapterContextService.get_enhanced_adjacent_context(
            self.volume, 5, title='当前章'
        )
        self.assertEqual(prev_ctx, '当前章节标题：当前章\n')
        self.assertEqual(next_ctx, '')

    def test_prev_chapter_tail(self):
        """get_prev_chapter_tail 返回上一章末尾 N 字"""
        self.chapter.chapter_number = 2
        self.chapter.save()
        self._new_chapter(
            chapter_number=1, title='前置章', content='X' * 900,
            status=ChapterList.STATUS_DRAFT,
        )

        tail = ChapterContextService.get_prev_chapter_tail(self.volume, 2)

        self.assertEqual(len(tail), PREV_CHAPTER_TAIL_LENGTH)
        self.assertEqual(tail, 'X' * PREV_CHAPTER_TAIL_LENGTH)

    def test_prev_chapter_tail_absent(self):
        """无上一章时返回空串"""
        self.assertEqual(ChapterContextService.get_prev_chapter_tail(self.volume, 1), '')


# ========================================================================
# 5. 基石上下文取词
# ========================================================================

class CornerstoneContextTest(_ChapterViewTestCase):
    """get_cornerstone_context 的取词口径

    世界观 / 角色走「直接注入路径」（按卷版本收窄的 DB 取词），不再走向量检索，
    也不再使用 Redis 缓存（原因与恢复条件见 get_cornerstone_context 的 docstring）。
    """

    @patch('apps.chapter.services.get_characters_context', return_value='人物')
    @patch('apps.chapter.services.get_worldview_context', return_value='世界观')
    @patch('apps.chapter.services.resolve_outline_worldview', return_value=None)
    def test_returns_direct_context(self, mock_resolve, mock_wv, mock_ch):
        """世界观 / 角色来自直接取词，卷大纲来自卷内容"""
        result = ChapterContextService.get_cornerstone_context(self.project, self.volume)

        self.assertEqual(result, ('世界观', '人物', '卷大纲内容'))
        # 角色按卷版本收窄（卷版本是唯一版本锚点，D1）
        self.assertEqual(mock_ch.call_args.args[1], self.volume.volume_version)

    @patch('apps.chapter.services.get_characters_context', return_value='人物')
    @patch('apps.chapter.services.get_worldview_context', return_value='世界观')
    @patch('apps.chapter.services.resolve_outline_worldview', return_value=None)
    def test_resolves_worldview_by_version(self, mock_resolve, mock_wv, mock_ch):
        """世界观经「卷版本 → 大纲 → 绑定世界观」解析，并透传来源大纲版本（P3）"""
        ChapterContextService.get_cornerstone_context(self.project, self.volume)

        args = mock_resolve.call_args.args
        self.assertEqual(args[1], self.volume.volume_version_id)
        self.assertEqual(args[2], self.volume.volume_version.outline_id)

    @patch('apps.chapter.services.get_characters_context', return_value='人物')
    @patch('apps.chapter.services.get_worldview_context', return_value='世界观')
    @patch('apps.chapter.services.resolve_outline_worldview', return_value=None)
    def test_falls_back_to_summary_when_content_empty(self, mock_resolve, mock_wv, mock_ch):
        self.volume.content = ''
        self.volume.save()

        _wv, _ch, volume_outline = ChapterContextService.get_cornerstone_context(
            self.project, self.volume
        )

        self.assertEqual(volume_outline, '卷摘要')

    @patch('apps.chapter.services.get_characters_context', return_value='人物')
    @patch('apps.chapter.services.get_worldview_context', return_value='世界观')
    @patch('apps.chapter.services.resolve_outline_worldview', return_value=None)
    def test_no_cache_between_calls(self, mock_resolve, mock_wv, mock_ch):
        """缓存已移除：两次调用各自取词（不再第二次命中缓存）"""
        ChapterContextService.get_cornerstone_context(self.project, self.volume)
        ChapterContextService.get_cornerstone_context(self.project, self.volume)

        self.assertEqual(mock_wv.call_count, 2)
        self.assertEqual(mock_ch.call_count, 2)


class VolumeVersionScopedInjectionTest(_ChapterViewTestCase):
    """章节生成注入的角色上下文必须全部属于当前卷版本（§7.1 / §13）"""

    def test_format_characters_context_scoped_to_volume_version(self):
        """同一项目下，注入的角色只含当前卷版本的角色"""
        from apps.characters.models import Character
        from apps.volume.tests.factory import make_volume_version
        from utils.helpers import format_characters_context

        vv2 = make_volume_version(
            self.project, self.outline, version=2
        )
        Character.objects.create(
            project=self.project, name='林风', volume_version=self.volume_version,
        )
        Character.objects.create(
            project=self.project, name='云岚', volume_version=vv2,
        )

        text = format_characters_context(self.project, self.volume_version)

        self.assertIn('林风', text)
        self.assertNotIn('云岚', text)

    def test_format_characters_context_excludes_unbound_when_scoped(self):
        """按版本收窄时不包含未绑定（NULL）的存量角色"""
        from apps.characters.models import Character
        from utils.helpers import format_characters_context

        Character.objects.create(
            project=self.project, name='历史角色', volume_version=None,
        )
        Character.objects.create(
            project=self.project, name='林风', volume_version=self.volume_version,
        )

        scoped = format_characters_context(self.project, self.volume_version)
        self.assertNotIn('历史角色', scoped)
        # 不收窄（上游阶段）时仍可见
        self.assertIn('历史角色', format_characters_context(self.project))


# ========================================================================
# 6. 各类上下文拼接
# ========================================================================

class CharacterDynamicStatesContextTest(_ChapterViewTestCase):
    """get_character_dynamic_states_context"""

    def test_empty_when_no_characters(self):
        self.assertEqual(ChapterContextService.get_character_dynamic_states_context(self.project), '')

    def test_empty_when_no_states(self):
        Character.objects.create(project=self.project, name='甲', dynamic_states={})
        self.assertEqual(ChapterContextService.get_character_dynamic_states_context(self.project), '')

    def test_with_states(self):
        Character.objects.create(
            project=self.project, name='林风',
            dynamic_states={'current_location': '青云城', 'emotional_state': ''},
        )
        result = ChapterContextService.get_character_dynamic_states_context(self.project)
        self.assertIn('林风', result)
        self.assertIn('current_location: 青云城', result)
        # 空值状态行被过滤
        self.assertNotIn('emotional_state', result)


class TimelineContextTest(_ChapterViewTestCase):
    """get_timeline_context（章节版，含纪元/时间段/地点/人物）"""

    def test_empty_when_no_events(self):
        self.assertEqual(ChapterContextService.get_timeline_context(self.project), '')

    def test_with_events(self):
        ev = TimelineEvent.objects.create(
            project=self.project, title='大典', era_unit='开元',
            start_year=3, end_year=5, location='青云城',
        )
        char = Character.objects.create(project=self.project, name='林风')
        ev.characters.add(char)

        result = ChapterContextService.get_timeline_context(self.project)

        self.assertIn('大典', result)
        self.assertIn('开元3年 - 开元5年', result)
        self.assertIn('@青云城', result)
        self.assertIn('林风', result)


class LocationContextTest(_ChapterViewTestCase):
    """get_location_context"""

    def test_empty_when_no_locations(self):
        """无任何带地点的事件时返回空串"""
        self.assertEqual(ChapterContextService.get_location_context(self.project), '')

    def test_with_location_events(self):
        TimelineEvent.objects.create(
            project=self.project, title='青云城之战', era_unit='开元',
            start_year=2, location='青云城',
        )
        TimelineEvent.objects.create(
            project=self.project, title='青云城重建', era_unit='开元',
            start_year=4, location='青云城',
        )

        result = ChapterContextService.get_location_context(self.project)

        self.assertIn('青云城：', result)
        self.assertIn('青云城之战', result)
        self.assertIn('青云城重建', result)


class RelationshipSubgraphContextTest(_ChapterViewTestCase):
    """get_relationship_subgraph_context 的各分支"""

    def test_empty_without_characters(self):
        self.assertEqual(ChapterContextService.get_relationship_subgraph_context(self.project), '')

    def test_empty_without_graph_nodes(self):
        Character.objects.create(project=self.project, name='甲')
        self.assertEqual(ChapterContextService.get_relationship_subgraph_context(self.project), '')

    def test_empty_without_edges(self):
        Character.objects.create(project=self.project, name='甲')
        GraphNode.objects.create(project=self.project, node_type='character', name='甲')
        self.assertEqual(ChapterContextService.get_relationship_subgraph_context(self.project), '')

    def test_with_edges(self):
        Character.objects.create(project=self.project, name='甲')
        Character.objects.create(project=self.project, name='乙')
        node_a = GraphNode.objects.create(project=self.project, node_type='character', name='甲')
        node_b = GraphNode.objects.create(project=self.project, node_type='character', name='乙')
        GraphEdge.objects.create(
            project=self.project, source=node_a, target=node_b,
            edge_type='朋友', description='同门',
        )
        # 该类型边应被排除
        GraphEdge.objects.create(
            project=self.project, source=node_a, target=node_b, edge_type='located_in',
        )

        result = ChapterContextService.get_relationship_subgraph_context(self.project)

        self.assertIn('甲 —[朋友]→ 乙', result)
        self.assertIn('同门', result)
        self.assertNotIn('located_in', result)

    @patch('apps.graph.models.GraphNode.objects')
    def test_exception_returns_empty(self, mock_objects):
        Character.objects.create(project=self.project, name='甲')
        mock_objects.filter.side_effect = RuntimeError('boom')

        self.assertEqual(ChapterContextService.get_relationship_subgraph_context(self.project), '')
