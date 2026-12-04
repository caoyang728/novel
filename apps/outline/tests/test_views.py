"""
outline 接口测试

运行命令:
    python manage.py test apps.outline.tests.test_views --keepdb -v2
    python manage.py test apps.outline.tests.test_views.OutlineModelTest --keepdb
    python manage.py test apps.outline.tests.test_views.OutlineApplyPatchesTest --keepdb
    python manage.py test apps.outline.tests.test_views.OutlineSaveApiTest --keepdb
    python manage.py test apps.outline.tests.test_views.OutlineVersionApiTest --keepdb
    python manage.py test apps.outline.tests.test_views.OutlineChatHistoryDeleteTest --keepdb
    python manage.py test apps.outline.tests.test_views.OutlineStreamApiTest --keepdb
    python manage.py test apps.outline.tests.test_views.OutlineConflictCheckApiTest --keepdb
"""
import json
from unittest.mock import patch

from django.test import TestCase, RequestFactory
from django.contrib.auth.models import User
from rest_framework.test import force_authenticate

from apps.project.models import ProjectList as Project
from apps.worldview.models import WorldView
from apps.outline.models import Outline, OutlineChatHistory
from apps.outline.services import OutlineService
from apps.volume.models import Volume
from agent.llm_client import LLMResponse
from agent.parsers import ParseError
from apps.outline.views import (
    _apply_patches,
    ApiChatOutlineView,
    ApiSaveOutlineView,
    ApiLoadOutlineView,
    ApiOutlinesView,
    ApiOutlineDetailView,
    ApiLatestOutlineView,
    ApiOutlineLockView,
    ApiOutlineUnlockView,
    ApiOutlineDeleteView,
    ApiOutlineCleanupView,
    ApiOutlineCopySourcesView,
    ApiOutlineCopyContentView,
    ApiOutlineConflictCheckView,
    ApiChatHistoryDeleteView,
    ApiRestoreOutlineView,
)


# ============ 辅助函数 ============

def _create_user(username='testuser'):
    return User.objects.create_user(username=username, password='testpass123')


def _create_project(user, title='测试项目', genre='xuanhuan'):
    return Project.objects.create(user=user, title=title, genre=genre, description='测试')


def _create_worldview(project, version=1, content='# 世界观', is_locked=True):
    return WorldView.objects.create(
        project=project, version=version, content=content, is_locked=is_locked,
    )


def _create_outline(project, version=1, content='大纲内容', is_locked=False,
                    is_deleted=False, worldview=None):
    return Outline.objects.create(
        project=project, version=version, content=content,
        is_locked=is_locked, is_deleted=is_deleted, worldview=worldview,
    )


def _create_chat_history(outline, role='user', content='test'):
    return OutlineChatHistory.objects.create(outline=outline, role=role, content=content)


class _FakeLLMClient:
    """测试用 LLM 客户端：按预设序列产出 `LLMResponse`，并记录调用参数"""

    def __init__(self, items=None, stream_error=None):
        self.items = items or []
        self.stream_error = stream_error
        self.calls = []

    def stream_structured(self, messages, **kwargs):
        self.calls.append({'method': 'stream_structured', 'messages': messages, 'kwargs': kwargs})
        if self.stream_error is not None:
            raise self.stream_error
        for item in self.items:
            yield item


def _read_sse(response):
    """消费 StreamingHttpResponse，返回解析后的事件列表"""
    raw = b''.join(response.streaming_content).decode('utf-8')
    events = []
    for line in raw.split('\n'):
        line = line.strip()
        if line.startswith('data: '):
            events.append(json.loads(line[len('data: '):]))
    return events


def _event_types(events):
    return [e.get('type') for e in events]


# ============ 模型测试 ============

class OutlineModelTest(TestCase):
    """Outline 模型测试"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.worldview = _create_worldview(self.project)

    def test_create_outline(self):
        """创建大纲并验证所有字段"""
        outline = _create_outline(self.project, version=1, content='# 大纲\n\n第一章')
        self.assertEqual(outline.project, self.project)
        self.assertEqual(outline.version, 1)
        self.assertEqual(outline.content, '# 大纲\n\n第一章')
        self.assertFalse(outline.is_locked)
        self.assertFalse(outline.is_deleted)
        self.assertEqual(outline.last_question, '')
        self.assertEqual(outline.last_options, [])
        self.assertIsNotNone(outline.created_at)
        self.assertIsNotNone(outline.updated_at)

    def test_outline_str(self):
        """验证 __str__ 返回 '项目标题 - 大纲 v{version}'"""
        outline = _create_outline(self.project, version=3)
        self.assertEqual(str(outline), '测试项目 - 大纲 v3')

    def test_outline_ordering(self):
        """按 version 降序排列"""
        _create_outline(self.project, version=3, content='v3')
        _create_outline(self.project, version=1, content='v1')
        _create_outline(self.project, version=2, content='v2')
        versions = list(Outline.objects.filter(project=self.project).values_list('version', flat=True))
        self.assertEqual(versions, [3, 2, 1])

    def test_get_or_create_building_creates(self):
        """get_or_create_building 创建 version=0 的世界观槽位行"""
        outline = Outline.get_or_create_building(self.project, self.worldview)
        self.assertEqual(outline.version, 0)
        self.assertEqual(outline.content, '')
        self.assertFalse(outline.is_locked)
        self.assertEqual(outline.project, self.project)
        self.assertEqual(outline.worldview, self.worldview)
        self.assertTrue(outline.is_slot)

    def test_get_or_create_building_requires_worldview(self):
        """未传世界观时抛 ValueError（槽位行必须绑定已锁定世界观）"""
        with self.assertRaises(ValueError):
            Outline.get_or_create_building(self.project)

    def test_get_or_create_building_reuses(self):
        """同一 (project, worldview) 下重复调用返回同一实例"""
        outline1 = Outline.get_or_create_building(self.project, self.worldview)
        outline2 = Outline.get_or_create_building(self.project, self.worldview)
        self.assertEqual(outline1.pk, outline2.pk)
        self.assertEqual(
            Outline.objects.filter(project=self.project, worldview=self.worldview, version=0).count(), 1
        )

    def test_get_or_create_building_per_worldview(self):
        """不同世界观各自拥有独立槽位行"""
        other = _create_worldview(self.project, version=2)
        outline1 = Outline.get_or_create_building(self.project, self.worldview)
        outline2 = Outline.get_or_create_building(self.project, other)
        self.assertNotEqual(outline1.pk, outline2.pk)

    def test_next_version_number(self):
        """版本号在项目内全局递增（含槽位行不参与）"""
        self.assertEqual(Outline.next_version_number(self.project), 1)
        _create_outline(self.project, version=1)
        self.assertEqual(Outline.next_version_number(self.project), 2)
        _create_outline(self.project, version=0, content='')
        self.assertEqual(Outline.next_version_number(self.project), 2)

    def test_unique_constraint_project_worldview_version(self):
        """同 (project, worldview, version) 重复写入报 IntegrityError"""
        from django.db import IntegrityError
        _create_outline(self.project, version=1, worldview=self.worldview)
        with self.assertRaises(IntegrityError):
            _create_outline(self.project, version=1, worldview=self.worldview, content='重复')

    def test_cascade_delete(self):
        """删除项目时大纲级联删除"""
        _create_outline(self.project)
        project_id = self.project.id
        self.assertEqual(Outline.objects.filter(project_id=project_id).count(), 1)
        self.project.delete()
        self.assertEqual(Outline.objects.filter(project_id=project_id).count(), 0)


class OutlineChatHistoryModelTest(TestCase):
    """OutlineChatHistory 模型测试"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.outline = _create_outline(self.project)

    def test_create_chat_history(self):
        """创建聊天历史"""
        msg = _create_chat_history(self.outline, role='user', content='帮我构建大纲')
        self.assertEqual(msg.outline, self.outline)
        self.assertEqual(msg.role, 'user')
        self.assertEqual(msg.content, '帮我构建大纲')
        self.assertFalse(msg.is_deleted)
        self.assertIsNotNone(msg.created_at)

    def test_chat_history_str(self):
        """验证 __str__"""
        msg = _create_chat_history(self.outline, role='assistant')
        self.assertEqual(str(msg), '测试项目 - assistant')

    def test_chat_history_ordering(self):
        """按 created_at 升序排列"""
        _create_chat_history(self.outline, role='user', content='msg1')
        _create_chat_history(self.outline, role='assistant', content='msg2')
        msgs = list(OutlineChatHistory.objects.filter(outline=self.outline).values_list('content', flat=True))
        self.assertEqual(msgs, ['msg1', 'msg2'])

    def test_cascade_delete(self):
        """删除大纲时聊天历史级联删除"""
        _create_chat_history(self.outline, role='user')
        _create_chat_history(self.outline, role='assistant')
        self.outline.delete()
        self.assertEqual(OutlineChatHistory.objects.count(), 0)


