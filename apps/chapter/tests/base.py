"""
chapter 测试公共基础设施

本模块**不是测试模块**（文件名不以 test_ 开头，不会被测试发现机制收集），
仅提供各测试文件共享的基类、假对象与 patch 工具：

- `_TestHelper`：`BaseChapterAPIView` 子类，用于测试 HTTP 层辅助方法
  （`get_chapter_or_error` / `validate_data`）；业务逻辑已迁至 services 层
- `_FakeLLMClient`：对齐 `LLMClient` 契约的假客户端
- `_read_sse`：消费 StreamingHttpResponse 并解析 SSE 事件
- `_ChapterLLMTestCase`：章节测试公共数据基类（用户 / 项目 / 大纲 / 卷 / 章节）
- `_ChapterViewTestCase`：在上一者基础上补充 GET、URL 参数与数据构造辅助
- `chapter_context_patches` / `chapter_quality_patches`：屏蔽重上下文与质量闭环的 patch 列表
"""
import json
from unittest.mock import patch, MagicMock

from django.test import TestCase
from django.contrib.auth.models import User
from rest_framework.test import APIRequestFactory, force_authenticate

from apps.project.models import ProjectList
from apps.outline.models import Outline
from apps.volume.models import Volume
from apps.volume.tests.factory import make_volume, make_volume_version
from apps.chapter.models import ChapterList
from apps.chapter.views import BaseChapterAPIView
from apps.chapter.services import ChapterContextService, ChapterQualityService, ChapterStateService


class _TestHelper(BaseChapterAPIView):
    """测试辅助类，用于访问 BaseChapterAPIView 的 HTTP 层方法"""
    pass


class _FakeLLMClient:
    """测试用 LLM 客户端（对齐 `LLMClient` 契约）

    - `runnable`：供视图组合 `prompt | client.runnable`
    - `stream` / `stream_chain`：SSE 视图消费的流式入口
    - `stream_structured`：任务侧消费的结构化容错入口（只取 `type='json'` 的 item）
    - `invoke` / `invoke_chain`：同步入口
    """

    def __init__(self, stream_items=None, invoke_result=None, invoke_error=None):
        self.stream_items = stream_items or []
        self.invoke_result = invoke_result
        self.invoke_error = invoke_error
        self.calls = []
        # 供视图读取的配置信息（对齐 LLMClient.config / .model）
        self.config = MagicMock(params={})
        self.model = 'fake-model'

    @property
    def runnable(self):
        from langchain_core.runnables import RunnableLambda
        return RunnableLambda(lambda _input: '')

    def stream(self, messages, response_format=None, **kwargs):
        self.calls.append({'method': 'stream', 'messages': messages,
                           'response_format': response_format})
        for item in self.stream_items:
            yield item

    def stream_chain(self, chain, input_vars=None, response_format=None):
        self.calls.append({'method': 'stream_chain', 'input_vars': input_vars,
                           'response_format': response_format})
        for item in self.stream_items:
            yield item

    def stream_structured(self, messages, **kwargs):
        self.calls.append({'method': 'stream_structured', 'messages': messages,
                           'kwargs': kwargs})
        for item in self.stream_items:
            yield item

    def invoke(self, messages, response_format=None, **kwargs):
        self.calls.append({'method': 'invoke', 'messages': messages,
                           'response_format': response_format})
        if self.invoke_error is not None:
            raise self.invoke_error
        return self.invoke_result

    def invoke_chain(self, chain, input_vars=None, response_format=None, **kwargs):
        self.calls.append({'method': 'invoke_chain', 'input_vars': input_vars,
                           'response_format': response_format})
        if self.invoke_error is not None:
            raise self.invoke_error
        return self.invoke_result


def _read_sse(response):
    """消费 StreamingHttpResponse，返回解析后的 SSE 事件列表"""
    raw = b''.join(response.streaming_content).decode('utf-8')
    events = []
    for line in raw.split('\n'):
        line = line.strip()
        if line.startswith('data: '):
            events.append(json.loads(line[len('data: '):]))
    return events


