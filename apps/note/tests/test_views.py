"""
note 接口测试（阶段 2.7）

覆盖：模型、序列化器、列表/详情 CRUD、AI 润色（统一封装层 + 标准 JSON 协议）

运行命令:
    python manage.py test apps.note.tests --keepdb
"""
import json
from unittest.mock import patch, MagicMock

from django.test import TestCase
from django.contrib.auth import get_user_model
from rest_framework.test import APIRequestFactory, force_authenticate

from apps.project.models import ProjectList
from apps.note.models import Note
from apps.note.views import ApiNotesView, ApiNoteDetailView, ApiNotePolishView
from agent.llm_client import LLMResponse, ResponseFormat

User = get_user_model()


# ========== 辅助函数 ==========

def _create_user(username='note_user'):
    return User.objects.create_user(username=username, password='testpass123')


def _create_project(user, title='随手记测试项目'):
    return ProjectList.objects.create(user=user, title=title)


def _create_note(user, project, content='笔记内容', title='笔记标题', **kwargs):
    return Note.objects.create(user=user, project=project, content=content, title=title, **kwargs)


# ========== 模型测试 ==========

class NoteModelTest(TestCase):
    """Note 模型测试"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)

    def test_create_note(self):
        """创建笔记：默认状态与删除标记"""
        note = _create_note(self.user, self.project)
        self.assertEqual(note.status, 'unused')
        self.assertFalse(note.is_deleted)
        self.assertIsNotNone(note.created_at)

    def test_str_uses_title(self):
        """__str__ 优先取标题"""
        note = _create_note(self.user, self.project, title='觉醒')
        self.assertEqual(str(note), '觉醒')

    def test_str_falls_back_to_id(self):
        """无标题时 __str__ 回退为 id"""
        note = _create_note(self.user, self.project, title='')
        self.assertEqual(str(note), f'随手记 {note.id}')

    def test_ordering(self):
        """按创建时间倒序"""
        first = _create_note(self.user, self.project, title='A')
        second = _create_note(self.user, self.project, title='B')
        self.assertEqual(list(Note.objects.all()), [second, first])


# ========== CRUD 接口测试 ==========

class NoteCrudTest(TestCase):
    """笔记列表 / 详情接口测试"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user('note_crud_user')
        self.project = _create_project(self.user)
        self.note = _create_note(self.user, self.project, content='原始内容', title='原始标题')

    def _get(self, view, params=None, **url_kwargs):
        request = self.factory.get('/x/', params or {})
        force_authenticate(request, user=self.user)
        resp = view.as_view()(request, project_id=self.project.pk, **url_kwargs)
        resp.render()
        return resp

    def _send(self, method, view, data=None, **url_kwargs):
        request = getattr(self.factory, method)(
            '/x/', data=json.dumps(data or {}), content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        resp = view.as_view()(request, project_id=self.project.pk, **url_kwargs)
        resp.render()
        return resp

    # ---- 列表 ----

    def test_list_returns_notes(self):
        """列表返回全部笔记"""
        resp = self._get(ApiNotesView)
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.content)
        self.assertTrue(body['success'])
        self.assertEqual(len(body['data']), 1)
        self.assertEqual(body['data'][0]['title'], '原始标题')

    def test_list_truncates_long_content(self):
        """列表对超长内容做 100 字截断"""
        long_content = '字' * 150
        self.note.content = long_content
        self.note.save(update_fields=['content'])
        body = json.loads(self._get(ApiNotesView).content)
        self.assertEqual(body['data'][0]['content'], '字' * 100 + '...')

    def test_list_search_matches_content_or_title(self):
        """search 参数按标题 / 内容模糊匹配"""
        _create_note(self.user, self.project, content='无关内容', title='无关标题')
        body = json.loads(self._get(ApiNotesView, {'search': '原始'}).content)
        self.assertEqual(len(body['data']), 1)
        self.assertEqual(body['data'][0]['title'], '原始标题')

    def test_list_search_no_match(self):
        """search 无匹配时返回空列表"""
        body = json.loads(self._get(ApiNotesView, {'search': '不存在的关键词'}).content)
        self.assertEqual(body['data'], [])

    def test_status_display_in_serializer(self):
        """序列化器输出状态中文名"""
        body = json.loads(self._get(ApiNotesView).content)
        self.assertEqual(body['data'][0]['status_display'], '未使用')

    # ---- 新建 ----

    def test_create_note(self):
        """新建笔记成功"""
        resp = self._send('post', ApiNotesView, {'content': '新内容', 'title': '新标题'})
        self.assertEqual(resp.status_code, 200)
        body = json.loads(resp.content)
        self.assertTrue(body['success'])
        self.assertEqual(body['note']['content'], '新内容')

    def test_create_empty_content_rejected(self):
        """空内容返回 400"""
        resp = self._send('post', ApiNotesView, {'content': '   '})
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(json.loads(resp.content)['error'], '内容不能为空')

    # ---- 详情 ----

    def test_detail_get(self):
        """详情返回单条笔记"""
        resp = self._get(ApiNoteDetailView, note_id=self.note.pk)
        body = json.loads(resp.content)
        self.assertEqual(body['note']['title'], '原始标题')

    def test_detail_put_updates_fields(self):
        """PUT 可更新内容 / 标题 / 状态"""
        resp = self._send(
            'put', ApiNoteDetailView,
            {'content': '改后内容', 'title': '改后标题', 'status': 'used'},
            note_id=self.note.pk,
        )
        body = json.loads(resp.content)
        self.assertEqual(body['note']['content'], '改后内容')
        self.assertEqual(body['note']['title'], '改后标题')
        self.assertEqual(body['note']['status'], 'used')

    def test_detail_put_ignores_absent_fields(self):
        """PUT 未传的字段保持不变"""
        resp = self._send('put', ApiNoteDetailView, {}, note_id=self.note.pk)
        body = json.loads(resp.content)
        self.assertEqual(body['note']['content'], '原始内容')
        self.assertEqual(body['note']['status'], 'unused')

    def test_detail_delete(self):
        """DELETE 删除笔记"""
        resp = self._send('delete', ApiNoteDetailView, note_id=self.note.pk)
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Note.objects.filter(pk=self.note.pk).exists())