# ============ _apply_patches 测试 ============

class OutlineApplyPatchesTest(TestCase):
    """_apply_patches 补丁应用函数测试"""

    def test_empty_patch_list(self):
        """空 patch_list 返回原始内容"""
        result = _apply_patches({'patch_list': []}, '原始内容')
        self.assertEqual(result['new_content'], '原始内容')
        self.assertEqual(result['edits_applied'], 0)
        self.assertEqual(result['edits_total'], 0)

    def test_add_to_empty_content(self):
        """空内容时新增补丁"""
        data = {'patch_list': [{'old_snippet': '', 'new_snippet': '# 大纲\n\n内容'}]}
        result = _apply_patches(data, '')
        self.assertEqual(result['new_content'], '# 大纲\n\n内容')
        self.assertEqual(result['edits_applied'], 1)

    def test_append_to_existing_content(self):
        """有内容时追加"""
        data = {'patch_list': [{'old_snippet': '', 'new_snippet': '追加'}]}
        result = _apply_patches(data, '已有')
        self.assertEqual(result['new_content'], '已有\n\n追加')
        self.assertEqual(result['edits_applied'], 1)

    def test_replace_snippet(self):
        """精确替换"""
        data = {'patch_list': [{'old_snippet': '旧', 'new_snippet': '新'}]}
        result = _apply_patches(data, '这是旧文本')
        self.assertEqual(result['new_content'], '这是新文本')
        self.assertEqual(result['edits_summary'][0]['type'], 'replace')

    def test_replace_no_match(self):
        """未匹配时跳过"""
        data = {'patch_list': [{'old_snippet': '不存在', 'new_snippet': '新'}]}
        result = _apply_patches(data, '原始内容')
        self.assertEqual(result['new_content'], '原始内容')
        self.assertEqual(result['edits_summary'][0]['type'], 'failed')

    def test_replace_ambiguous(self):
        """多处匹配时跳过"""
        data = {'patch_list': [{'old_snippet': '重复', 'new_snippet': '新'}]}
        result = _apply_patches(data, '这里有重复，那里也有重复')
        self.assertEqual(result['edits_applied'], 0)
        self.assertEqual(result['edits_summary'][0]['type'], 'ambiguous')

    def test_multiple_patches(self):
        """多个补丁按顺序应用"""
        data = {
            'patch_list': [
                {'old_snippet': 'A', 'new_snippet': 'A2'},
                {'old_snippet': 'B', 'new_snippet': 'B2'},
            ]
        }
        result = _apply_patches(data, 'A and B')
        self.assertEqual(result['new_content'], 'A2 and B2')
        self.assertEqual(result['edits_applied'], 2)

    def test_reply_and_question_passed_through(self):
        """reply / question / options 分字段原样传递（不再从 question 里抠 👉 选项）"""
        data = {
            'patch_list': [],
            'reply': '已补充势力格局。',
            'question': '你想先定哪部分？',
            'options': ['预设选项'],
        }
        result = _apply_patches(data, '内容')
        self.assertEqual(result['reply'], '已补充势力格局。')
        self.assertEqual(result['question'], '你想先定哪部分？')
        self.assertEqual(result['options'], ['预设选项'])

    def test_non_list_options_fallback(self):
        """options 非 list 时回退为空列表"""
        data = {'patch_list': [], 'reply': 'r', 'options': 'not_a_list'}
        result = _apply_patches(data, '内容')
        self.assertEqual(result['options'], [])


# ============ API 视图测试 ============

class OutlineSaveApiTest(TestCase):
    """POST /outline/versions/save/ 测试"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.worldview = _create_worldview(self.project)
        self.factory = RequestFactory()

    def _post(self, data):
        request = self.factory.post(
            f'/api/projects/{self.project.id}/outline/versions/save/',
            data=data,
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        return ApiSaveOutlineView.as_view()(request, project_id=self.project.id)

    def test_save_new_version(self):
        """new_version=true 基于来源版本另存新版本"""
        source = _create_outline(self.project, version=1, worldview=self.worldview)
        response = self._post({
            'content': '大纲内容v2',
            'new_version': 'true',
            'version_id': source.id,
        })
        data = json.loads(response.content)
        self.assertTrue(data['success'])
        self.assertEqual(data['version_number'], 2)
        # 世界观沿用来源版本
        self.assertEqual(data['worldview_id'], self.worldview.id)

    def test_save_new_version_requires_source(self):
        """另存缺少 version_id 返回 400"""
        response = self._post({'content': '内容', 'new_version': 'true'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('另存需要指定来源版本', json.loads(response.content)['error'])

    def test_save_new_version_from_locked_source(self):
        """来源版本已锁定时仍可另存：锁定只禁止改来源本身，另存是新建独立版本"""
        source = _create_outline(
            self.project, version=1, is_locked=True, content='锁定内容', worldview=self.worldview
        )
        response = self._post({
            'content': '内容', 'new_version': 'true', 'version_id': source.id,
        })
        data = json.loads(response.content)
        self.assertTrue(data['success'])
        self.assertEqual(data['version_number'], 2)
        # 来源版本不受影响（内容与锁定态均不变）
        source.refresh_from_db()
        self.assertEqual(source.content, '锁定内容')
        self.assertTrue(source.is_locked)
        # 新版本未锁定，世界观沿用来源版本
        created = Outline.objects.get(pk=data['version_id'])
        self.assertFalse(created.is_locked)
        self.assertEqual(created.worldview_id, self.worldview.id)

    def test_save_update_existing_version(self):
        """指定 version_id 更新已有版本"""
        outline = _create_outline(self.project, version=1, content='旧内容')
        response = self._post({
            'content': '新内容',
            'version_id': outline.id,
        })
        data = json.loads(response.content)
        self.assertTrue(data['success'])
        outline.refresh_from_db()
        self.assertEqual(outline.content, '新内容')
        self.assertEqual(outline.version, 1)

    def test_save_update_locked_version_error(self):
        """已锁定版本不能修改"""
        outline = _create_outline(self.project, version=1, is_locked=True)
        response = self._post({
            'content': '新内容',
            'version_id': outline.id,
        })
        self.assertEqual(response.status_code, 400)
        data = json.loads(response.content)
        self.assertFalse(data['success'])
        self.assertIn('锁定', data['error'])

    def test_save_slot_promoted_in_place(self):
        """槽位行首次保存 = 原地升级为项目内下一个全局版本号"""
        slot = Outline.get_or_create_building(self.project, self.worldview)
        response = self._post({'content': '首次保存的大纲', 'version_id': slot.id})
        data = json.loads(response.content)
        self.assertTrue(data['success'])
        self.assertEqual(data['version_number'], 1)
        slot.refresh_from_db()
        self.assertEqual(slot.pk, data['version_id'])
        self.assertEqual(slot.version, 1)
        self.assertEqual(slot.content, '首次保存的大纲')
        self.assertEqual(slot.worldview, self.worldview)

    def test_save_slot_promotion_keeps_chat_history(self):
        """槽位行升级后聊天历史 FK 不变"""
        slot = Outline.get_or_create_building(self.project, self.worldview)
        _create_chat_history(slot, role='user', content='生成大纲')
        self._post({'content': '正文', 'version_id': slot.id})
        slot.refresh_from_db()
        self.assertEqual(slot.chat_histories.count(), 1)

    def test_save_empty_content_error(self):
        """空内容返回错误"""
        response = self._post({'content': ''})
        data = json.loads(response.content)
        self.assertFalse(data['success'])
        self.assertIn('不能为空', data['error'])

    def test_save_content_too_long(self):
        """超长内容返回错误"""
        response = self._post({'content': 'A' * 200001})
        data = json.loads(response.content)
        self.assertFalse(data['success'])
        self.assertIn('不能超过', data['error'])

    def test_save_missing_version_id(self):
        """既非另存又无 version_id 返回 400"""
        response = self._post({'content': '内容'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('缺少 version_id', json.loads(response.content)['error'])


class OutlineLoadApiTest(TestCase):
    """GET /outline/versions/<vid>/load/ 测试"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.worldview = _create_worldview(self.project)
        self.factory = RequestFactory()

    def test_load_version(self):
        """正常加载版本"""
        outline = _create_outline(
            self.project, version=2, content='v2内容', is_locked=True,
            worldview=self.worldview,
        )
        outline.last_question = '下一步？'
        outline.last_options = ['A', 'B']
        outline.save()
        request = self.factory.get(f'/api/projects/{self.project.id}/outline/versions/{outline.id}/load/')
        force_authenticate(request, user=self.user)
        response = ApiLoadOutlineView.as_view()(request, project_id=self.project.id, version_id=outline.id)
        data = json.loads(response.content)
        self.assertTrue(data['success'])
        self.assertEqual(data['content'], 'v2内容')
        self.assertEqual(data['version_number'], 2)
        self.assertTrue(data['is_locked'])
        self.assertEqual(data['worldview_id'], self.worldview.id)
        self.assertEqual(data['worldview_version'], self.worldview.version)
        self.assertEqual(data['last_question'], '下一步？')
        self.assertEqual(data['last_options'], ['A', 'B'])

    def test_load_nonexistent_version(self):
        """加载不存在的版本返回404"""
        request = self.factory.get(f'/api/projects/{self.project.id}/outline/versions/99999/load/')
        force_authenticate(request, user=self.user)
        response = ApiLoadOutlineView.as_view()(request, project_id=self.project.id, version_id=99999)
        self.assertEqual(response.status_code, 404)