class _ChapterLLMTestCase(TestCase):
    """章节 LLM 接口测试公共基类"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = User.objects.create_user(username='chapter_llm_user', password='testpass123')
        self.project = ProjectList.objects.create(user=self.user, title='章节LLM测试项目')
        self.outline = Outline.objects.create(project=self.project, content='测试大纲', version=1)
        # 卷版本是下游数据的版本锚点（改造前为 Volume.version / Volume.outline）
        self.volume_version = make_volume_version(self.project, self.outline, version=1)
        self.volume = Volume.objects.create(
            project=self.project,
            volume_version=self.volume_version,
            volume_number=1,
            title='第1卷',
            summary='卷摘要',
            content='卷大纲内容',
            chapter_count=3,
        )
        self.chapter = ChapterList.objects.create(
            volume=self.volume,
            chapter_number=1,
            title='第1章',
            summary='章节概述',
            content='原始正文内容',
            status=ChapterList.STATUS_DRAFT,
        )
        # D2 门禁默认：卷锁定（定稿）后才可生成章节概述 / 正文
        self.volume.is_locked = True
        self.volume.save(update_fields=['is_locked'])

    def _post(self, view, data=None, **url_kwargs):
        """POST 请求；`url_kwargs` 用于补充 path 参数（如 `chapter_id=...`）"""
        request = self.factory.post('/x/', data=data or {}, content_type='application/json')
        force_authenticate(request, user=self.user)
        url_kwargs.setdefault('project_id', self.project.pk)
        return view.as_view()(request, **url_kwargs)


class _FakeRequest:
    """轻量请求对象：为直接调用需要 request.data 的辅助方法提供 data / user"""

    def __init__(self, data=None, user=None):
        self.data = data or {}
        self.user = user


class _ChapterViewTestCase(_ChapterLLMTestCase):
    """在 _ChapterLLMTestCase 基础上补充 GET / URL 参数 / 数据构造辅助"""

    def _drf_request(self, data=None):
        """构造直接调用辅助方法所需的请求对象"""
        return _FakeRequest(data, self.user)

    def _get(self, view, query=None, **url_kwargs):
        """GET 请求；`query` 为 query string，`url_kwargs` 为 path 参数"""
        request = self.factory.get('/x/', query or {})
        force_authenticate(request, user=self.user)
        url_kwargs.setdefault('project_id', self.project.pk)
        return view.as_view()(request, **url_kwargs)

    def _patch(self, view, data=None, **url_kwargs):
        """PATCH 请求；`url_kwargs` 用于补充 path 参数（如 `chapter_id=...`）"""
        request = self.factory.patch('/x/', data=data or {}, content_type='application/json')
        force_authenticate(request, user=self.user)
        url_kwargs.setdefault('project_id', self.project.pk)
        return view.as_view()(request, **url_kwargs)

    def _delete(self, view, data=None, **url_kwargs):
        """DELETE 请求；`url_kwargs` 用于补充 path 参数（如 `chapter_id=...`）"""
        request = self.factory.delete('/x/', data or {}, content_type='application/json')
        force_authenticate(request, user=self.user)
        url_kwargs.setdefault('project_id', self.project.pk)
        return view.as_view()(request, **url_kwargs)

    def _new_volume(self, **kwargs):
        """创建第二卷（避免与 setUp 中第一卷的 unique 约束冲突）

        `version` / `outline` 沿用旧口径：版本号 + 大纲，由工厂解析出卷版本。
        """
        version = kwargs.pop('version', 2)
        outline = kwargs.pop('outline', self.outline)
        defaults = dict(volume_number=2, title='第2卷', summary='卷二摘要', content='卷二大纲', chapter_count=2)
        defaults.update(kwargs)
        return make_volume(self.project, outline, version=version, **defaults)

    def _new_chapter(self, volume=None, **kwargs):
        """创建章节，默认无正文（STATUS_SUMMARY）"""
        defaults = dict(
            volume=volume or self.volume, chapter_number=2, title='新章',
            summary='新章概述', content='', status=ChapterList.STATUS_SUMMARY,
        )
        defaults.update(kwargs)
        return ChapterList.objects.create(**defaults)

    @staticmethod
    def _reset_to_summary(chapter, content=''):
        """把章节置为「仅有概述、无正文」状态"""
        chapter.content = content
        chapter.status = ChapterList.STATUS_SUMMARY
        chapter.save()


def chapter_context_patches():
    """屏蔽章节生成所需的全部重上下文（世界观 / 角色 / 时间线 / 地点 / 相邻章节 / 向量检索）"""
    return [
        patch.object(ChapterContextService, 'get_cornerstone_context',
                     return_value=('世界观', '人物', '卷大纲')),
        patch.object(ChapterContextService, 'get_project_outline', return_value='项目大纲'),
        patch.object(ChapterContextService, 'get_enhanced_adjacent_context', return_value=('', '')),
        patch.object(ChapterContextService, 'get_character_dynamic_states_context', return_value=''),
        patch.object(ChapterContextService, 'get_timeline_context', return_value=''),
        patch.object(ChapterContextService, 'get_location_context', return_value=''),
        patch.object(ChapterContextService, 'get_character_trajectories_context', return_value=''),
        patch.object(ChapterContextService, 'get_relationship_subgraph_context', return_value=''),
        patch.object(ChapterContextService, 'get_vector_retrieval_context', return_value=''),
        patch.object(BaseChapterAPIView, 'get_knowledge_context_for_chapter',
                     return_value=('', '', '')),
        patch.object(ChapterStateService, 'extract_and_update_character_states', return_value=None),
    ]


def chapter_quality_patches():
    """屏蔽质量闭环（审核 / 修复 / 复验），全部透传原文"""
    return [
        patch.object(ChapterContextService, 'get_prev_chapter_tail', return_value=''),
        patch.object(ChapterQualityService, 'auto_verify_fix_loop',
                     side_effect=lambda volume, content, *a, **k: (
                         content,
                         {'average': 95, 'low_dimensions': [], 'issues': [], 'scores': {}},
                     )),
        patch.object(ChapterQualityService, 'auto_rewrite_loop',
                     side_effect=lambda volume, content, *a, **k: content),
    ]
