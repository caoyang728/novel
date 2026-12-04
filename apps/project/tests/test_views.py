"""
project 接口测试（阶段 2.8）

覆盖：ProjectList 模型、项目 CRUD 接口、书名 / 简介 LLM 辅助函数、
AI 完善描述接口、BaseAPIView 转发封装层（SSE / Token 统计）、project.utils 公共工具。

运行命令:
    python manage.py test apps.project.tests --keepdb
"""
import json
from datetime import timedelta
from unittest.mock import patch, MagicMock

from django.test import TestCase, RequestFactory
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIRequestFactory, force_authenticate

from apps.project.models import ProjectList, generate_project_title
from apps.project.views import (
    suggest_title_candidates,
    enhance_project_info,
    ApiTitleSuggestView,
    ApiTitleCandidatesView,
    ApiDescriptionSuggestView,
    ApiEnhanceDescriptionView,
    ApiProjectListView,
    ApiProjectCreateView,
    ApiProjectDetailView,
    ApiProjectRestoreView,
    ApiProjectPurgeView,
    ApiProjectStatsView,
    ApiProjectFinalizeView,
    ApiSaveProjectView,
    ApiAutoSaveChatView,
    ProjectListView,
    ProjectCreateView,
    ProjectDetailView,
    ProjectUpdateTitleView,
    ProjectUpdateInfoView,
    OutlineBuilderView,
    TimelineView,
    VolumeView,
    ChapterGeneratorView,
    ContentManagerView,
    NoteView,
    CharacterView,
    GraphView,
    WorldviewView,
    WorldviewChatView,
)
from apps.project.schemas import PROJECT_TITLE_SCHEMA, PROJECT_INFO_SCHEMA
from apps.project.base import BaseAPIView
from apps.project.utils import (
    get_genre_label,
    get_genre_guide,
    validate_patch_data,
    strip_think,
    extract_json_str,
    strict_parse,
    detect_truncated,
    build_length_target_hint,
)
from apps.outline.models import Outline, OutlineChatHistory
from apps.worldview.models import WorldView
from agent.llm_client import LLMResponse, ResponseFormat
from agent.parsers import ParseError

User = get_user_model()


# ========== 辅助函数 ==========

def _create_user(username='project_user'):
    return User.objects.create_user(username=username, password='testpass123')


def _create_project(user, title='测试项目'):
    return ProjectList.objects.create(user=user, title=title)


def _create_outline(project, content='大纲内容', version=1, is_locked=False, worldview=None):
    return Outline.objects.create(project=project, version=version, content=content, is_locked=is_locked, worldview=worldview)


def _finalize(resp):
    """DRF `Response` 需 render 后才能读 content；Django `JsonResponse` 直接可用"""
    if hasattr(resp, 'render'):
        resp.render()
    return resp


class _FakeLLMClient:
    """测试用 LLM 客户端（对齐 `LLMClient.invoke` / `invoke_chain` 契约）"""

    def __init__(self, invoke_result=None, invoke_error=None,
                 chain_result=None, chain_error=None):
        self.invoke_result = invoke_result
        self.invoke_error = invoke_error
        self.chain_result = chain_result
        self.chain_error = chain_error
        self.calls = []
        self.config = MagicMock(params={})
        self.model = 'fake-model'

    @property
    def runnable(self):
        from langchain_core.runnables import RunnableLambda
        return RunnableLambda(lambda _input: '')

    def invoke(self, messages, response_format=None, **kwargs):
        self.calls.append({'method': 'invoke', 'messages': messages,
                           'response_format': response_format})
        if self.invoke_error is not None:
            raise self.invoke_error
        return self.invoke_result

    def invoke_chain(self, chain, input_vars=None, response_format=None, **kwargs):
        self.calls.append({'method': 'invoke_chain', 'input_vars': input_vars,
                           'response_format': response_format, 'chain': chain})
        if self.chain_error is not None:
            raise self.chain_error
        return self.chain_result


# ========== 模型测试 ==========

class ProjectListModelTest(TestCase):
    """ProjectList 模型测试"""

    def setUp(self):
        self.user = _create_user()

    def test_create_project_defaults(self):
        """创建项目：默认题材 / 状态 / 删除标记 / 单章字数 / 计划字数"""
        project = _create_project(self.user)
        self.assertEqual(project.genre, 'general')
        self.assertEqual(project.status, 'draft')
        self.assertFalse(project.finalized)
        self.assertFalse(project.is_deleted)
        self.assertEqual(project.min_words_per_chapter, 3000)
        # 0 表示未指定，由 LLM 决定全书篇幅
        self.assertEqual(project.planned_words, 0)

    def test_str_returns_title(self):
        """__str__ 返回项目名"""
        self.assertEqual(str(_create_project(self.user, '我的小说')), '我的小说')

    def test_generate_project_title_counts_existing(self):
        """默认标题按现有项目数递推"""
        _create_project(self.user, 'A')
        self.assertEqual(generate_project_title(), '小说2')

    def test_unique_title_per_user(self):
        """同一用户不允许重名项目"""
        from django.db.utils import IntegrityError
        _create_project(self.user, '重名')
        with self.assertRaises(IntegrityError):
            _create_project(self.user, '重名')


# ========== 书名 / 简介 LLM 辅助函数测试 ==========

class ProjectTitleDescriptionHelperTest(TestCase):
    """辅助函数：统一封装层 + JSON / TEXT 解析"""

    def setUp(self):
        self.user = _create_user('project_helper_user')
        self.project = _create_project(self.user, '辅助函数项目')

    # ---- suggest_title_candidates ----

    @patch('apps.project.views.get_llm_client')
    def test_candidates_from_outline_list(self, mock_get):
        """顶层对象 {'titles': [...]}：截取前 5 个"""
        mock_get.return_value = _FakeLLMClient(invoke_result=LLMResponse(
            type='json',
            data={'titles': ['书名1', '书名2', '书名3', '书名4', '书名5', '书名6']},
            raw_content='{"titles":[...]}',
        ))
        titles = suggest_title_candidates(outline='大纲', user=self.user, project=self.project)
        self.assertEqual(titles, ['书名1', '书名2', '书名3', '书名4', '书名5'])
        self.assertEqual(mock_get.call_args.kwargs['response_format'], ResponseFormat.JSON)
        self.assertEqual(mock_get.call_args.kwargs['task_type'], 'project_title_candidates')
        self.assertEqual(mock_get.call_args.kwargs['json_schema'], PROJECT_TITLE_SCHEMA)

    @patch('apps.project.views.get_llm_client')
    def test_candidates_from_title_dict(self, mock_get):
        """基于当前书名改写：对象形式 {'titles': [...]}"""
        mock_get.return_value = _FakeLLMClient(invoke_result=LLMResponse(
            type='json', data={'titles': ['A', 'B']}, raw_content='{}',
        ))
        self.assertEqual(
            suggest_title_candidates(title='旧名', user=self.user, project=self.project), ['A', 'B'],
        )

    @patch('apps.project.views.get_llm_client')
    def test_candidates_without_any_input_skips_llm(self, mock_get):
        """书名与大纲都没有时直接返回空列表，不调用 LLM"""
        self.assertEqual(
            suggest_title_candidates(user=self.user, project=self.project), [],
        )
        mock_get.assert_not_called()

    @patch('apps.project.views.get_llm_client')
    def test_candidates_parse_error(self, mock_get):
        """解析失败返回空列表，不向上抛"""
        mock_get.return_value = _FakeLLMClient(invoke_error=ParseError('no json'))
        self.assertEqual(
            suggest_title_candidates(outline='大纲', user=self.user, project=self.project), [],
        )

    @patch('apps.project.views.get_llm_client')
    def test_candidates_unexpected_shape(self, mock_get):
        """非数组 / 非 titles 结构返回空列表"""
        mock_get.return_value = _FakeLLMClient(invoke_result=LLMResponse(
            type='json', data='not-a-list', raw_content='x',
        ))
        self.assertEqual(
            suggest_title_candidates(outline='大纲', user=self.user, project=self.project), [],
        )

    # ---- enhance_project_info ----

    @patch('apps.project.views.get_llm_client')
    def test_enhance_project_info_returns_dict(self, mock_get):
        """核心函数返回 {title, description}"""
        mock_get.return_value = _FakeLLMClient(chain_result=LLMResponse(
            type='json', data={'title': '新书名', 'description': '新简介'}, raw_content='{}',
        ))
        result = enhance_project_info(
            title='旧名', description='旧简介', user=self.user, project=self.project,
        )
        self.assertEqual(result, {'title': '新书名', 'description': '新简介'})
        self.assertEqual(mock_get.call_args.kwargs['task_type'], 'project_enhance_description')
        self.assertEqual(mock_get.call_args.kwargs['response_format'], ResponseFormat.JSON)
        self.assertEqual(mock_get.call_args.kwargs['json_schema'], PROJECT_INFO_SCHEMA)

    @patch('apps.project.views.get_llm_client')
    def test_enhance_project_info_keeps_disabled_side(self, mock_get):
        """未列入优化目标的一方原样返回（不信任模型输出）"""
        mock_get.return_value = _FakeLLMClient(chain_result=LLMResponse(
            type='json', data={'title': '模型臆造的书名', 'description': '新简介'},
            raw_content='{}',
        ))
        result = enhance_project_info(
            title='原书名', description='旧简介',
            optimize_title=False, user=self.user, project=self.project,
        )
        self.assertEqual(result['title'], '原书名')
        self.assertEqual(result['description'], '新简介')

    @patch('apps.project.views.get_llm_client')
    def test_enhance_project_info_from_scratch(self, mock_get):
        """书名与简介都为空（从大纲新建）时正常返回生成结果"""
        mock_get.return_value = _FakeLLMClient(chain_result=LLMResponse(
            type='json', data={'title': '原创书名', 'description': '新写简介'},
            raw_content='{}',
        ))
        result = enhance_project_info(
            outline='大纲内容', user=self.user, project=self.project,
        )
        self.assertEqual(result, {'title': '原创书名', 'description': '新写简介'})