class OutlineListApiTest(TestCase):
    """GET /outline/versions/ 测试"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.worldview = _create_worldview(self.project)
        self.factory = RequestFactory()

    def _get(self):
        request = self.factory.get(f'/api/projects/{self.project.id}/outline/versions/')
        force_authenticate(request, user=self.user)
        return ApiOutlinesView.as_view()(request, project_id=self.project.id)

    def test_list_empty(self):
        """无版本时返回空列表"""
        data = json.loads(self._get().content)
        self.assertTrue(data['success'])
        self.assertEqual(data['versions'], [])
        self.assertIsNone(data['latest'])

    def test_list_with_versions(self):
        """有版本时正确返回列表并标注世界观"""
        _create_outline(self.project, version=1, content='v1', worldview=self.worldview)
        _create_outline(self.project, version=2, content='v2', worldview=self.worldview)
        data = json.loads(self._get().content)
        self.assertTrue(data['success'])
        self.assertEqual(len(data['versions']), 2)
        self.assertEqual(data['latest']['version_number'], 2)
        self.assertEqual(data['versions'][0]['worldview_id'], self.worldview.id)
        self.assertEqual(data['versions'][0]['worldview_version'], self.worldview.version)

    def test_list_includes_deleted_with_flag(self):
        """列表保留已删除版本，并标记 is_deleted（供前端渲染「已删除」）"""
        _create_outline(self.project, version=1)
        _create_outline(self.project, version=2, is_deleted=True)
        data = json.loads(self._get().content)
        self.assertEqual(len(data['versions']), 2)
        self.assertTrue(data['versions'][0]['is_deleted'])
        # latest 只取未删除版本
        self.assertEqual(data['latest']['version_number'], 1)

    def test_list_excludes_empty_slot(self):
        """空槽位行（version=0 且 content 为空）不出现在版本列表"""
        Outline.get_or_create_building(self.project, self.worldview)
        data = json.loads(self._get().content)
        self.assertEqual(data['versions'], [])
        self.assertIsNone(data['latest'])

    def test_list_includes_promoted_slot(self):
        """升级后的槽位行（version>=1）正常出现在版本列表"""
        slot = Outline.get_or_create_building(self.project, self.worldview)
        slot.version = 1
        slot.content = '已升级内容'
        slot.save()
        data = json.loads(self._get().content)
        self.assertEqual(len(data['versions']), 1)
        self.assertEqual(data['versions'][0]['version_number'], 1)


class OutlineDetailApiTest(TestCase):
    """GET /outline/versions/<vid>/ 测试"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.factory = RequestFactory()

    def test_get_detail(self):
        """获取版本详情"""
        outline = _create_outline(self.project, version=1, content='详细内容')
        request = self.factory.get(f'/api/projects/{self.project.id}/outline/versions/{outline.id}/')
        force_authenticate(request, user=self.user)
        response = ApiOutlineDetailView.as_view()(request, project_id=self.project.id, version_id=outline.id)
        data = json.loads(response.content)
        self.assertTrue(data['success'])
        self.assertEqual(data['content'], '详细内容')
        self.assertEqual(data['version_number'], 1)
        self.assertFalse(data['is_locked'])

    def test_get_detail_not_found(self):
        """不存在的版本返回500（视图捕获所有异常）"""
        request = self.factory.get(f'/api/projects/{self.project.id}/outline/versions/99999/')
        force_authenticate(request, user=self.user)
        response = ApiOutlineDetailView.as_view()(request, project_id=self.project.id, version_id=99999)
        self.assertEqual(response.status_code, 500)