# ========== AI 润色（阶段 2.7 统一封装层）==========

class _FakeLLMClient:
    """测试用 LLM 客户端（对齐 `LLMClient` 契约）"""

    def __init__(self, stream_items=None, stream_error=None):
        self.stream_items = stream_items or []
        self.stream_error = stream_error
        self.calls = []
        self.config = MagicMock(params={})
        self.model = 'fake-model'

    @property
    def runnable(self):
        from langchain_core.runnables import RunnableLambda
        return RunnableLambda(lambda _input: '')

    def stream_chain(self, chain, input_vars=None, response_format=None):
        self.calls.append({'method': 'stream_chain', 'input_vars': input_vars,
                           'response_format': response_format, 'chain': chain})
        if self.stream_error is not None:
            raise self.stream_error
        for item in self.stream_items:
            yield item


def _read_sse(response):
    """消费 StreamingHttpResponse，返回解析后的 SSE 事件列表"""
    raw = b''.join(response.streaming_content).decode('utf-8')
    events = []
    for line in raw.split('\n'):
        line = line.strip()
        if line.startswith('data: '):
            events.append(json.loads(line[len('data: '):]))
    return events


class ApiNotePolishViewLLMTest(TestCase):
    """AI 润色接口：统一封装层 + 扁平 complete 协议"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user('note_polish_user')
        self.project = _create_project(self.user, '润色测试项目')

    def _post(self, data=None):
        request = self.factory.post(
            '/x/', data=json.dumps(data or {}), content_type='application/json',
        )
        force_authenticate(request, user=self.user)
        return ApiNotePolishView.as_view()(request, project_id=self.project.pk)

    def test_empty_content_rejected(self):
        """空内容返回 400，不触发 LLM"""
        with patch('apps.note.views.get_llm_client') as mock_get:
            resp = self._post({'content': '  '})
        self.assertEqual(resp.status_code, 400)
        mock_get.assert_not_called()

    @patch('apps.note.views.get_llm_client')
    def test_flat_complete_with_title_and_content(self, mock_get):
        """扁平 complete 直接携带 title / content（D18）"""
        client = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data={'title': '觉醒之夜', 'content': '润色后的正文'},
                        raw_content='{"title": "觉醒之夜", "content": "润色后的正文"}'),
        ])
        mock_get.return_value = client

        events = _read_sse(self._post({'content': '原文', 'title': '旧标题'}))

        types = [e['type'] for e in events]
        self.assertEqual(types, ['complete'])
        self.assertEqual(events[0]['title'], '觉醒之夜')
        self.assertEqual(events[0]['content'], '润色后的正文')
        self.assertNotIn('data', events[0])

    @patch('apps.note.views.get_llm_client')
    def test_no_raw_chunk_emitted(self, mock_get):
        """原始流为 JSON：不推送无意义的 chunk（emit_raw=False）"""
        client = _FakeLLMClient(stream_items=[
            LLMResponse(type='chunk', data='{"title": "觉醒'),
            LLMResponse(type='chunk', data='之夜", "content": "正文"}'),
            LLMResponse(type='json', data={'title': '觉醒之夜', 'content': '正文'},
                        raw_content='{"title": "觉醒之夜", "content": "正文"}'),
        ])
        mock_get.return_value = client

        events = _read_sse(self._post({'content': '原文'}))
        self.assertNotIn('chunk', [e['type'] for e in events])
        self.assertEqual(events[-1]['type'], 'complete')

    @patch('apps.note.views.get_llm_client')
    def test_input_vars_and_json_format(self, mock_get):
        """chain 输入变量含 content / title_section，且请求 JSON 格式"""
        client = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data={'title': 'T', 'content': 'C'}, raw_content='{}'),
        ])
        mock_get.return_value = client

        _read_sse(self._post({'content': '原文内容', 'title': '原标题'}))

        self.assertEqual(client.calls[0]['method'], 'stream_chain')
        self.assertEqual(client.calls[0]['response_format'], ResponseFormat.JSON)
        input_vars = client.calls[0]['input_vars']
        self.assertEqual(input_vars['content'], '原文内容')
        self.assertIn('原标题', input_vars['title_section'])

    @patch('apps.note.views.get_llm_client')
    def test_title_falls_back_to_original(self, mock_get):
        """模型未返回 title 时回退为原标题"""
        client = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data={'content': '只有正文'}, raw_content='{}'),
        ])
        mock_get.return_value = client

        events = _read_sse(self._post({'content': '原文', 'title': '原标题'}))
        self.assertEqual(events[0]['title'], '原标题')
        self.assertNotIn('data', events[0])

    @patch('apps.note.views.get_llm_client')
    def test_scene_and_task_type(self, mock_get):
        """场景为 note_polish，task_type 一致"""
        client = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data={'title': 'T', 'content': 'C'}, raw_content='{}'),
        ])
        mock_get.return_value = client

        _read_sse(self._post({'content': '原文'}))

        kwargs = mock_get.call_args.kwargs
        self.assertEqual(kwargs['scene'], 'note_polish')
        self.assertEqual(kwargs['task_type'], 'note_polish')
        self.assertEqual(kwargs['response_format'], ResponseFormat.JSON)

    @patch('apps.note.views.get_llm_client')
    def test_stream_error_yields_error_event(self, mock_get):
        """流异常时发 error 事件（不再 500）"""
        mock_get.return_value = _FakeLLMClient(stream_error=RuntimeError('boom'))

        events = _read_sse(self._post({'content': '原文'}))
        self.assertEqual(events[-1]['type'], 'error')
        self.assertEqual(events[-1]['message'], 'AI 整理失败，请重试')

    @patch('apps.note.views.get_llm_client')
    def test_empty_result_logs_and_completes(self, mock_get):
        """解析结果缺 content：仍发 complete（由前端提示），并记录日志"""
        client = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data={}, raw_content='bad'),
        ])
        mock_get.return_value = client

        events = _read_sse(self._post({'content': '原文', 'title': '旧标题'}))
        self.assertEqual(events[-1]['type'], 'complete')
        self.assertEqual(events[-1]['content'], '')
        self.assertEqual(events[-1]['title'], '旧标题')