# ========== 书名 / 简介建议接口测试 ==========

class ApiTitleSuggestViewLLMTest(TestCase):
    """`/api/projects/<pk>/title/suggest/`"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user('project_title_user')
        self.project = _create_project(self.user, '书名建议项目')

    def _post(self, data=None, pk=None):
        request = self.factory.post(
            '/x/', data=json.dumps(data or {}), content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        resp = ApiTitleSuggestView.as_view()(request, pk=pk or self.project.pk)
        return _finalize(resp)

    @patch('apps.project.views.get_llm_client')
    def test_suggest_from_project_outline(self, mock_get):
        """项目存在大纲时返回书名列表"""
        _create_outline(self.project, content='项目大纲内容')
        mock_get.return_value = _FakeLLMClient(invoke_result=LLMResponse(
            type='json', data={'titles': ['书名A', '书名B']}, raw_content='{"titles":[]}',
        ))
        body = json.loads(self._post().content)
        self.assertTrue(body['success'])
        self.assertEqual(body['titles'], ['书名A', '书名B'])

    def test_missing_outline_returns_message(self):
        """项目无大纲内容时提示"""
        body = json.loads(self._post().content)
        self.assertFalse(body['success'])
        self.assertEqual(body['message'], '请提供大纲内容')

    def test_project_not_found(self):
        """他人项目返回不存在"""
        other = _create_user('project_title_other')
        other_project = _create_project(other, '他人项目')
        body = json.loads(self._post(pk=other_project.pk).content)
        self.assertFalse(body['success'])
        self.assertEqual(body['message'], '项目不存在')


class ApiDescriptionSuggestViewLLMTest(TestCase):
    """`/api/projects/<pk>/description/suggest/`"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user('project_desc_user')
        self.project = _create_project(self.user, '简介建议项目')

    def _post(self, data=None, pk=None):
        request = self.factory.post(
            '/x/', data=json.dumps(data or {}), content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        resp = ApiDescriptionSuggestView.as_view()(request, pk=pk or self.project.pk)
        return _finalize(resp)

    @patch('apps.project.views.get_llm_client')
    def test_suggest_from_project_outline(self, mock_get):
        """遗留接口内部复用项目信息优化提示词，返回简介文本"""
        _create_outline(self.project, content='项目大纲内容')
        mock_get.return_value = _FakeLLMClient(chain_result=LLMResponse(
            type='json', data={'title': '原创书名', 'description': '一段简介'},
            raw_content='{}',
        ))
        body = json.loads(self._post().content)
        self.assertTrue(body['success'])
        self.assertEqual(body['description'], '一段简介')
        self.assertEqual(mock_get.call_args.kwargs['task_type'], 'project_enhance_description')

    def test_missing_outline_returns_message(self):
        """无大纲时提示"""
        body = json.loads(self._post().content)
        self.assertFalse(body['success'])
        self.assertEqual(body['message'], '请提供大纲内容')


# ========== AI 完善描述接口测试 ==========

class ApiEnhanceDescriptionViewLLMTest(TestCase):
    """`/api/projects/<pk>/description-optimization/`"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user('project_enhance_user')
        self.project = _create_project(self.user, '完善描述项目')

    def _post(self, data=None, pk=None):
        request = self.factory.post(
            '/x/', data=json.dumps(data or {}), content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        resp = ApiEnhanceDescriptionView.as_view()(request, pk=pk)
        return _finalize(resp)

    def test_empty_title_and_description_rejected(self):
        """书名与描述都为空时返回错误，不调用 LLM"""
        with patch('apps.project.views.get_llm_client') as mock_get:
            body = json.loads(self._post({'title': '  ', 'description': '  '}).content)
        self.assertFalse(body['success'])
        self.assertEqual(body['error'], '请提供书名或描述内容')
        mock_get.assert_not_called()

    def test_no_optimize_target_rejected(self):
        """优化目标全关时返回错误，不调用 LLM"""
        with patch('apps.project.views.get_llm_client') as mock_get:
            body = json.loads(self._post({
                'title': '书名', 'description': '描述',
                'optimize_title': False, 'optimize_description': False,
            }).content)
        self.assertFalse(body['success'])
        self.assertEqual(body['error'], '请至少选择一项优化目标')
        mock_get.assert_not_called()

    @patch('apps.project.views.get_llm_client')
    def test_enhance_title_only_keeps_description(self, mock_get):
        """只优化书名时，简介原样返回（不信任模型输出）"""
        mock_get.return_value = _FakeLLMClient(chain_result=LLMResponse(
            type='json', data={'title': '新书名', 'description': '模型臆造的简介'},
            raw_content='{}',
        ))
        body = json.loads(self._post({
            'title': '旧书名', 'description': '原描述', 'optimize_description': False,
        }, pk=self.project.pk).content)
        self.assertTrue(body['success'])
        self.assertEqual(body['title'], '新书名')
        self.assertEqual(body['description'], '原描述')

    @patch('apps.project.views.get_llm_client')
    def test_enhance_without_context_returns_notice(self, mock_get):
        """无世界观与大纲时降级：used_context 为空并返回 notice"""
        mock_get.return_value = _FakeLLMClient(chain_result=LLMResponse(
            type='json', data={'title': '新书名', 'description': '新描述'},
            raw_content='{}',
        ))
        body = json.loads(self._post(
            {'title': '旧书名', 'description': '原描述'}, pk=self.project.pk,
        ).content)
        self.assertTrue(body['success'])
        self.assertEqual(body['used_context'], [])
        self.assertTrue(body['notice'])

    @patch('apps.project.views.get_llm_client')
    def test_enhance_with_outline_only_notice_mentions_worldview(self, mock_get):
        """只取到大纲时，notice 提示缺少世界观"""
        _create_outline(self.project, content='大纲内容')
        mock_get.return_value = _FakeLLMClient(chain_result=LLMResponse(
            type='json', data={'title': '新书名', 'description': '新描述'},
            raw_content='{}',
        ))
        body = json.loads(self._post(
            {'title': '旧书名', 'description': '原描述'}, pk=self.project.pk,
        ).content)
        self.assertEqual(body['used_context'], ['outline'])
        self.assertIn('世界观', body['notice'])

    @patch('apps.project.views.get_llm_client')
    def test_enhance_with_full_context_has_no_notice(self, mock_get):
        """世界观与大纲齐备时：used_context 全量且 notice 为空"""
        _create_outline(self.project, content='大纲内容')
        WorldView.objects.create(
            project=self.project, version=1, content='世界观内容',
        )
        mock_get.return_value = _FakeLLMClient(chain_result=LLMResponse(
            type='json', data={'title': '新书名', 'description': '新描述'},
            raw_content='{}',
        ))
        body = json.loads(self._post(
            {'title': '旧书名', 'description': '原描述'}, pk=self.project.pk,
        ).content)
        self.assertTrue(body['success'])
        self.assertEqual(body['used_context'], ['outline', 'worldview'])
        self.assertEqual(body['notice'], '')

    @patch('apps.project.views.get_llm_client')
    def test_enhance_with_worldview_only_notice_mentions_outline(self, mock_get):
        """只有世界观时，notice 提示缺少大纲"""
        WorldView.objects.create(
            project=self.project, version=1, content='世界观内容',
        )
        mock_get.return_value = _FakeLLMClient(chain_result=LLMResponse(
            type='json', data={'title': '新书名', 'description': '新描述'},
            raw_content='{}',
        ))
        body = json.loads(self._post(
            {'title': '旧书名', 'description': '原描述'}, pk=self.project.pk,
        ).content)
        self.assertEqual(body['used_context'], ['worldview'])
        self.assertIn('大纲', body['notice'])

    @patch('apps.project.views.get_llm_client')
    def test_enhance_returns_parsed_json(self, mock_get):
        """标准 JSON 输出：title / description 直接返回"""
        _create_outline(self.project, content='大纲内容')
        mock_get.return_value = _FakeLLMClient(chain_result=LLMResponse(
            type='json', data={'title': '新书名', 'description': '新描述'},
            raw_content='{"title": "新书名", "description": "新描述"}',
        ))
        body = json.loads(self._post(
            {'title': '旧书名', 'description': '原描述'}, pk=self.project.pk,
        ).content)
        self.assertTrue(body['success'])
        self.assertEqual(body['title'], '新书名')
        self.assertEqual(body['description'], '新描述')
        self.assertEqual(mock_get.call_args.kwargs['task_type'], 'project_enhance_description')
        self.assertEqual(mock_get.call_args.kwargs['response_format'], ResponseFormat.JSON)

    @patch('apps.project.views.get_llm_client')
    def test_enhance_title_falls_back_to_input(self, mock_get):
        """模型未返回 title 时回退为入参 title"""
        mock_get.return_value = _FakeLLMClient(chain_result=LLMResponse(
            type='json', data={'description': '只有描述'}, raw_content='{}',
        ))
        body = json.loads(self._post(
            {'title': '入参书名', 'description': '原描述'}, pk=self.project.pk,
        ).content)
        self.assertEqual(body['title'], '入参书名')
        self.assertEqual(body['description'], '只有描述')

    @patch('apps.project.views.get_llm_client')
    def test_enhance_error_returns_failure(self, mock_get):
        """LLM 异常时返回 success=False（不再 500）"""
        mock_get.return_value = _FakeLLMClient(chain_error=RuntimeError('boom'))
        resp = self._post({'description': '原描述'}, pk=self.project.pk)
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.content)
        self.assertFalse(body['success'])

    def test_project_not_found(self):
        """他人项目返回不存在"""
        other = _create_user('project_enhance_other')
        other_project = _create_project(other, '他人完善项目')
        body = json.loads(self._post(
            {'description': '原描述'}, pk=other_project.pk,
        ).content)
        self.assertFalse(body['success'])
        self.assertEqual(body['error'], '项目不存在')

    @patch('apps.project.views.get_llm_client')
    def test_enhance_without_project_id(self, mock_get):
        """无 pk（通用入口）也能返回结果"""
        mock_get.return_value = _FakeLLMClient(chain_result=LLMResponse(
            type='json', data={'title': 'T', 'description': 'D'}, raw_content='{}',
        ))
        body = json.loads(self._post({'description': '原描述'}).content)
        self.assertTrue(body['success'])
        self.assertEqual(body['title'], 'T')


# ========== 书名候选接口测试 ==========

class ApiTitleCandidatesViewLLMTest(TestCase):
    """`/api/projects/<pk>/title/candidates/`"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user('project_candidates_user')
        self.project = _create_project(self.user, '书名候选项目')

    def _post(self, data=None, pk=None):
        request = self.factory.post(
            '/x/', data=json.dumps(data or {}), content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        resp = ApiTitleCandidatesView.as_view()(request, pk=pk or self.project.pk)
        return _finalize(resp)

    @patch('apps.project.views.get_llm_client')
    def test_candidates_from_current_title(self, mock_get):
        """传入书名时基于当前书名改写"""
        mock_get.return_value = _FakeLLMClient(invoke_result=LLMResponse(
            type='json', data={'titles': ['命名A', '命名B']}, raw_content='{"titles":[]}',
        ))
        body = json.loads(self._post({'title': '旧书名'}).content)
        self.assertTrue(body['success'])
        self.assertEqual(body['titles'], ['命名A', '命名B'])
        self.assertEqual(body['used_context'], ['title'])
        self.assertEqual(mock_get.call_args.kwargs['task_type'], 'project_title_candidates')

    @patch('apps.project.views.get_llm_client')
    def test_candidates_from_outline(self, mock_get):
        """未传书名时基于大纲发散"""
        _create_outline(self.project, content='大纲内容')
        mock_get.return_value = _FakeLLMClient(invoke_result=LLMResponse(
            type='json', data={'titles': ['书名A', '书名B']}, raw_content='{"titles":[]}',
        ))
        body = json.loads(self._post().content)
        self.assertTrue(body['success'])
        self.assertEqual(body['titles'], ['书名A', '书名B'])
        self.assertEqual(body['used_context'], ['outline'])

    def test_candidates_without_material(self):
        """无书名也无大纲时返回空列表 + notice，不报错、不调用 LLM"""
        with patch('apps.project.views.get_llm_client') as mock_get:
            body = json.loads(self._post().content)
        self.assertTrue(body['success'])
        self.assertEqual(body['titles'], [])
        self.assertTrue(body['notice'])
        mock_get.assert_not_called()

    def test_project_not_found(self):
        """他人项目返回不存在"""
        other = _create_user('project_candidates_other')
        other_project = _create_project(other, '他人候选项目')
        body = json.loads(self._post(pk=other_project.pk).content)
        self.assertFalse(body['success'])
        self.assertEqual(body['message'], '项目不存在')

    @patch('apps.project.views.get_llm_client')
    def test_llm_error_returns_failure(self, mock_get):
        """LLM 异常时返回 success=False"""
        _create_outline(self.project, content='大纲内容')
        mock_get.return_value = _FakeLLMClient(invoke_error=RuntimeError('boom'))
        body = json.loads(self._post().content)
        self.assertFalse(body['success'])
        self.assertEqual(body['message'], 'boom')


# ========== BaseAPIView 转发封装层测试 ==========

class _FakeUsageMessage:
    """模拟 LangChain AIMessage 的 `usage_metadata`"""

    def __init__(self, usage_metadata):
        self.usage_metadata = usage_metadata


class BaseAPIViewForwardTest(TestCase):
    """P37：sse_event / sse_response / log_token_usage 转发统一封装层"""

    def test_sse_event_flattens_data(self):
        """data 平铺到顶层"""
        raw = BaseAPIView.sse_event('complete', {'content': '正文', 'n': 1})
        self.assertTrue(raw.startswith('data: '))
        payload = json.loads(raw[len('data: '):].strip())
        self.assertEqual(payload['type'], 'complete')
        self.assertEqual(payload['content'], '正文')
        self.assertEqual(payload['n'], 1)

    def test_sse_event_without_data(self):
        """无 data 时仅保留 type"""
        payload = json.loads(BaseAPIView.sse_event('error')[
            len('data: '):].strip())
        self.assertEqual(payload, {'type': 'error'})

    def test_sse_response_headers(self):
        """三个响应头（P44）"""
        resp = BaseAPIView.sse_response(lambda: iter(['data: {"type":"complete"}\n\n']))
        self.assertEqual(resp['Content-Type'], 'text/event-stream')
        self.assertEqual(resp['Cache-Control'], 'no-cache')
        self.assertEqual(resp['X-Accel-Buffering'], 'no')

    def test_sse_response_streams_items(self):
        """生成器内容原样输出"""
        resp = BaseAPIView.sse_response(lambda: iter(['a', 'b']), timeout=5)
        self.assertEqual(b''.join(resp.streaming_content), b'ab')

    @patch('agent.llm_client.log_usage_record')
    def test_log_token_usage_from_stream_chunk(self, mock_log):
        """流式模式：从 usage_result 提取 usage"""
        usage_chunk = _FakeUsageMessage({
            'input_tokens': 10, 'output_tokens': 5,
            'input_token_details': {'cache_read': 2},
        })
        BaseAPIView.log_token_usage('demo_task', result=None, usage_result=usage_chunk,
                                    user=None, project=None)
        kwargs = mock_log.call_args.kwargs
        self.assertEqual(kwargs['task_type'], 'demo_task')
        self.assertEqual(kwargs['usage']['input_tokens'], 10)
        self.assertEqual(kwargs['usage']['output_tokens'], 5)

    @patch('agent.llm_client.log_usage_record')
    def test_log_token_usage_from_result(self, mock_log):
        """非流式模式：从 result 提取 usage"""
        result = _FakeUsageMessage({'input_tokens': 3, 'output_tokens': 4})
        BaseAPIView.log_token_usage('demo_task', result=result)
        self.assertEqual(mock_log.call_args.kwargs['usage']['output_tokens'], 4)

    @patch('agent.llm_client.log_usage_record')
    def test_log_token_usage_manual_tokens(self, mock_log):
        """手动模式：直接传 input/output tokens"""
        BaseAPIView.log_token_usage('demo_task', input_tokens=7, output_tokens=8)
        kwargs = mock_log.call_args.kwargs
        self.assertEqual(kwargs['input_tokens'], 7)
        self.assertEqual(kwargs['output_tokens'], 8)
        self.assertNotIn('usage', kwargs)

    @patch('agent.llm_client.log_usage_record')
    def test_log_token_usage_skips_when_no_tokens(self, mock_log):
        """无任何 token 时跳过记录"""
        BaseAPIView.log_token_usage('demo_task')
        mock_log.assert_not_called()

    @patch('agent.llm_client.log_usage_record')
    def test_log_token_usage_carries_request_id(self, mock_log):
        """本转发路径不经过 LLMClient，必须自行带非空 request_id（防空值坍缩）"""
        BaseAPIView.log_token_usage('demo_task', input_tokens=7, output_tokens=8)
        request_id = mock_log.call_args.kwargs['request_id']
        self.assertTrue(request_id)

    @patch('agent.llm_client.log_usage_record')
    def test_log_token_usage_request_id_unique_per_call(self, mock_log):
        """每条记录拿到独立 request_id"""
        BaseAPIView.log_token_usage('demo_task', input_tokens=1, output_tokens=1)
        BaseAPIView.log_token_usage('demo_task', input_tokens=1, output_tokens=1)
        first, second = (call.kwargs['request_id'] for call in mock_log.call_args_list)
        self.assertNotEqual(first, second)

    def test_get_chunk_text_handles_list_content(self):
        """chunk 文本提取兼容 list / str / 其他类型"""
        self.assertEqual(BaseAPIView.get_chunk_text(
            MagicMock(content=[{'text': 'a'}, {'text': 'b'}])), 'ab')
        self.assertEqual(BaseAPIView.get_chunk_text(MagicMock(content='abc')), 'abc')
        self.assertEqual(BaseAPIView.get_chunk_text(MagicMock(content=123)), '123')

    def test_get_chunk_text_without_content_attr(self):
        """无 content 属性时回退 str()"""
        self.assertEqual(BaseAPIView.get_chunk_text('raw'), 'raw')


class BaseAPIViewQueryTest(TestCase):
    """BaseAPIView 项目查询与知识库结果格式化"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user('project_base_user')
        self.project = _create_project(self.user, '基类项目')

    def _request(self, method='get', data=None):
        if method == 'get':
            request = self.factory.get('/x/')
        else:
            request = self.factory.post(
                '/x/', data=json.dumps(data or {}), content_type='application/json',
            )
        force_authenticate(request, user=self.user)
        request.user = self.user
        return request

    def test_get_project_by_pk(self):
        """按 pk 获取项目"""
        project, err = BaseAPIView().get_project(self._request(), pk=self.project.pk)
        self.assertIsNone(err)
        self.assertEqual(project.pk, self.project.pk)

    def test_get_project_missing_id(self):
        """缺少 project_id 返回 400"""
        project, err = BaseAPIView().get_project(self._request('post', {}))
        self.assertIsNone(project)
        self.assertEqual(err.status_code, 400)

    def test_get_project_not_found(self):
        """他人项目返回 404"""
        other = _create_user('project_base_other')
        other_project = _create_project(other, '他人基类项目')
        project, err = BaseAPIView().get_project(self._request(), pk=other_project.pk)
        self.assertIsNone(project)
        self.assertEqual(err.status_code, 404)

    def test_get_project_or_404_raises(self):
        """get_project_or_404 对他人项目抛 404"""
        from django.http import Http404
        other = _create_user('project_base_other2')
        other_project = _create_project(other, '他人基类项目2')
        with self.assertRaises(Http404):
            BaseAPIView().get_project_or_404(self._request(), other_project.pk)

    def test_format_knowledge_result(self):
        """知识库结果按类型拼接为 (世界观, 角色, 附加上下文)"""
        worldview, characters, extra = BaseAPIView._format_knowledge_result({
            'worldview': [{'content': '世界观A'}],
            'character': [{'content': '角色A'}],
            'outline': [{'content': '大纲A'}],
            'chapter': [{'content': '[第1卷 第1章]章A'}],
            'timeline_event': [{'content': '事件A'}],
        })
        self.assertEqual(worldview, '世界观A')
        self.assertEqual(characters, '角色A')
        self.assertIn('【大纲】', extra)
        # 卷号 / 章节号由 retriever 以「[第N卷 第M章]」前缀写进 content；这里不再读 metadata
        self.assertIn('【章节片段】\n[第1卷 第1章]章A', extra)
        # 时间线事件必须进入附加上下文，否则索引写入无收益
        self.assertIn('【时间线事件】\n事件A', extra)

    def test_format_knowledge_result_drops_volume_and_note(self):
        """卷 / 随手记已退出向量检索

        即使检索结果里混入这两类（重建前遗留的历史向量），也不得进入生成上下文。
        """
        _, _, extra = BaseAPIView._format_knowledge_result({
            'outline': [{'content': '大纲A'}],
            'volume': [{'content': '[第1卷]卷A'}],
            'note': [{'content': '灵感A'}],
        })
        self.assertIn('【大纲】\n大纲A', extra)
        self.assertNotIn('卷A', extra)
        self.assertNotIn('灵感A', extra)

    def test_format_knowledge_result_empty(self):
        """空结果返回占位文案"""
        worldview, characters, extra = BaseAPIView._format_knowledge_result({})
        self.assertEqual(worldview, '（暂无世界观设定）')
        self.assertEqual(characters, '（暂无人物设定）')
        self.assertEqual(extra, '')


class KnowledgeContextOutlineVersionTest(TestCase):
    """修复：Outline.is_current 已被迁移 0006 移除，知识库检索改为取“最新已定稿大纲”版本，
    不再因过滤不存在的字段抛 FieldError 而恒降级"""

    def setUp(self):
        self.user = _create_user('kb_outline_user')
        self.project = _create_project(self.user, '知识库项目')

    @patch('apps.knowledge.retriever.KnowledgeRetriever')
    def test_uses_latest_locked_outline(self, mock_retriever_cls):
        """传入最新的已锁定大纲 pk（未锁定 / 已删除版本不参与）"""
        _create_outline(self.project, content='v1', version=1, is_locked=True)
        v2 = _create_outline(self.project, content='v2', version=2, is_locked=True)
        # 未锁定的更高版本（知识库不索引未锁定大纲）
        _create_outline(self.project, content='v3', version=3, is_locked=False)
        # 已删除的锁定版本
        deleted = _create_outline(self.project, content='v4', version=4, is_locked=True)
        Outline.objects.filter(pk=deleted.pk).update(is_deleted=True)

        mock_search = mock_retriever_cls.return_value.search_project_with_scores
        mock_search.return_value = []

        BaseAPIView().get_knowledge_context(self.project, query_text='查询')

        mock_search.assert_called_once()
        self.assertEqual(mock_search.call_args.kwargs['outline_version_id'], v2.pk)

    @patch('apps.knowledge.retriever.KnowledgeRetriever')
    def test_no_locked_outline_passes_none(self, mock_retriever_cls):
        """无已锁定大纲时传 None（不过滤），且不触发降级"""
        _create_outline(self.project, content='draft', version=1, is_locked=False)

        mock_search = mock_retriever_cls.return_value.search_project_with_scores
        mock_search.return_value = []

        BaseAPIView().get_knowledge_context(self.project)

        mock_search.assert_called_once()
        self.assertIsNone(mock_search.call_args.kwargs['outline_version_id'])

    @patch('apps.knowledge.retriever.KnowledgeRetriever')
    def test_explicit_outline_version_uses_bound_worldview(self, mock_retriever_cls):
        """显式传入来源大纲时，世界观版本收窄为「该大纲绑定的世界观版本」（P3）"""
        world_v1 = WorldView.objects.create(
            project=self.project, version=1, content='世界观v1', is_locked=True,
        )
        world_v2 = WorldView.objects.create(
            project=self.project, version=2, content='世界观v2', is_locked=True,
        )
        outline = _create_outline(
            self.project, content='大纲', version=1, is_locked=True, worldview=world_v1,
        )

        mock_search = mock_retriever_cls.return_value.search_project_with_scores
        mock_search.return_value = []

        BaseAPIView().get_knowledge_context(
            self.project, outline_version_id=outline.pk,
        )

        kwargs = mock_search.call_args.kwargs
        self.assertEqual(kwargs['outline_version_id'], outline.pk)
        # 取大纲绑定世界观 v1，而非最新的 v2
        self.assertEqual(kwargs['worldview_version'], world_v1.version)
        self.assertNotEqual(kwargs['worldview_version'], world_v2.version)


# ========== project.utils 公共工具测试 ==========

class ProjectUtilsHelperTest(TestCase):
    """题材 fallback / JSON 解析工具 / 补丁结构校验"""

    def test_get_genre_label_exact(self):
        """精确匹配题材中文名"""
        self.assertEqual(get_genre_label('xuanhuan'), '玄幻/仙侠')

    def test_get_genre_label_parent_fallback(self):
        """子题材回退到父题材"""
        self.assertEqual(get_genre_label('history/chuan_yue'), '历史/架空')

    def test_get_genre_label_unknown(self):
        """未知题材回退为通用"""
        self.assertEqual(get_genre_label('unknown'), '通用')

    def test_get_genre_guide_three_level_fallback(self):
        """三级 fallback：精确 → 父题材 → general"""
        guides = {'a/b': 'AB', 'a': 'A', 'general': 'G'}
        self.assertEqual(get_genre_guide('a/b', guides), 'AB')

        guides_no_exact = {'a': 'A', 'general': 'G'}
        self.assertEqual(get_genre_guide('a/b', guides_no_exact), 'A')
        self.assertEqual(get_genre_guide('z', guides_no_exact), 'G')

    def test_strip_think(self):
        """剥离 think 标签"""
        self.assertEqual(strip_think('<think>r</think>answer'), 'answer')
        self.assertEqual(strip_think('answer'), 'answer')

    def test_extract_json_str(self):
        """定位 JSON 文本"""
        self.assertEqual(extract_json_str('noise {"patch_list": []} tail'),
                         '{"patch_list": []}')
        self.assertIsNone(extract_json_str('no json here'))

    def test_strict_parse(self):
        """严格解析：成功返回数据，失败返回 None"""
        self.assertEqual(strict_parse('{"a": 1}'), {'a': 1})
        self.assertIsNone(strict_parse('{bad}'))
        self.assertIsNone(strict_parse(''))

    def test_detect_truncated(self):
        """截断判定：finish_reason / 括号配平"""
        self.assertTrue(detect_truncated('{"a": 1}', finish_reason='length'))
        self.assertTrue(detect_truncated('{"a": 1'))
        self.assertFalse(detect_truncated('{"a": 1}'))

    def test_validate_patch_data(self):
        """补丁结构校验"""
        self.assertTrue(validate_patch_data({
            'patch_list': [{'old_snippet': 'a', 'new_snippet': 'b'}],
            'reply': 'r', 'question': 'q', 'options': ['x'],
        }))
        self.assertFalse(validate_patch_data('not-dict'))
        self.assertFalse(validate_patch_data({'patch_list': 'not-list'}))
        self.assertFalse(validate_patch_data({'patch_list': [{'old_snippet': 1, 'new_snippet': 'b'}]}))
        self.assertFalse(validate_patch_data({'patch_list': [], 'reply': 1}))
        self.assertFalse(validate_patch_data({'patch_list': [], 'question': 1}))
        self.assertFalse(validate_patch_data({'patch_list': [], 'options': 'x'}))


# ========== 篇幅目标片段测试 ==========

class LengthTargetHintTest(TestCase):
    """build_length_target_hint：大纲构建 / 卷结构分析共享的篇幅目标片段"""

    def test_specified_words_converted_to_chapters(self):
        """指定字数时换算总章数，并提示收敛分卷"""
        hint = build_length_target_hint(1000000, 3000)
        self.assertIn('100 万字', hint)
        self.assertIn('每章最低 3000 字', hint)
        self.assertIn('约 333 章', hint)
        self.assertIn('分卷规划', hint)

    def test_specified_words_trims_trailing_zero(self):
        """万字文案不留多余小数位"""
        self.assertIn('120 万字', build_length_target_hint(1200000, 3000))
        self.assertIn('125.5 万字', build_length_target_hint(1255000, 3000))

    def test_missing_words_without_dialogue_lets_llm_decide(self):
        """未指定字数且无对话通道（卷结构分析）：由 LLM 自行决定"""
        hint = build_length_target_hint(0, 3000, ask_when_missing=False)
        self.assertIn('自行决定', hint)
        self.assertNotIn('question', hint)

    def test_missing_words_with_dialogue_asks_author(self):
        """未指定字数且有对话通道（大纲构建）：要求 LLM 向作者提问确认篇幅"""
        hint = build_length_target_hint(0, 3000, ask_when_missing=True)
        self.assertIn('question', hint)
        self.assertIn('options', hint)
        self.assertIn('照常', hint)

    def test_none_and_blank_min_words_fall_back_to_default(self):
        """计划字数为 None / 单章字数为 0 时按兜底值换算，不抛异常"""
        self.assertIn('自行决定', build_length_target_hint(None, 0))
        self.assertIn('每章最低 3000 字', build_length_target_hint(300000, 0))


# ========== 项目接口 CRUD 测试 ==========

class ProjectCrudApiTest(TestCase):
    """项目列表 / 创建 / 详情 / 统计接口"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user('project_crud_user')
        self.project = _create_project(self.user, 'CRUD项目')

    def _request(self, method, view, data=None, params=None, pk=None):
        if method == 'get':
            request = self.factory.get('/x/', params or {})
        else:
            request = getattr(self.factory, method)(
                '/x/', data=json.dumps(data or {}), content_type='application/json',
            )
        force_authenticate(request, user=self.user)
        kwargs = {'pk': pk} if pk is not None else {}
        return _finalize(view.as_view()(request, **kwargs))

    def test_list_projects(self):
        """项目列表返回当前用户项目"""
        body = json.loads(self._request('get', ApiProjectListView).content)
        self.assertTrue(body['success'])
        self.assertEqual([p['title'] for p in body['projects']], ['CRUD项目'])

    def test_create_project_duplicate_title(self):
        """同名项目返回 400"""
        resp = self._request('post', ApiProjectCreateView, {'title': 'CRUD项目'})
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(json.loads(resp.content)['error'], '该项目名称已存在')

    def test_create_project_success(self):
        """创建项目成功，并同步创建世界观文档与构建中的大纲"""
        resp = self._request('post', ApiProjectCreateView, {
            'title': '新项目', 'description': '描述', 'genre': 'scifi',
        })
        body = json.loads(resp.content)
        self.assertTrue(body['success'], body)
        self.assertEqual(body['project']['title'], '新项目')
        self.assertEqual(body['project']['genre'], 'scifi')
        created = ProjectList.objects.get(pk=body['project']['id'])
        self.assertTrue(Outline.objects.filter(project=created, version=0).exists())

    def test_create_project_invalid_genre_falls_back(self):
        """非法题材回退为 general"""
        body = json.loads(self._request('post', ApiProjectCreateView, {
            'title': '题材回退项目', 'genre': 'not-a-genre',
        }).content)
        self.assertTrue(body['success'], body)
        self.assertEqual(body['project']['genre'], 'general')

    def test_create_project_with_word_settings(self):
        """创建时接收「每章最低字数」与「计划字数」（此前会在创建时被静默丢弃）"""
        body = json.loads(self._request('post', ApiProjectCreateView, {
            'title': '字数项目', 'min_words_per_chapter': 4000, 'planned_words': 1000000,
        }).content)
        self.assertTrue(body['success'], body)
        created = ProjectList.objects.get(pk=body['project']['id'])
        self.assertEqual(created.min_words_per_chapter, 4000)
        self.assertEqual(created.planned_words, 1000000)

    def test_create_project_ignores_invalid_word_settings(self):
        """创建时越界字数被忽略，回落到模型默认值"""
        body = json.loads(self._request('post', ApiProjectCreateView, {
            'title': '越界字数项目',
            'min_words_per_chapter': 10, 'planned_words': 999,
        }).content)
        created = ProjectList.objects.get(pk=body['project']['id'])
        self.assertEqual(created.min_words_per_chapter, 3000)
        self.assertEqual(created.planned_words, 0)

    def test_create_project_planned_words_zero_allowed(self):
        """计划字数 0 合法：表示由 LLM 决定篇幅"""
        body = json.loads(self._request('post', ApiProjectCreateView, {
            'title': '零字数项目', 'planned_words': 0,
        }).content)
        created = ProjectList.objects.get(pk=body['project']['id'])
        self.assertEqual(created.planned_words, 0)

    def test_create_project_planned_words_non_numeric(self):
        """计划字数为非数字时忽略"""
        body = json.loads(self._request('post', ApiProjectCreateView, {
            'title': '非数字字数项目', 'planned_words': 'abc',
        }).content)
        created = ProjectList.objects.get(pk=body['project']['id'])
        self.assertEqual(created.planned_words, 0)

    def test_detail_get(self):
        """详情返回项目信息"""
        body = json.loads(self._request('get', ApiProjectDetailView, pk=self.project.pk).content)
        self.assertTrue(body['success'])
        self.assertEqual(body['project']['title'], 'CRUD项目')
        self.assertEqual(body['project']['planned_words'], 0)

    def test_detail_put_updates(self):
        """更新项目名 / 简介 / 题材 / 单章字数 / 计划字数"""
        resp = self._request('put', ApiProjectDetailView, {
            'title': '改名后', 'description': '新简介',
            'genre': 'scifi', 'min_words_per_chapter': 4000,
            'planned_words': 2000000,
        }, pk=self.project.pk)
        self.assertTrue(json.loads(resp.content)['success'])
        self.project.refresh_from_db()
        self.assertEqual(self.project.title, '改名后')
        self.assertEqual(self.project.description, '新简介')
        self.assertEqual(self.project.genre, 'scifi')
        self.assertEqual(self.project.min_words_per_chapter, 4000)
        self.assertEqual(self.project.planned_words, 2000000)

    def test_detail_put_planned_words_zero_resets(self):
        """计划字数可被重置回 0（恢复「由 LLM 决定」）"""
        self.project.planned_words = 1500000
        self.project.save()
        self._request('put', ApiProjectDetailView, {'planned_words': 0}, pk=self.project.pk)
        self.project.refresh_from_db()
        self.assertEqual(self.project.planned_words, 0)

    def test_detail_put_ignores_invalid_genre_and_words(self):
        """非法题材 / 越界字数被忽略"""
        self._request('put', ApiProjectDetailView, {
            'genre': 'not-a-genre', 'min_words_per_chapter': 10,
            'planned_words': 999,
        }, pk=self.project.pk)
        self.project.refresh_from_db()
        self.assertEqual(self.project.genre, 'general')
        self.assertEqual(self.project.min_words_per_chapter, 3000)
        self.assertEqual(self.project.planned_words, 0)

    def test_detail_delete_soft(self):
        """删除为软删除，并写入删除时间"""
        before = timezone.now()
        self._request('delete', ApiProjectDetailView, pk=self.project.pk)
        self.project.refresh_from_db()
        self.assertTrue(self.project.is_deleted)
        self.assertIsNotNone(self.project.deleted_at)
        self.assertGreaterEqual(self.project.deleted_at, before - timedelta(seconds=5))

    def test_detail_delete_keeps_project_stores(self):
        """软删可恢复，不再清空向量与图谱（清理由彻底删除负责）"""
        with patch('apps.knowledge.services.delete_project_stores') as mocked:
            resp = self._request('delete', ApiProjectDetailView, pk=self.project.pk)
        self.assertTrue(json.loads(resp.content)['success'])
        mocked.assert_not_called()

    def test_stats(self):
        """统计接口返回项目规模数据"""
        body = json.loads(self._request('get', ApiProjectStatsView, pk=self.project.pk).content)
        self.assertTrue(body['success'])
        self.assertIn('chapter_count', body)

    def test_list_default_excludes_deleted(self):
        """列表默认不含已删除书籍"""
        self._request('delete', ApiProjectDetailView, pk=self.project.pk)
        body = json.loads(self._request('get', ApiProjectListView).content)
        self.assertEqual(body['projects'], [])

    def test_list_deleted_param_returns_only_deleted(self):
        """?deleted=1 只返回已删除书籍，并带 is_deleted / deleted_at"""
        deleted_title = self.project.title
        self._request('delete', ApiProjectDetailView, pk=self.project.pk)
        _create_project(self.user, '存活书籍')

        body = json.loads(self._request('get', ApiProjectListView, params={'deleted': '1'}).content)
        self.assertEqual([p['title'] for p in body['projects']], [deleted_title])
        self.assertTrue(body['projects'][0]['is_deleted'])
        self.assertIsNotNone(body['projects'][0]['deleted_at'])

        alive = json.loads(self._request('get', ApiProjectListView).content)
        self.assertEqual([p['title'] for p in alive['projects']], ['存活书籍'])
        self.assertFalse(alive['projects'][0]['is_deleted'])
        self.assertIsNone(alive['projects'][0]['deleted_at'])

    def test_restore_success(self):
        """恢复书籍：标记回退且 deleted_at 清空"""
        self._request('delete', ApiProjectDetailView, pk=self.project.pk)
        resp = self._request('post', ApiProjectRestoreView, pk=self.project.pk)
        body = json.loads(resp.content)
        self.assertTrue(body['success'])
        self.assertEqual(body['title'], self.project.title)
        self.project.refresh_from_db()
        self.assertFalse(self.project.is_deleted)
        self.assertIsNone(self.project.deleted_at)

    def test_restore_renames_on_conflict(self):
        """恢复时同名存活书籍存在 → 自动改名且不冲突"""
        original_title = self.project.title
        self._request('delete', ApiProjectDetailView, pk=self.project.pk)
        # 软删后同名可被新书复用
        _create_project(self.user, original_title)

        body = json.loads(self._request('post', ApiProjectRestoreView, pk=self.project.pk).content)
        self.assertTrue(body['success'])
        self.assertEqual(body['title'], f'{original_title}（已恢复）')
        self.project.refresh_from_db()
        self.assertFalse(self.project.is_deleted)
        self.assertEqual(self.project.title, f'{original_title}（已恢复）')

    def test_restore_appends_suffix_on_repeat_conflict(self):
        """（已恢复）仍冲突时追加序号"""
        original_title = self.project.title
        self._request('delete', ApiProjectDetailView, pk=self.project.pk)
        _create_project(self.user, original_title)
        _create_project(self.user, f'{original_title}（已恢复）')

        body = json.loads(self._request('post', ApiProjectRestoreView, pk=self.project.pk).content)
        self.assertTrue(body['success'])
        self.assertEqual(body['title'], f'{original_title}（已恢复2）')

    def test_restore_not_deleted_returns_400(self):
        """恢复一本未删除的书 → 400"""
        resp = self._request('post', ApiProjectRestoreView, pk=self.project.pk)
        self.assertEqual(resp.status_code, 400)
        self.assertIn('未被删除', json.loads(resp.content)['error'])

    def test_purge_before_grace_returns_400(self):
        """已删除但未满 7 天 → 400 且提示剩余可恢复天数"""
        self._request('delete', ApiProjectDetailView, pk=self.project.pk)
        resp = self._request('delete', ApiProjectPurgeView, pk=self.project.pk)
        self.assertEqual(resp.status_code, 400)
        self.assertIn('犹豫期未满', json.loads(resp.content)['error'])
        self.assertIn('天', json.loads(resp.content)['error'])
        self.assertTrue(ProjectList.objects.filter(pk=self.project.pk).exists())

    def test_purge_after_grace_physically_deletes(self):
        """满 7 天 → 物理删除并清空向量与图谱"""
        self.project.is_deleted = True
        self.project.deleted_at = timezone.now() - timedelta(days=8)
        self.project.save()
        with patch('apps.knowledge.services.delete_project_stores') as mocked:
            resp = self._request('delete', ApiProjectPurgeView, pk=self.project.pk)
        self.assertTrue(json.loads(resp.content)['success'])
        self.assertFalse(ProjectList.objects.filter(pk=self.project.pk).exists())
        mocked.assert_called_once_with(self.project.pk)

    def test_purge_not_deleted_returns_400(self):
        """彻底删除一本未删除的书 → 400"""
        resp = self._request('delete', ApiProjectPurgeView, pk=self.project.pk)
        self.assertEqual(resp.status_code, 400)
        self.assertIn('未被删除', json.loads(resp.content)['error'])

    def test_soft_deleted_title_can_be_reused(self):
        """条件唯一约束：软删后书名可被新书复用"""
        title = self.project.title
        self._request('delete', ApiProjectDetailView, pk=self.project.pk)
        created = ProjectList.objects.create(user=self.user, title=title)
        self.assertEqual(created.title, title)


# ========== 遗留页面视图 / 表单式更新接口 ==========

class ProjectPageViewsTest(TestCase):
    """HTML 页面视图与表单式更新接口（历史遗留，前端 SPA 已不再调用）"""

    def setUp(self):
        self.factory = RequestFactory()
        self.user = _create_user('project_page_user')
        self.project = _create_project(self.user, '页面项目')

    def _get(self, view, project_id=None):
        request = self.factory.get('/x/')
        request.user = self.user
        kwargs = {'project_id': project_id} if project_id is not None else {}
        return view.as_view()(request, **kwargs)

    def _post(self, view, data, project_id=None):
        request = self.factory.post('/x/', data)
        request.user = self.user
        kwargs = {'project_id': project_id} if project_id is not None else {}
        return view.as_view()(request, **kwargs)

    def test_project_list_redirects_to_index(self):
        """根路径重定向到 index.html"""
        request = self.factory.get('/')
        request.user = self.user
        resp = ProjectListView.as_view()(request)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.url, '/index.html')

    def test_create_view_get_renders_index(self):
        """创建页 GET 渲染 index.html"""
        resp = self._get(ProjectCreateView)
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b'<', resp.content)

    def test_create_view_post_creates_project(self):
        """表单式创建项目后重定向到详情页"""
        resp = self._post(ProjectCreateView, {'title': '表单项目', 'description': '表单描述'})
        self.assertEqual(resp.status_code, 302)
        created = ProjectList.objects.get(user=self.user, title='表单项目')
        self.assertEqual(created.description, '表单描述')
        self.assertEqual(resp.url, f'/{created.pk}/')

    def test_create_view_post_blank_title_generates(self):
        """标题为空时自动生成标题"""
        resp = self._post(ProjectCreateView, {'title': '   '})
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(ProjectList.objects.filter(user=self.user).exclude(title='页面项目').exists())

    def test_project_detail_view_renders(self):
        """详情页渲染 project.html"""
        resp = self._get(ProjectDetailView, self.project.pk)
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b'<', resp.content)

    def test_update_title(self):
        """更新标题接口写入新标题"""
        resp = self._post(ProjectUpdateTitleView, {'title': '改名后'}, self.project.pk)
        self.assertEqual(json.loads(resp.content)['title'], '改名后')
        self.project.refresh_from_db()
        self.assertEqual(self.project.title, '改名后')

    def test_update_title_without_title_keeps_original(self):
        """未传标题时保持原标题"""
        resp = self._post(ProjectUpdateTitleView, {}, self.project.pk)
        self.assertEqual(json.loads(resp.content)['title'], '页面项目')
        self.project.refresh_from_db()
        self.assertEqual(self.project.title, '页面项目')

    def test_update_info(self):
        """更新标题与简介"""
        resp = self._post(
            ProjectUpdateInfoView,
            {'title': '新标题', 'description': '新简介'},
            self.project.pk,
        )
        self.assertTrue(json.loads(resp.content)['success'])
        self.project.refresh_from_db()
        self.assertEqual(self.project.title, '新标题')
        self.assertEqual(self.project.description, '新简介')

    def test_html_page_views_render(self):
        """各功能页面视图均渲染对应模板"""
        cases = [
            (OutlineBuilderView, b'<'),
            (TimelineView, b'<'),
            (VolumeView, b'<'),
            (ChapterGeneratorView, b'<'),
            (ContentManagerView, b'<'),
            (NoteView, b'<'),
            (CharacterView, b'<'),
            (GraphView, b'<'),
            (WorldviewView, b'<'),
            (WorldviewChatView, b'<'),
        ]
        for view, marker in cases:
            with self.subTest(view=view.__name__):
                resp = self._get(view, self.project.pk)
                self.assertEqual(resp.status_code, 200)
                self.assertIn(marker, resp.content)