class OutlineLatestApiTest(TestCase):
    """GET /outline/latest/ 测试（语义：当前世界观槽位行）"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.worldview = _create_worldview(self.project)
        self.factory = RequestFactory()

    def _get(self, worldview_id=None):
        url = f'/api/projects/{self.project.id}/outline/latest/'
        if worldview_id:
            url += f'?worldview_id={worldview_id}'
        request = self.factory.get(url)
        force_authenticate(request, user=self.user)
        return ApiLatestOutlineView.as_view()(request, project_id=self.project.id)

    def test_get_latest_creates_building(self):
        """无槽位时自动创建 version=0 的槽位行"""
        data = json.loads(self._get(self.worldview.id).content)
        self.assertTrue(data['success'])
        self.assertEqual(data['outline']['version_number'], 0)
        self.assertEqual(data['outline']['content'], '')
        self.assertEqual(data['outline']['worldview_id'], self.worldview.id)

    def test_get_latest_existing_building(self):
        """已有槽位时直接返回"""
        outline = Outline.get_or_create_building(self.project, self.worldview)
        outline.content = '草稿内容'
        outline.save()
        data = json.loads(self._get(self.worldview.id).content)
        self.assertTrue(data['success'])
        self.assertEqual(data['outline']['content'], '草稿内容')
        self.assertEqual(data['outline']['version_number'], 0)

    def test_get_latest_missing_worldview_id(self):
        """缺少 worldview_id 返回 400"""
        response = self._get()
        self.assertEqual(response.status_code, 400)
        self.assertIn('缺少 worldview_id', json.loads(response.content)['error'])

    def test_get_latest_unlocked_worldview_error(self):
        """未锁定世界观返回 400（R2）"""
        unlocked = _create_worldview(self.project, version=2, is_locked=False)
        response = self._get(unlocked.id)
        self.assertEqual(response.status_code, 400)
        self.assertIn('尚未锁定', json.loads(response.content)['error'])

    def test_get_latest_nonexistent_worldview_error(self):
        """不存在的世界观返回 400"""
        response = self._get(99999)
        self.assertEqual(response.status_code, 400)
        self.assertIn('世界观版本不存在', json.loads(response.content)['error'])


class OutlineCopySourceApiTest(TestCase):
    """复制来源列表 / 读取复制源正文 API 测试"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.worldview = _create_worldview(self.project)
        self.factory = RequestFactory()

    def test_copy_sources_lists_versions(self):
        """来源列表返回项目内全部正式版本（含未绑定伪分组）"""
        _create_outline(self.project, version=1, content='v1', worldview=self.worldview)
        _create_outline(self.project, version=2, content='v2', worldview=None)
        request = self.factory.get(f'/api/projects/{self.project.id}/outline/copy-sources/')
        force_authenticate(request, user=self.user)
        response = ApiOutlineCopySourcesView.as_view()(request, project_id=self.project.id)
        data = json.loads(response.content)
        self.assertTrue(data['success'])
        self.assertEqual(len(data['sources']), 2)
        self.assertEqual(data['sources'][0]['version_number'], 2)
        self.assertIsNone(data['sources'][0]['worldview_version'])
        self.assertEqual(data['sources'][1]['worldview_version'], self.worldview.version)
        self.assertEqual(data['sources'][0]['content_length'], 2)

    def test_copy_sources_excludes_slot(self):
        """槽位行（version=0）不可作复制源"""
        Outline.get_or_create_building(self.project, self.worldview)
        request = self.factory.get(f'/api/projects/{self.project.id}/outline/copy-sources/')
        force_authenticate(request, user=self.user)
        response = ApiOutlineCopySourcesView.as_view()(request, project_id=self.project.id)
        self.assertEqual(json.loads(response.content)['sources'], [])

    def test_copy_sources_excludes_deleted(self):
        """已删除版本不出现在来源列表"""
        _create_outline(self.project, version=1, is_deleted=True)
        request = self.factory.get(f'/api/projects/{self.project.id}/outline/copy-sources/')
        force_authenticate(request, user=self.user)
        response = ApiOutlineCopySourcesView.as_view()(request, project_id=self.project.id)
        self.assertEqual(json.loads(response.content)['sources'], [])

    def test_copy_content_returns_body(self):
        """读取复制源正文（不落库）"""
        source = _create_outline(self.project, version=1, content='源正文')
        request = self.factory.get(
            f'/api/projects/{self.project.id}/outline/copy-sources/{source.id}/'
        )
        force_authenticate(request, user=self.user)
        response = ApiOutlineCopyContentView.as_view()(
            request, project_id=self.project.id, version_id=source.id
        )
        data = json.loads(response.content)
        self.assertTrue(data['success'])
        self.assertEqual(data['content'], '源正文')
        self.assertEqual(data['version_number'], 1)

    def test_copy_content_not_found(self):
        """不存在的来源版本返回 404"""
        request = self.factory.get(f'/api/projects/{self.project.id}/outline/copy-sources/99999/')
        force_authenticate(request, user=self.user)
        response = ApiOutlineCopyContentView.as_view()(
            request, project_id=self.project.id, version_id=99999
        )
        self.assertEqual(response.status_code, 404)


class OutlineLockUnlockApiTest(TestCase):
    """锁定/解锁版本 API 测试"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.worldview = _create_worldview(self.project)
        self.factory = RequestFactory()

    def _post(self, view, data):
        request = self.factory.post(
            f'/api/projects/{self.project.id}/outline/lock/',
            data=data,
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        return view.as_view()(request, project_id=self.project.id)

    def test_lock_version(self):
        """POST 锁定版本"""
        outline = _create_outline(self.project, version=1)
        response = self._post(ApiOutlineLockView, {'version_id': outline.id})
        data = json.loads(response.content)
        self.assertTrue(data['success'])
        outline.refresh_from_db()
        self.assertTrue(outline.is_locked)

    def test_lock_slot_error(self):
        """槽位行未升级为正式版本时禁止锁定"""
        slot = Outline.get_or_create_building(self.project, self.worldview)
        response = self._post(ApiOutlineLockView, {'version_id': slot.id})
        self.assertEqual(response.status_code, 400)
        self.assertIn('槽位尚未保存为正式版本', json.loads(response.content)['error'])

    def test_unlock_version(self):
        """POST 解锁版本"""
        outline = _create_outline(self.project, version=1, is_locked=True)
        response = self._post(ApiOutlineUnlockView, {'version_id': outline.id})
        data = json.loads(response.content)
        self.assertTrue(data['success'])
        outline.refresh_from_db()
        self.assertFalse(outline.is_locked)

    def test_unlock_version_referenced_by_volume_error(self):
        """被卷引用时禁止解锁（R7）"""
        from apps.volume.tests.factory import make_volume
        outline = _create_outline(self.project, version=1, is_locked=True)
        make_volume(
            self.project, outline, version=1, volume_number=1,
            title='第一卷', content='卷内容',
        )
        response = self._post(ApiOutlineUnlockView, {'version_id': outline.id})
        self.assertEqual(response.status_code, 400)
        self.assertIn('1 个卷版本引用', json.loads(response.content)['message'])
        outline.refresh_from_db()
        self.assertTrue(outline.is_locked)

    def test_lock_missing_params(self):
        """缺少 version_id 返回错误"""
        response = self._post(ApiOutlineLockView, {})
        self.assertEqual(response.status_code, 400)


class OutlineDeleteApiTest(TestCase):
    """删除版本 API 测试"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.factory = RequestFactory()

    def _post(self, data):
        request = self.factory.post(
            f'/api/projects/{self.project.id}/outline/delete/',
            data=data,
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        return ApiOutlineDeleteView.as_view()(request, project_id=self.project.id)

    def test_delete_version(self):
        """POST 软删除版本"""
        outline = _create_outline(self.project, version=1)
        data = json.loads(self._post({'version_id': outline.id}).content)
        self.assertTrue(data['success'])
        outline.refresh_from_db()
        self.assertTrue(outline.is_deleted)

    def test_delete_locked_version_error(self):
        """锁定版本不能删除"""
        outline = _create_outline(self.project, version=1, is_locked=True)
        data = json.loads(self._post({'version_id': outline.id}).content)
        self.assertFalse(data['success'])
        self.assertIn('锁定', data['message'])

    def test_delete_version_referenced_by_volume_cascade(self):
        """被卷引用不再拦截，级联软删大纲 + 其下卷版本（R7 移除）"""
        from apps.volume.tests.factory import make_volume
        outline = _create_outline(self.project, version=1)
        make_volume(
            self.project, outline, version=1, volume_number=1,
            title='第一卷', content='卷内容',
        )
        response = self._post({'version_id': outline.id})
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.content)
        self.assertTrue(data['success'])
        outline.refresh_from_db()
        self.assertTrue(outline.is_deleted)
        self.assertIsNotNone(outline.deleted_at)

    def test_delete_missing_version_id(self):
        """缺少 version_id 返回错误"""
        response = self._post({})
        self.assertEqual(response.status_code, 400)


class OutlineCleanupServiceTest(TestCase):
    """OutlineService：非主线大纲版本清理（预览 + 物理级联删除）"""

    def setUp(self):
        self.user = _create_user('cleanup_service_user')
        self.project = _create_project(self.user)
        self.wv1 = _create_worldview(self.project, version=1)
        self.wv2 = _create_worldview(self.project, version=2)
        self.keep = _create_outline(
            self.project, version=3, is_locked=True, worldview=self.wv1,
        )
        self.stale = _create_outline(
            self.project, version=1, is_locked=True, worldview=self.wv1,
        )

    def test_get_cleanup_targets_excludes_keep(self):
        """预览：待删清单不含保留项，含世界观版本号与锁定标记"""
        keep, targets = OutlineService.get_cleanup_targets(self.project, self.keep.pk)

        self.assertEqual(keep.pk, self.keep.pk)
        self.assertEqual([t['version'] for t in targets], [1])
        self.assertEqual(targets[0]['worldview_version'], 1)
        self.assertTrue(targets[0]['is_locked'])

    def test_get_cleanup_targets_is_cross_worldview(self):
        """预览：其它世界观下的大纲版本同样在清理范围内"""
        other = _create_outline(self.project, version=2, worldview=self.wv2)

        _, targets = OutlineService.get_cleanup_targets(self.project, self.keep.pk)

        self.assertEqual({t['id'] for t in targets}, {self.stale.pk, other.pk})

    def test_get_cleanup_targets_skips_slot_rows(self):
        """预览：槽位行（version=0）不属于版本，不参与清理"""
        _create_outline(self.project, version=0, worldview=self.wv1)

        _, targets = OutlineService.get_cleanup_targets(self.project, self.keep.pk)

        self.assertEqual([t['version'] for t in targets], [1])

    def test_get_cleanup_targets_unknown_keep_returns_empty(self):
        """keep_outline_id 不存在 → 无可保留项，清单为空"""
        keep, targets = OutlineService.get_cleanup_targets(self.project, 999999)

        self.assertIsNone(keep)
        self.assertEqual(targets, [])

    def test_cleanup_physically_deletes_other_outlines(self):
        """执行：其它大纲版本行被物理删除（不产生 is_deleted 标记）"""
        deleted = OutlineService.cleanup_versions(self.project, self.keep.pk)

        self.assertEqual(deleted, [1])
        self.assertFalse(Outline.objects.filter(pk=self.stale.pk).exists())
        self.assertTrue(Outline.objects.filter(pk=self.keep.pk).exists())

    def test_cleanup_keeps_worldview(self):
        """执行：世界观版本不受影响（Outline.worldview 为 PROTECT）"""
        OutlineService.cleanup_versions(self.project, self.keep.pk)

        self.assertEqual(WorldView.objects.filter(project=self.project).count(), 2)

    def test_cleanup_cascades_downstream_data(self):
        """执行：卷版本 / 卷 / 章节 / 角色 / 时间线随 CASCADE 一并清除"""
        from apps.volume.tests.factory import make_volume
        from apps.chapter.models import ChapterList
        from apps.characters.models import Character
        from apps.timeline.models import TimelineEvent
        from apps.volume.models import VolumeVersion

        make_volume(
            self.project, self.stale, version=1, volume_number=1,
            title='第一卷', content='卷内容',
        )
        volume = Volume.objects.get(project=self.project)
        ChapterList.objects.create(volume=volume, chapter_number=1, title='第一章')
        character = Character.objects.create(
            project=self.project, name='林风', role_type='主角',
            volume_version=VolumeVersion.objects.get(project=self.project, version=1),
        )
        event = TimelineEvent.objects.create(
            project=self.project,
            volume_version=VolumeVersion.objects.get(project=self.project, version=1),
            title='入门大典', start_year=1, start_month=1, end_year=1, end_month=1,
        )

        OutlineService.cleanup_versions(self.project, self.keep.pk)

        self.assertFalse(VolumeVersion.objects.filter(project=self.project).exists())
        self.assertFalse(Volume.objects.filter(project=self.project).exists())
        self.assertEqual(ChapterList.objects.filter(volume_id=volume.pk).count(), 0)
        self.assertFalse(Character.objects.filter(pk=character.pk).exists())
        self.assertFalse(TimelineEvent.objects.filter(pk=event.pk).exists())

    def test_cleanup_cascades_chat_history(self):
        """执行：大纲聊天历史随大纲一并清除（CASCADE）"""
        _create_chat_history(self.stale)

        OutlineService.cleanup_versions(self.project, self.keep.pk)

        self.assertEqual(
            OutlineChatHistory.objects.filter(outline_id=self.stale.pk).count(), 0
        )

    def test_cleanup_unknown_keep_returns_empty(self):
        """keep_outline_id 不存在 → 不做任何删除"""
        deleted = OutlineService.cleanup_versions(self.project, 999999)

        self.assertEqual(deleted, [])
        self.assertEqual(Outline.objects.filter(project=self.project).count(), 2)

    def test_cleanup_enqueues_vector_cleanup_for_downstream(self):
        """清理非主线版本时，章节 / 角色 / 时间线 / 大纲的向量清理任务均被投递

        这几条清理**不写在 `cleanup_versions` 里**：物理删除走 Django Collector，
        由 `apps/knowledge/signals.py` 的 `post_delete` 兜底投递（图谱节点与边则随
        `volume_version` 外键 CASCADE）。本用例锁定该不变量，防止后续有人把删除
        改成绕过信号的 `_raw_delete` / fast-delete 后向量索引静默残留。
        """
        from apps.knowledge import tasks as knowledge_tasks
        from apps.graph import tasks as graph_tasks
        from apps.volume.tests.factory import make_volume
        from apps.chapter.models import ChapterList
        from apps.characters.models import Character
        from apps.timeline.models import TimelineEvent
        from apps.volume.models import VolumeVersion

        make_volume(
            self.project, self.stale, version=1, volume_number=1,
            title='第一卷', content='卷内容',
        )
        volume = Volume.objects.get(project=self.project)
        ChapterList.objects.create(
            volume=volume, chapter_number=1, title='第一章', content='正文',
        )
        volume_version = VolumeVersion.objects.get(project=self.project, version=1)
        Character.objects.create(
            project=self.project, name='林风', role_type='主角',
            volume_version=volume_version,
        )
        TimelineEvent.objects.create(
            project=self.project, volume_version=volume_version,
            title='入门大典', start_year=1, start_month=1, end_year=1, end_month=1,
        )

        calls = []

        def _record(task, *args, **kwargs):
            calls.append(getattr(task, 'name', repr(task)))

        with patch.object(knowledge_tasks, '_enqueue', _record), \
                patch.object(graph_tasks, '_enqueue', _record):
            OutlineService.cleanup_versions(self.project, self.keep.pk)

        for expected in (
            'knowledge.delete_chapter',        # 章节向量
            'knowledge.delete_character',      # 角色向量（+ 图谱节点）
            'knowledge.delete_timeline_event',  # 时间线向量
            'knowledge.delete_outline',        # 被清理大纲自身的向量
            'graph.delete_character',          # 角色图谱节点/边
        ):
            self.assertIn(expected, calls, f'缺少清理任务：{expected}')