# ========== 保存项目接口（含已废弃的自动保存接口） ==========

class ApiSaveProjectViewTest(TestCase):
    """ApiSaveProjectView / ApiAutoSaveChatView"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user('save_project_user')

    def _post(self, view, data):
        request = self.factory.post(
            '/x/', data=json.dumps(data), content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        return _finalize(view.as_view()(request))

    def _project_with_locked_worldview(self, title='保存项目'):
        project = _create_project(self.user, title)
        WorldView.objects.create(project=project, version=1, is_locked=True)
        return project

    def test_save_requires_locked_worldview(self):
        """未锁定世界观 → 400"""
        resp = self._post(ApiSaveProjectView, {'title': '待保存', 'outline': '内容'})
        self.assertEqual(resp.status_code, 400)
        self.assertIn('请先锁定世界观', json.loads(resp.content)['error'])

    def test_save_updates_project_and_writes_chat_history(self):
        """有 project_id + 已锁定世界观 → 更新项目、写构建中大纲与聊天记录"""
        project = self._project_with_locked_worldview()
        resp = self._post(ApiSaveProjectView, {
            'project_id': project.pk,
            'title': '改名后',
            'description': '新简介',
            'outline': '大纲正文',
            'messages': json.dumps([{'role': 'user', 'content': '你好'}]),
        })
        body = json.loads(resp.content)
        self.assertTrue(body['success'], body)
        project.refresh_from_db()
        self.assertEqual(project.title, '改名后')
        self.assertEqual(project.description, '新简介')
        building = Outline.objects.get(project=project, version=0)
        self.assertEqual(building.content, '大纲正文')
        self.assertTrue(
            OutlineChatHistory.objects.filter(outline=building, content='你好').exists()
        )

    def test_save_creates_project_when_no_id(self):
        """无 project_id → 先建项目，再因缺世界观返回 400"""
        resp = self._post(ApiSaveProjectView, {'title': '自动建项目', 'outline': '内容'})
        self.assertEqual(resp.status_code, 400)
        self.assertTrue(
            ProjectList.objects.filter(user=self.user, title='自动建项目').exists()
        )

    def test_save_version_one_created_then_reused(self):
        """首次保存创建 version=1，再次保存复用同一行并更新内容"""
        project = self._project_with_locked_worldview('版本项目')
        self._post(ApiSaveProjectView, {'project_id': project.pk, 'outline': '第一版'})
        self.assertEqual(Outline.objects.get(project=project, version=1).content, '第一版')
        self._post(ApiSaveProjectView, {'project_id': project.pk, 'outline': '第二版'})
        self.assertEqual(Outline.objects.filter(project=project, version=1).count(), 1)
        self.assertEqual(Outline.objects.get(project=project, version=1).content, '第二版')

    def test_save_without_outline_skips_version_creation(self):
        """outline 为空时不创建 version=1"""
        project = self._project_with_locked_worldview('空大纲项目')
        resp = self._post(ApiSaveProjectView, {'project_id': project.pk, 'outline': ''})
        self.assertTrue(json.loads(resp.content)['success'])
        self.assertFalse(Outline.objects.filter(project=project, version=1).exists())

    def test_auto_save_requires_locked_worldview(self):
        """已废弃接口：未锁定世界观 → 400"""
        resp = self._post(ApiAutoSaveChatView, {'title': '自动保存', 'outline': '内容'})
        self.assertEqual(resp.status_code, 400)

    def test_auto_save_with_create_version(self):
        """已废弃接口：create_version=true 时创建 version=1"""
        project = self._project_with_locked_worldview('自动保存项目')
        resp = self._post(ApiAutoSaveChatView, {
            'project_id': project.pk,
            'title': '自动保存项目',
            'description': '描述',
            'outline': '大纲',
            'create_version': 'true',
        })
        body = json.loads(resp.content)
        self.assertTrue(body['success'], body)
        project.refresh_from_db()
        self.assertEqual(project.description, '描述')
        self.assertTrue(Outline.objects.filter(project=project, version=1).exists())


# ========== 软删 / 恢复 / 彻底删除的异常兜底 ==========

class ProjectApiErrorBranchTest(TestCase):
    """三个写接口的异常兜底分支均返回 500"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user('error_branch_user')
        self.project = _create_project(self.user, '异常项目')

    def _request(self, method, view, pk):
        request = getattr(self.factory, method)(
            '/x/', data=json.dumps({}), content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        return _finalize(view.as_view()(request, pk=pk))

    def test_delete_save_failure_returns_500(self):
        """软删时写库失败 → 500"""
        with patch.object(ProjectList, 'save', side_effect=Exception('boom')):
            resp = self._request('delete', ApiProjectDetailView, self.project.pk)
        self.assertEqual(resp.status_code, 500)

    def test_restore_save_failure_returns_500(self):
        """恢复时写库失败 → 500"""
        self.project.is_deleted = True
        self.project.deleted_at = timezone.now()
        self.project.save()
        with patch.object(ProjectList, 'save', side_effect=Exception('boom')):
            resp = self._request('post', ApiProjectRestoreView, self.project.pk)
        self.assertEqual(resp.status_code, 500)

    def test_purge_store_cleanup_failure_returns_500(self):
        """彻底删除时清空向量索引失败 → 500"""
        self.project.is_deleted = True
        self.project.deleted_at = timezone.now() - timedelta(days=8)
        self.project.save()
        with patch(
            'apps.knowledge.services.delete_project_stores',
            side_effect=Exception('boom'),
        ):
            resp = self._request('delete', ApiProjectPurgeView, self.project.pk)
        self.assertEqual(resp.status_code, 500)


# ========== 详情版本视图 / 定稿 / 其余异常分支 ==========

class ProjectDetailExtraTest(TestCase):
    """详情接口的版本视图参数、定稿接口与剩余异常兜底"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user('detail_extra_user')
        self.project = _create_project(self.user, '详情项目')

    def _request(self, method, view, data=None, params=None, pk=None):
        if method == 'get':
            request = self.factory.get('/x/', params or {})
        else:
            request = getattr(self.factory, method)(
                '/x/', data=json.dumps(data or {}), content_type='application/json',
            )
        force_authenticate(request, user=self.user)
        kwargs = {'pk': pk} if pk is not None else {}
        return _finalize(view.as_view()(request, **kwargs))

    def test_detail_view_outline_returns_content(self):
        """view=outline 时返回该版本的正文"""
        outline = _create_outline(self.project, content='大纲正文', version=3)
        body = json.loads(self._request(
            'get', ApiProjectDetailView, params={'view': 'outline', 'version': outline.pk},
            pk=self.project.pk,
        ).content)
        self.assertTrue(body['success'])
        self.assertEqual(body['selected_outline']['content'], '大纲正文')

    def test_detail_view_outline_missing_version_is_ignored(self):
        """view=outline 但版本不存在 → 静默跳过，不报错"""
        body = json.loads(self._request(
            'get', ApiProjectDetailView, params={'view': 'outline', 'version': 999999},
            pk=self.project.pk,
        ).content)
        self.assertTrue(body['success'])

    def test_detail_put_duplicate_title_returns_400(self):
        """改名撞上同用户其它书名 → 400"""
        _create_project(self.user, '另一本书')
        resp = self._request('put', ApiProjectDetailView, {'title': '另一本书'}, pk=self.project.pk)
        self.assertEqual(resp.status_code, 400)

    def test_detail_put_invalid_min_words_is_ignored(self):
        """单章字数为非法字符串时忽略该字段"""
        resp = self._request(
            'put', ApiProjectDetailView, {'min_words_per_chapter': 'abc'}, pk=self.project.pk,
        )
        self.assertTrue(json.loads(resp.content)['success'])

    def test_create_view_blank_title_generates(self):
        """创建接口标题为空时自动生成标题"""
        body = json.loads(self._request('post', ApiProjectCreateView, {'title': '  '}).content)
        self.assertTrue(body['success'], body)
        self.assertTrue(body['project']['title'])

    def test_create_view_failure_returns_error(self):
        """创建过程中写入世界观失败 → 返回失败信息"""
        with patch('apps.project.views.WorldView') as mocked:
            mocked.objects.create.side_effect = Exception('boom')
            body = json.loads(self._request(
                'post', ApiProjectCreateView, {'title': '异常项目'},
            ).content)
        self.assertFalse(body['success'])
        self.assertEqual(body['error'], 'boom')

    def test_finalize_locks_latest_outline(self):
        """定稿：解锁旧版本、锁定最新版本并标记项目已定稿"""
        old = _create_outline(self.project, version=1, is_locked=True)
        latest = _create_outline(self.project, version=2)
        resp = self._request('post', ApiProjectFinalizeView, pk=self.project.pk)
        self.assertTrue(json.loads(resp.content)['success'])
        old.refresh_from_db()
        latest.refresh_from_db()
        self.project.refresh_from_db()
        self.assertFalse(old.is_locked)
        self.assertTrue(latest.is_locked)
        self.assertTrue(self.project.finalized)

    def test_save_project_failure_returns_error(self):
        """保存大纲时内部异常 → 返回失败信息"""
        WorldView.objects.create(project=self.project, version=1, is_locked=True)
        with patch(
            'apps.outline.models.Outline.get_or_create_building',
            side_effect=Exception('boom'),
        ):
            body = json.loads(self._request('post', ApiSaveProjectView, {
                'project_id': self.project.pk, 'outline': '正文',
            }).content)
        self.assertFalse(body['success'])
        self.assertEqual(body['message'], 'boom')

    def test_auto_save_failure_returns_error(self):
        """已废弃自动保存接口内部异常 → 返回失败信息"""
        WorldView.objects.create(project=self.project, version=1, is_locked=True)
        with patch(
            'apps.outline.models.Outline.get_or_create_building',
            side_effect=Exception('boom'),
        ):
            body = json.loads(self._request('post', ApiAutoSaveChatView, {
                'project_id': self.project.pk, 'outline': '正文',
            }).content)
        self.assertFalse(body['success'])
        self.assertEqual(body['error'], 'boom')

    def test_description_suggest_failure_returns_message(self):
        """AI 生成简介建议内部异常 → 返回失败信息"""
        with patch('apps.project.views.enhance_project_info', side_effect=Exception('boom')):
            body = json.loads(self._request(
                'post', ApiDescriptionSuggestView, {'outline': '正文'}, pk=self.project.pk,
            ).content)
        self.assertFalse(body['success'])
        self.assertEqual(body['message'], 'boom')