class OutlineCleanupApiTest(TestCase):
    """/outline/cleanup/ 清理非主线大纲版本（物理删除，不可恢复）

    GET  - 影响预览（供前端警示弹窗展示将删除的内容）
    POST - 执行物理删除
    """

    def setUp(self):
        self.user = _create_user('cleanup_api_user')
        self.project = _create_project(self.user, title='大纲清理项目')
        self.factory = RequestFactory()
        self.wv1 = _create_worldview(self.project, version=1)
        self.keep = _create_outline(
            self.project, version=2, is_locked=True, worldview=self.wv1,
        )
        self.stale = _create_outline(
            self.project, version=1, is_locked=True, worldview=self.wv1,
        )

    def _get(self, params=''):
        request = self.factory.get(
            f'/api/projects/{self.project.id}/outline/cleanup/{params}'
        )
        force_authenticate(request, user=self.user)
        return ApiOutlineCleanupView.as_view()(request, project_id=self.project.id)

    def _post(self, body):
        request = self.factory.post(
            f'/api/projects/{self.project.id}/outline/cleanup/',
            data=json.dumps(body), content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        return ApiOutlineCleanupView.as_view()(request, project_id=self.project.id)

    def test_preview_lists_targets_with_counts(self):
        """GET 预览：返回保留项与待删清单（含下游数据量）"""
        from apps.volume.tests.factory import make_volume
        from apps.characters.models import Character
        from apps.volume.models import VolumeVersion

        make_volume(
            self.project, self.stale, version=1, volume_number=1,
            title='第一卷', content='卷内容',
        )
        Character.objects.create(
            project=self.project, name='林风', role_type='主角',
            volume_version=VolumeVersion.objects.get(project=self.project, version=1),
        )

        response = self._get(f'?keep_outline_id={self.keep.pk}')
        data = json.loads(response.content)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(data['keep_version'], 2)
        self.assertEqual(len(data['targets']), 1)
        self.assertEqual(data['targets'][0]['version'], 1)
        self.assertEqual(data['targets'][0]['volume_version_count'], 1)
        self.assertEqual(data['targets'][0]['volume_count'], 1)
        self.assertEqual(data['targets'][0]['character_count'], 1)

    def test_preview_missing_keep_id_returns_400(self):
        """GET 缺少 keep_outline_id → 400"""
        response = self._get()
        self.assertEqual(response.status_code, 400)

    def test_preview_invalid_keep_id_returns_400(self):
        """GET keep_outline_id 非数字 → 400（不抛 500）"""
        response = self._get('?keep_outline_id=abc')
        self.assertEqual(response.status_code, 400)

    def test_preview_unknown_keep_id_returns_404(self):
        """GET keep_outline_id 不存在 → 404"""
        response = self._get('?keep_outline_id=999999')
        self.assertEqual(response.status_code, 404)

    def test_preview_other_user_project_returns_404(self):
        """GET 项目不属于当前用户 → 404"""
        other_user = _create_user('cleanup_other_user')
        other_project = _create_project(other_user, title='他人项目')
        request = self.factory.get(
            f'/api/projects/{other_project.id}/outline/cleanup/'
            f'?keep_outline_id={self.keep.pk}'
        )
        force_authenticate(request, user=self.user)
        response = ApiOutlineCleanupView.as_view()(
            request, project_id=other_project.id
        )
        self.assertEqual(response.status_code, 404)

    def test_cleanup_soft_deletes_targets(self):
        """POST 执行：其它大纲版本级联软删（可恢复），保留项仍在"""
        response = self._post({'keep_outline_id': self.keep.pk})
        data = json.loads(response.content)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(data['deleted_versions'], [1])
        stale = Outline.objects.get(pk=self.stale.pk)
        self.assertTrue(stale.is_deleted)
        self.assertIsNotNone(stale.deleted_at)
        self.assertTrue(Outline.objects.filter(pk=self.keep.pk).exists())
        self.assertFalse(Outline.objects.get(pk=self.keep.pk).is_deleted)

    def test_cleanup_only_affects_own_project(self):
        """POST 执行：不触碰其它项目的大纲版本"""
        other_user = _create_user('cleanup_other_user2')
        other_project = _create_project(other_user, title='他人项目2')
        other_outline = _create_outline(other_project, version=1)

        self._post({'keep_outline_id': self.keep.pk})

        self.assertTrue(Outline.objects.filter(pk=other_outline.pk).exists())

    def test_cleanup_missing_keep_id_returns_400(self):
        """POST 缺少 keep_outline_id → 400"""
        response = self._post({})
        self.assertEqual(response.status_code, 400)

    def test_cleanup_unknown_keep_id_returns_404(self):
        """POST keep_outline_id 不存在 → 404"""
        response = self._post({'keep_outline_id': 999999})
        self.assertEqual(response.status_code, 404)


class OutlineRestoreApiTest(TestCase):
    """恢复版本 API 测试"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.factory = RequestFactory()

    def test_restore_version(self):
        """POST 恢复已删除版本（URL 携带 project_id）"""
        outline = _create_outline(self.project, version=1, is_deleted=True)
        request = self.factory.post(
            f'/api/projects/{self.project.id}/outline/restore/',
            data={'version_id': outline.id},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiRestoreOutlineView.as_view()(request, project_id=self.project.id)
        data = json.loads(response.content)
        self.assertTrue(data['success'])
        outline.refresh_from_db()
        self.assertFalse(outline.is_deleted)

    def test_restore_version_of_other_project_404(self):
        """版本不属于该项目时返回 404"""
        other_project = _create_project(self.user, title='另一个项目')
        outline = _create_outline(other_project, version=1, is_deleted=True)
        request = self.factory.post(
            f'/api/projects/{self.project.id}/outline/restore/',
            data={'version_id': outline.id},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiRestoreOutlineView.as_view()(request, project_id=self.project.id)
        self.assertEqual(response.status_code, 404)
        outline.refresh_from_db()
        self.assertTrue(outline.is_deleted)

    def test_restore_missing_version_id(self):
        """缺少 version_id 返回错误"""
        request = self.factory.post(
            f'/api/projects/{self.project.id}/outline/restore/',
            data={},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiRestoreOutlineView.as_view()(request, project_id=self.project.id)
        self.assertEqual(response.status_code, 400)


class OutlineChatHistoryDeleteTest(TestCase):
    """批量删除聊天记录 API 测试"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.outline = _create_outline(self.project)
        self.factory = RequestFactory()

    def test_batch_delete(self):
        """正常批量删除聊天记录"""
        msg1 = _create_chat_history(self.outline, role='user', content='msg1')
        msg2 = _create_chat_history(self.outline, role='assistant', content='msg2')
        request = self.factory.post(
            f'/api/projects/{self.project.id}/outline/chat-history/delete/',
            data={'message_ids': json.dumps([msg1.id, msg2.id])},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiChatHistoryDeleteView.as_view()(request, project_id=self.project.id)
        data = json.loads(response.content)
        self.assertTrue(data['success'])
        self.assertEqual(data['deleted_count'], 2)
        self.assertFalse(OutlineChatHistory.objects.filter(pk=msg1.pk).exists())
        self.assertFalse(OutlineChatHistory.objects.filter(pk=msg2.pk).exists())

    def test_delete_empty_ids(self):
        """空 message_ids 返回错误"""
        request = self.factory.post(
            f'/api/projects/{self.project.id}/outline/chat-history/delete/',
            data={'message_ids': '[]'},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiChatHistoryDeleteView.as_view()(request, project_id=self.project.id)
        self.assertEqual(response.status_code, 400)

    def test_delete_invalid_json(self):
        """无效 JSON 格式返回错误"""
        request = self.factory.post(
            f'/api/projects/{self.project.id}/outline/chat-history/delete/',
            data={'message_ids': 'not_json'},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiChatHistoryDeleteView.as_view()(request, project_id=self.project.id)
        self.assertEqual(response.status_code, 400)

    def test_delete_non_integer_ids(self):
        """包含非整数 ID 返回错误"""
        request = self.factory.post(
            f'/api/projects/{self.project.id}/outline/chat-history/delete/',
            data={'message_ids': json.dumps(['abc', 123])},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiChatHistoryDeleteView.as_view()(request, project_id=self.project.id)
        self.assertEqual(response.status_code, 400)

    def test_delete_exceeds_max_count(self):
        """超过最大删除数量返回错误"""
        ids = list(range(1, 102))
        request = self.factory.post(
            f'/api/projects/{self.project.id}/outline/chat-history/delete/',
            data={'message_ids': json.dumps(ids)},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiChatHistoryDeleteView.as_view()(request, project_id=self.project.id)
        self.assertEqual(response.status_code, 400)

    def test_delete_only_user_messages(self):
        """只能删除属于当前用户的消息"""
        other_user = _create_user('other')
        other_project = _create_project(other_user, title='其他项目')
        other_outline = _create_outline(other_project)
        other_msg = _create_chat_history(other_outline, role='user', content='其他用户的消息')
        my_msg = _create_chat_history(self.outline, role='user', content='我的消息')

        request = self.factory.post(
            f'/api/projects/{self.project.id}/outline/chat-history/delete/',
            data={'message_ids': json.dumps([other_msg.id, my_msg.id])},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiChatHistoryDeleteView.as_view()(request, project_id=self.project.id)
        data = json.loads(response.content)
        self.assertTrue(data['success'])
        self.assertEqual(data['deleted_count'], 1)  # 只删了自己的
        self.assertTrue(OutlineChatHistory.objects.filter(pk=other_msg.pk).exists())  # 别人的还在

    def test_delete_missing_message_ids(self):
        """缺少 message_ids 返回错误"""
        request = self.factory.post(
            f'/api/projects/{self.project.id}/outline/chat-history/delete/',
            data={},
            content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiChatHistoryDeleteView.as_view()(request, project_id=self.project.id)
        self.assertEqual(response.status_code, 400)


# ============ 流式构建 API 测试 ============

@patch('apps.outline.views.close_old_connections')
class OutlineStreamApiTest(TestCase):
    """大纲对话流式构建 API 测试（统一协议：status / chunk / complete / error）"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.worldview = _create_worldview(self.project)
        self.factory = RequestFactory()

    def _post(self, data, project_id=None):
        request = self.factory.post(
            f'/api/projects/{self.project.id}/outline/chat/',
            data=data, content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        return ApiChatOutlineView.as_view()(request, project_id=project_id or self.project.id)

    def _post_valid(self, project_id=None, **overrides):
        """带 worldview_id 的合法请求"""
        data = {'message': '生成', 'worldview_id': self.worldview.id}
        data.update(overrides)
        return self._post(data, project_id=project_id)

    def test_missing_worldview_id_returns_error(self, mock_close):
        """缺少 worldview_id 返回 400"""
        response = self._post({'message': '生成'})
        data = json.loads(response.content)
        self.assertEqual(response.status_code, 400)
        self.assertIn('缺少 worldview_id', data['error'])

    def test_unlocked_worldview_returns_error(self, mock_close):
        """未锁定世界观返回 400（R2）"""
        unlocked = _create_worldview(self.project, version=2, is_locked=False)
        response = self._post({'message': '生成', 'worldview_id': unlocked.id})
        data = json.loads(response.content)
        self.assertEqual(response.status_code, 400)
        self.assertIn('尚未锁定', data['error'])

    def test_nonexistent_worldview_returns_error(self, mock_close):
        """不存在的世界观返回 400"""
        response = self._post({'message': '生成', 'worldview_id': 99999})
        data = json.loads(response.content)
        self.assertEqual(response.status_code, 400)
        self.assertIn('世界观版本不存在', data['error'])

    def test_empty_message_returns_error(self, mock_close):
        """空消息直接返回错误 JSON"""
        response = self._post_valid(message='   ')
        data = json.loads(response.content)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(data['success'])
        self.assertIn('消息内容不能为空', data['error'])

    def test_user_input_too_long_returns_error(self, mock_close):
        """用户输入超长返回错误"""
        response = self._post_valid(
            message='a' * (ApiChatOutlineView.MAX_USER_INPUT_LENGTH + 1)
        )
        data = json.loads(response.content)
        self.assertEqual(response.status_code, 400)
        self.assertIn('消息内容不能超过', data['error'])

    def test_outline_too_long_returns_error(self, mock_close):
        """当前大纲超长返回错误"""
        response = self._post_valid(
            current_outline='a' * (ApiChatOutlineView.MAX_OUTLINE_LENGTH + 1)
        )
        data = json.loads(response.content)
        self.assertEqual(response.status_code, 400)
        self.assertIn('大纲内容不能超过', data['error'])

    def test_project_not_found(self, mock_close):
        """项目不存在返回 404"""
        response = self._post_valid(project_id=99999)
        self.assertEqual(response.status_code, 404)

    def test_missing_project_id_returns_error(self, mock_close):
        """project_id 缺失返回 400"""
        request = self.factory.post(
            '/api/projects/0/outline/chat/',
            data={'message': '生成'}, content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        response = ApiChatOutlineView.as_view()(request, project_id='')
        data = json.loads(response.content)
        self.assertEqual(response.status_code, 400)
        self.assertIn('project_id 参数不能为空', data['error'])

    @patch('apps.outline.views.get_llm_client')
    def test_success_emits_status_chunk_complete(self, mock_get, mock_close):
        """成功链路：status → chunk（大纲分片）→ complete（扁平）"""
        fake = _FakeLLMClient(items=[
            LLMResponse(type='chunk', data='{"patch_list": ['),
            LLMResponse(type='status', data='正在生成大纲…'),
            LLMResponse(type='json', data={
                'patch_list': [{'old_snippet': '', 'new_snippet': '# 大纲\n\n第一章'}],
                'reply': '已为你创建大纲初始框架。',
                'question': '接下来补充什么？',
                'options': ['修炼体系', '势力分布'],
            }),
        ])
        mock_get.return_value = fake

        events = _read_sse(self._post_valid())

        event_types = _event_types(events)
        self.assertEqual(event_types[-1], 'complete')
        # chunk 事件包含原始 JSON 流和大纲分片（流式感知 + 最终内容）
        chunk_events = [e for e in events if e['type'] == 'chunk']
        self.assertTrue(len(chunk_events) > 0)
        all_chunk_text = ''.join(e['content'] for e in chunk_events)
        self.assertIn('# 大纲\n\n第一章', all_chunk_text)
        # complete 为扁平结构
        complete = events[-1]
        self.assertEqual(complete['reply'], '已为你创建大纲初始框架。')
        self.assertEqual(complete['question'], '接下来补充什么？')
        self.assertEqual(complete['content'], '# 大纲\n\n第一章')
        self.assertEqual(complete['options'], ['修炼体系', '势力分布'])
        self.assertEqual(complete['edits_applied'], 1)
        self.assertEqual(complete['edits_total'], 1)

        # 聊天历史：用户消息 + 助手消息各一条（挂在槽位行 v0 上）；助手消息存 reply + question
        outline = Outline.objects.get(project=self.project, worldview=self.worldview, version=0)
        histories = list(
            OutlineChatHistory.objects.filter(outline=outline)
            .order_by('id').values_list('role', 'content')
        )
        self.assertEqual([h[0] for h in histories], ['user', 'assistant'])
        self.assertEqual(histories[1][1], '已为你创建大纲初始框架。\n\n接下来补充什么？')

    @patch('apps.outline.views.get_llm_client')
    def test_reply_and_question_kept_apart(self, mock_get, mock_close):
        """reply 与 question 各走各的字段，不再从 question 里抠 👉 选项"""
        mock_get.return_value = _FakeLLMClient(items=[
            LLMResponse(type='json', data={
                'patch_list': [{'old_snippet': '', 'new_snippet': '# 大纲'}],
                'reply': '已补充主线脉络。',
                'question': '你想先定哪部分？',
                'options': ['主线剧情', '人物关系'],
            }),
        ])

        events = _read_sse(self._post_valid())
        complete = events[-1]
        self.assertEqual(complete['reply'], '已补充主线脉络。')
        self.assertEqual(complete['question'], '你想先定哪部分？')
        self.assertEqual(complete['options'], ['主线剧情', '人物关系'])

    @patch('apps.outline.views.get_llm_client')
    def test_no_change_emits_no_chunks(self, mock_get, mock_close):
        """补丁未改动大纲时不推 chunk，仅 complete"""
        mock_get.return_value = _FakeLLMClient(items=[
            LLMResponse(type='json', data={'patch_list': []}),
        ])

        events = _read_sse(self._post_valid(
            current_outline='# 已存在'
        ))

        self.assertEqual(_event_types(events), ['complete'])
        self.assertEqual(events[0]['content'], '# 已存在')

    @patch('apps.outline.views.get_llm_client')
    def test_current_outline_used_as_patch_base(self, mock_get, mock_close):
        """前端传入的 current_outline 作为补丁基准"""
        mock_get.return_value = _FakeLLMClient(items=[
            LLMResponse(type='json', data={
                'patch_list': [{'old_snippet': '旧章节', 'new_snippet': '新章节'}],
            }),
        ])

        events = _read_sse(self._post_valid(
            message='修改章节',
            current_outline='# 旧章节',
        ))

        self.assertEqual(events[-1]['content'], '# 新章节')
        # 分片拼接等于 complete.content
        self.assertEqual(
            ''.join(e['content'] for e in events if e['type'] == 'chunk'),
            '# 新章节',
        )

    @patch('apps.outline.views.get_llm_client')
    def test_messages_include_history_and_input(self, mock_get, mock_close):
        """system + 历史消息 + 当前用户输入 组装正确"""
        fake = _FakeLLMClient(items=[LLMResponse(type='json', data={'patch_list': []})])
        mock_get.return_value = fake

        _read_sse(self._post_valid(
            message='继续',
            messages=[
                {'role': 'user', 'content': '你好'},
                {'role': 'assistant', 'content': '你好，请说'},
            ],
            current_outline='# 标题',
        ))

        sent = fake.calls[0]['messages']
        self.assertEqual([m[0] for m in sent], ['system', 'user', 'assistant', 'user'])
        self.assertIn('# 标题', sent[0][1])
        self.assertIn('继续', sent[-1][1])

    @patch('apps.outline.views.get_llm_client')
    def test_parse_error_emits_error_event(self, mock_get, mock_close):
        """三轮容错耗尽抛 ParseError → error 事件透传用户文案"""
        mock_get.return_value = _FakeLLMClient(
            stream_error=ParseError('AI 多次输出格式异常，请重新发送消息或稍后再试'),
        )

        events = _read_sse(self._post_valid())

        self.assertEqual(events[-1]['type'], 'error')
        self.assertIn('格式异常', events[-1]['message'])


# ============ 冲突检查 API 测试 ============

@patch('apps.outline.views.close_old_connections')
class OutlineConflictCheckApiTest(TestCase):
    """大纲冲突检查 SSE 测试（R4：源大纲 → 目标世界观，输出修复补丁，不落库）"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.worldview = _create_worldview(self.project, version=2, content='# 新世界观')
        self.factory = RequestFactory()

    def _post(self, data, project_id=None):
        request = self.factory.post(
            f'/api/projects/{self.project.id}/outline/conflict-check/',
            data=data, content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        return ApiOutlineConflictCheckView.as_view()(
            request, project_id=project_id or self.project.id
        )

    def _post_valid(self, project_id=None, **overrides):
        data = {'worldview_id': self.worldview.id, 'source_outline': '# 旧大纲'}
        data.update(overrides)
        return self._post(data, project_id=project_id)

    def test_missing_worldview_id_returns_error(self, mock_close):
        """缺少 worldview_id 返回 400"""
        response = self._post({'source_outline': '# 旧大纲'})
        data = json.loads(response.content)
        self.assertEqual(response.status_code, 400)
        self.assertIn('缺少 worldview_id', data['error'])

    def test_unlocked_worldview_returns_error(self, mock_close):
        """目标世界观未锁定返回 400（R2 同口径）"""
        unlocked = _create_worldview(self.project, version=3, is_locked=False)
        response = self._post_valid(worldview_id=unlocked.id)
        data = json.loads(response.content)
        self.assertEqual(response.status_code, 400)
        self.assertIn('尚未锁定', data['error'])

    def test_nonexistent_worldview_returns_error(self, mock_close):
        """目标世界观不存在返回 400"""
        response = self._post_valid(worldview_id=99999)
        self.assertEqual(response.status_code, 400)
        self.assertIn('世界观版本不存在', json.loads(response.content)['error'])

    def test_empty_source_returns_error(self, mock_close):
        """源大纲为空返回 400"""
        response = self._post_valid(source_outline='   ')
        data = json.loads(response.content)
        self.assertEqual(response.status_code, 400)
        self.assertIn('源大纲内容不能为空', data['error'])

    def test_source_too_long_returns_error(self, mock_close):
        """源大纲超长返回 400"""
        response = self._post_valid(
            source_outline='a' * (ApiOutlineConflictCheckView.MAX_SOURCE_LENGTH + 1)
        )
        data = json.loads(response.content)
        self.assertEqual(response.status_code, 400)
        self.assertIn('源大纲内容不能超过', data['error'])

    def test_empty_target_worldview_returns_error(self, mock_close):
        """目标世界观正文为空返回 400"""
        empty_worldview = _create_worldview(self.project, version=4, content='')
        response = self._post_valid(worldview_id=empty_worldview.id)
        data = json.loads(response.content)
        self.assertEqual(response.status_code, 400)
        self.assertIn('目标世界观内容为空', data['error'])

    def test_nonexistent_source_outline_id_returns_error(self, mock_close):
        """source_outline_id 不存在返回 400"""
        response = self._post_valid(source_outline='', source_outline_id=99999)
        data = json.loads(response.content)
        self.assertEqual(response.status_code, 400)
        self.assertIn('源大纲版本不存在', data['error'])

    def test_project_not_found(self, mock_close):
        """项目不存在返回 404"""
        response = self._post_valid(project_id=99999)
        self.assertEqual(response.status_code, 404)

    @patch('apps.outline.views.get_llm_client')
    def test_success_returns_patches(self, mock_get, mock_close):
        """成功链路：chunk（原始 JSON）→ complete（逐条 patch + reason）"""
        fake = _FakeLLMClient(items=[
            LLMResponse(type='chunk', data='{"patch_list": ['),
            LLMResponse(type='status', data='正在检查冲突…'),
            LLMResponse(type='json', data={'patch_list': [
                {'old_snippet': '灵气复苏', 'new_snippet': '魔力复苏', 'reason': '世界观术语不一致'},
            ]}),
        ])
        mock_get.return_value = fake

        events = _read_sse(self._post_valid())

        chunk_events = [e for e in events if e['type'] == 'chunk']
        self.assertTrue(len(chunk_events) > 0)
        complete = events[-1]
        self.assertEqual(complete['type'], 'complete')
        self.assertEqual(complete['conflict_count'], 1)
        self.assertTrue(complete['has_conflict'])
        self.assertEqual(complete['patches'][0]['old_snippet'], '灵气复苏')
        self.assertEqual(complete['patches'][0]['new_snippet'], '魔力复苏')
        self.assertEqual(complete['patches'][0]['reason'], '世界观术语不一致')

        # 不落库：无大纲、无聊天历史写入
        self.assertEqual(Outline.objects.filter(project=self.project).count(), 0)
        self.assertEqual(OutlineChatHistory.objects.count(), 0)

    @patch('apps.outline.views.get_llm_client')
    def test_no_conflict_returns_empty_patches(self, mock_get, mock_close):
        """无 patch 时正确提示无冲突"""
        mock_get.return_value = _FakeLLMClient(items=[
            LLMResponse(type='json', data={'patch_list': []}),
        ])

        events = _read_sse(self._post_valid())

        self.assertEqual(_event_types(events), ['complete'])
        self.assertEqual(events[-1]['patches'], [])
        self.assertEqual(events[-1]['conflict_count'], 0)
        self.assertFalse(events[-1]['has_conflict'])

    @patch('apps.outline.views.get_llm_client')
    def test_skips_non_dict_patch_items(self, mock_get, mock_close):
        """patch_list 中的非字典项被跳过，不污染结果"""
        mock_get.return_value = _FakeLLMClient(items=[
            LLMResponse(type='json', data={'patch_list': [
                'not-a-dict',
                {'old_snippet': 'A', 'new_snippet': 'B'},
            ]}),
        ])

        events = _read_sse(self._post_valid())

        self.assertEqual(events[-1]['conflict_count'], 1)
        self.assertEqual(events[-1]['patches'][0]['old_snippet'], 'A')

    @patch('apps.outline.views.get_llm_client')
    def test_source_outline_id_used_when_body_absent(self, mock_get, mock_close):
        """未传正文时按 source_outline_id 读取源大纲"""
        source = _create_outline(self.project, version=1, content='# 源大纲正文')
        fake = _FakeLLMClient(items=[LLMResponse(type='json', data={'patch_list': []})])
        mock_get.return_value = fake

        events = _read_sse(self._post_valid(source_outline='', source_outline_id=source.id))

        self.assertEqual(events[-1]['type'], 'complete')
        user_prompt = fake.calls[0]['messages'][-1][1]
        self.assertIn('# 源大纲正文', user_prompt)
        self.assertIn('# 新世界观', user_prompt)

    @patch('apps.outline.views.get_llm_client')
    def test_llm_parse_error_emits_error_event(self, mock_get, mock_close):
        """LLM 格式异常耗尽重试 → error 事件"""
        mock_get.return_value = _FakeLLMClient(
            stream_error=ParseError('AI 多次输出格式异常，请重新发送消息或稍后再试'),
        )

        events = _read_sse(self._post_valid())

        self.assertEqual(events[-1]['type'], 'error')
        self.assertIn('格式异常', events[-1]['message'])
