"""
timeline 图谱接口测试

运行命令:
    python manage.py test apps.timeline.tests.test_views --keepdb
    python manage.py test apps.timeline.tests.test_views.TimelineGraphApiTest --keepdb
    python manage.py test apps.timeline.tests.test_views.TimelineGraphStatsApiTest --keepdb
"""
import json
from unittest.mock import patch

from django.test import TestCase
from django.contrib.auth.models import User
from rest_framework.test import APIRequestFactory, force_authenticate

from agent.llm_client import LLMResponse, ResponseFormat
from apps.project.models import ProjectList
from apps.characters.models import Character, CharacterTrajectory
from apps.timeline.models import TimelineEvent
from apps.timeline.views import ApiTimelineGraphView, ApiTimelineGraphStatsView


def _create_user(username='testuser', password='testpass123'):
    """创建测试用户"""
    return User.objects.create_user(username=username, password=password)


def _create_project(user, title='测试项目', genre='xuanhuan'):
    """创建测试项目"""
    return ProjectList.objects.create(user=user, title=title, genre=genre)


def _create_character(project, name='林风', role_type='主角'):
    """创建测试角色"""
    return Character.objects.create(project=project, name=name, role_type=role_type)


def _create_event(project, title='事件', start_year=1, event_type='main', location='', **kwargs):
    """创建测试时间线事件"""
    return TimelineEvent.objects.create(
        project=project, title=title, start_year=start_year,
        event_type=event_type, location=location, **kwargs
    )


def _create_trajectory(character, project, title='轨迹', **kwargs):
    """创建测试角色轨迹"""
    return CharacterTrajectory.objects.create(
        character=character, project=project, title=title, **kwargs
    )


class TimelineGraphApiTest(TestCase):
    """图谱聚合数据 API 测试"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.view = ApiTimelineGraphView.as_view()

    def test_graph_global_view(self):
        """GET /api/projects/<pk>/timeline/graph/ 返回全局视图数据"""
        event = _create_event(self.project, title='林风出生', start_year=1, location='青云城')
        character = _create_character(self.project)
        event.characters.add(character)

        request = self.factory.get(f'/api/projects/{self.project.pk}/timeline/graph/')
        force_authenticate(request, user=self.user)
        response = self.view(request, project_id=self.project.pk)

        self.assertEqual(response.status_code, 200)
        data = response.data
        self.assertTrue(data['success'])
        self.assertIn('timeline', data['data'])
        self.assertIn('meta', data['data'])
        self.assertEqual(len(data['data']['timeline']), 1)
        self.assertEqual(data['data']['timeline'][0]['title'], '林风出生')
        self.assertEqual(data['data']['meta']['total_events'], 1)

    def test_graph_character_view(self):
        """带 ?view=character&character_id=<id> 参数，验证返回 trajectories"""
        character = _create_character(self.project, name='林风')
        event = _create_event(self.project, title='林风入门', start_year=1)
        event.characters.add(character)
        _create_trajectory(character, self.project, title='入门修炼')

        request = self.factory.get(
            f'/api/projects/{self.project.pk}/timeline/graph/',
            {'view': 'character', 'character_id': character.pk}
        )
        force_authenticate(request, user=self.user)
        response = self.view(request, project_id=self.project.pk)

        self.assertEqual(response.status_code, 200)
        data = response.data
        self.assertTrue(data['success'])
        self.assertIn('trajectories', data['data'])
        self.assertEqual(len(data['data']['trajectories']), 1)
        self.assertEqual(data['data']['trajectories'][0]['title'], '入门修炼')

    def test_graph_character_view_narrows_trajectories_by_volume_version(self):
        """人物视图的轨迹同样按卷版本收窄，不混入其它版本轨迹"""
        from apps.outline.models import Outline
        from apps.volume.models import VolumeVersion
        outline = Outline.objects.create(project=self.project, version=1, content='大纲')
        vv = VolumeVersion.objects.create(project=self.project, outline=outline, version=1)
        vv2 = VolumeVersion.objects.create(project=self.project, outline=outline, version=2)
        character = _create_character(self.project, name='林风')
        _create_trajectory(character, self.project, title='本版本轨迹', volume_version=vv)
        _create_trajectory(character, self.project, title='其它版本轨迹', volume_version=vv2)

        request = self.factory.get(
            f'/api/projects/{self.project.pk}/timeline/graph/',
            {'view': 'character', 'character_id': character.pk, 'volume_version_id': str(vv.pk)}
        )
        force_authenticate(request, user=self.user)
        response = self.view(request, project_id=self.project.pk)

        self.assertEqual(response.status_code, 200)
        data = response.data
        self.assertTrue(data['success'])
        titles = [t['title'] for t in data['data']['trajectories']]
        self.assertEqual(titles, ['本版本轨迹'])

    def test_graph_location_view(self):
        """带 ?view=location&location_name=青云城 参数，验证只返回该地点事件"""
        _create_event(self.project, title='青云城事件', start_year=1, location='青云城')
        _create_event(self.project, title='帝都事件', start_year=2, location='帝都')

        request = self.factory.get(
            f'/api/projects/{self.project.pk}/timeline/graph/',
            {'view': 'location', 'location_name': '青云城'}
        )
        force_authenticate(request, user=self.user)
        response = self.view(request, project_id=self.project.pk)

        self.assertEqual(response.status_code, 200)
        data = response.data
        self.assertTrue(data['success'])
        self.assertEqual(len(data['data']['timeline']), 1)
        self.assertEqual(data['data']['timeline'][0]['location'], '青云城')
        self.assertEqual(data['data']['meta']['total_events'], 1)

    def test_graph_time_filter(self):
        """带 ?start_year=1&end_year=5 参数，验证时间过滤"""
        _create_event(self.project, title='第1年事件', start_year=1)
        _create_event(self.project, title='第3年事件', start_year=3)
        _create_event(self.project, title='第8年事件', start_year=8)

        request = self.factory.get(
            f'/api/projects/{self.project.pk}/timeline/graph/',
            {'start_year': '1', 'end_year': '5'}
        )
        force_authenticate(request, user=self.user)
        response = self.view(request, project_id=self.project.pk)

        self.assertEqual(response.status_code, 200)
        data = response.data
        self.assertTrue(data['success'])
        self.assertEqual(len(data['data']['timeline']), 2)
        titles = [e['title'] for e in data['data']['timeline']]
        self.assertIn('第1年事件', titles)
        self.assertIn('第3年事件', titles)
        self.assertNotIn('第8年事件', titles)

    def test_graph_narrows_by_volume_version(self):
        """图谱按卷版本收窄：其它版本 / 历史存量事件不得进入图谱

        回归背景：图谱视图原先只按项目过滤（未收窄卷版本），与列表口径不一致
        —— 实测项目 67 选「卷 v1」时列表 1 条、图谱 15 条。
        """
        from apps.outline.models import Outline
        from apps.volume.models import VolumeVersion
        outline = Outline.objects.create(project=self.project, version=1, content='大纲')
        vv = VolumeVersion.objects.create(project=self.project, outline=outline, version=1)
        vv2 = VolumeVersion.objects.create(project=self.project, outline=outline, version=2)
        _create_event(self.project, title='本版本事件', start_year=1, volume_version=vv)
        _create_event(self.project, title='历史存量事件', start_year=2)  # volume_version=None
        _create_event(self.project, title='其它版本事件', start_year=3, volume_version=vv2)

        request = self.factory.get(
            f'/api/projects/{self.project.pk}/timeline/graph/',
            {'volume_version_id': str(vv.pk)}
        )
        force_authenticate(request, user=self.user)
        response = self.view(request, project_id=self.project.pk)

        self.assertEqual(response.status_code, 200)
        data = response.data
        self.assertTrue(data['success'])
        titles = [e['title'] for e in data['data']['timeline']]
        self.assertEqual(titles, ['本版本事件'])
        self.assertEqual(data['data']['meta']['total_events'], 1)

    def test_graph_without_volume_version_keeps_all(self):
        """不传卷版本时保持原有「全项目」行为（历史存量 vv=None 事件仍可见）"""
        _create_event(self.project, title='存量事件', start_year=1)
        request = self.factory.get(f'/api/projects/{self.project.pk}/timeline/graph/')
        force_authenticate(request, user=self.user)
        response = self.view(request, project_id=self.project.pk)

        self.assertEqual(response.status_code, 200)
        data = response.data
        self.assertEqual(len(data['data']['timeline']), 1)
        self.assertEqual(data['data']['timeline'][0]['title'], '存量事件')


class TimelineGraphStatsApiTest(TestCase):
    """统计视图 API 测试"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.view = ApiTimelineGraphStatsView.as_view()

    def test_stats_returns_all_fields(self):
        """GET /api/projects/<pk>/timeline/graph/stats/ 返回所有统计字段"""
        _create_event(self.project, title='事件1', start_year=1, event_type='main')
        _create_character(self.project)

        request = self.factory.get(f'/api/projects/{self.project.pk}/timeline/graph/stats/')
        force_authenticate(request, user=self.user)
        response = self.view(request, project_id=self.project.pk)

        self.assertEqual(response.status_code, 200)
        data = response.data
        self.assertTrue(data['success'])
        stats = data['data']
        self.assertIn('total_events', stats)
        self.assertIn('event_type_counts', stats)
        self.assertIn('time_span', stats)
        self.assertIn('total_characters', stats)
        self.assertIn('total_trajectories', stats)
        self.assertIn('top_characters', stats)
        self.assertIn('top_locations', stats)

    def test_stats_event_type_counts(self):
        """创建不同类型事件，验证 counts 正确"""
        _create_event(self.project, title='主线1', start_year=1, event_type='main')
        _create_event(self.project, title='主线2', start_year=2, event_type='main')
        _create_event(self.project, title='支线1', start_year=3, event_type='side')
        _create_event(self.project, title='人物1', start_year=4, event_type='character')
        _create_event(self.project, title='世界1', start_year=5, event_type='world')
        _create_event(self.project, title='世界2', start_year=6, event_type='world')

        request = self.factory.get(f'/api/projects/{self.project.pk}/timeline/graph/stats/')
        force_authenticate(request, user=self.user)
        response = self.view(request, project_id=self.project.pk)

        self.assertEqual(response.status_code, 200)
        counts = response.data['data']['event_type_counts']
        self.assertEqual(counts['main'], 2)
        self.assertEqual(counts['side'], 1)
        self.assertEqual(counts['character'], 1)
        self.assertEqual(counts['world'], 2)
        self.assertEqual(response.data['data']['total_events'], 6)

    def test_stats_empty_project(self):
        """空项目返回全零/空数据"""
        request = self.factory.get(f'/api/projects/{self.project.pk}/timeline/graph/stats/')
        force_authenticate(request, user=self.user)
        response = self.view(request, project_id=self.project.pk)

        self.assertEqual(response.status_code, 200)
        stats = response.data['data']
        self.assertEqual(stats['total_events'], 0)
        self.assertEqual(stats['event_type_counts'], {})
        self.assertIsNone(stats['time_span']['earliest_year'])
        self.assertIsNone(stats['time_span']['latest_year'])
        self.assertEqual(stats['total_characters'], 0)
        self.assertEqual(stats['total_trajectories'], 0)
        self.assertEqual(stats['top_characters'], [])
        self.assertEqual(stats['top_locations'], [])


# ============ LLM 调用迁移测试（阶段 2.4）============

class _FakeLLMClient:
    """测试用 LLM 客户端

    与真实 `LLMClient` 契约对齐：
    - `runnable` 属性：供视图组合 `prompt | client.runnable`（D13）
    - `stream_chain`：SSE 视图消费的流式入口，产出预设的 `LLMResponse` 序列
    - `invoke_chain`：同步链式入口（合并事件）
    """

    def __init__(self, stream_items=None, invoke_chain_result=None, invoke_chain_error=None):
        self.stream_items = stream_items or []
        self.invoke_chain_result = invoke_chain_result
        self.invoke_chain_error = invoke_chain_error
        self.calls = []

    @property
    def runnable(self):
        from langchain_core.runnables import RunnableLambda
        return RunnableLambda(lambda _input: '')

    def stream_chain(self, chain, input_vars=None, response_format=None):
        self.calls.append({'method': 'stream_chain', 'chain': chain,
                           'input_vars': input_vars, 'response_format': response_format})
        for item in self.stream_items:
            yield item

    def invoke_chain(self, chain, input_vars=None, response_format=None):
        self.calls.append({'method': 'invoke_chain', 'chain': chain,
                           'input_vars': input_vars, 'response_format': response_format})
        if self.invoke_chain_error is not None:
            raise self.invoke_chain_error
        return self.invoke_chain_result


def _read_sse(response):
    """消费 StreamingHttpResponse，返回解析后的事件列表"""
    raw = b''.join(response.streaming_content).decode('utf-8')
    events = []
    for line in raw.split('\n'):
        line = line.strip()
        if line.startswith('data: '):
            events.append(json.loads(line[len('data: '):]))
    return events


def _create_worldview(project, content='# 世界观\n\n这是一个玄幻世界'):
    """创建世界观文档，供需要世界观上下文的 SSE 接口使用"""
    from apps.worldview.models import WorldView
    return WorldView.objects.create(project=project, version=1, content=content)


class _TimelineLLMTestCase(TestCase):
    """时间线 LLM 接口测试公共基类"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user()
        self.project = _create_project(self.user)

    def _post(self, view, url, data=None):
        request = self.factory.post(url, data=data or {}, content_type='application/json')
        force_authenticate(request, user=self.user)
        return view.as_view()(request, project_id=self.project.pk)


class TimelineGenerateStreamTest(_TimelineLLMTestCase):
    """时间线生成 SSE 接口迁移后的协议测试"""

    def _post_generate(self, data=None):
        from apps.timeline.views import ApiTimelineGenerateView
        return self._post(
            ApiTimelineGenerateView,
            f'/api/projects/{self.project.pk}/timeline/generate/',
            data,
        )

    @patch('apps.timeline.views.get_llm_client')
    def test_stream_flat_complete_events(self, mock_get):
        """complete 为扁平结构且含 events；emit_raw=False 不推 chunk"""
        _create_worldview(self.project)
        fake = _FakeLLMClient(stream_items=[
            LLMResponse(type='chunk', data='{"events": [{"title": "林风出生"'),
            LLMResponse(type='json', data={'events': [{'title': '林风出生', 'start_year': 1}]},
                        raw_content='{"events": [{"title": "林风出生", "start_year": 1}]}'),
        ])
        mock_get.return_value = fake

        events = _read_sse(self._post_generate({'extra_prompt': '多生成一些'}))
        types = [e['type'] for e in events]

        self.assertEqual(types, ['complete'])
        self.assertEqual(events[-1]['events'], [{'title': '林风出生', 'start_year': 1}])
        kwargs = mock_get.call_args.kwargs
        self.assertEqual(kwargs['scene'], 'timeline_generate')
        self.assertEqual(kwargs['task_type'], 'timeline_generate')
        self.assertEqual(kwargs['response_format'], ResponseFormat.JSON)
        self.assertIsNotNone(kwargs['json_schema'])
        self.assertIsNotNone(kwargs['json_schema']['schema']['properties']['events'])

    @patch('apps.timeline.views.get_llm_client')
    def test_stream_empty_events_when_not_list(self, mock_get):
        """LLM 输出缺少 events 数组时 complete 返回空事件列表"""
        _create_worldview(self.project)
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data={'title': '不是数组'}, raw_content='{"title": "不是数组"}'),
        ])

        events = _read_sse(self._post_generate())
        self.assertEqual(events[-1]['events'], [])

    @patch('apps.timeline.views.get_llm_client')
    def test_llm_error_emits_error_event(self, mock_get):
        """LLM 未产出最终结果时推送 error 事件"""
        _create_worldview(self.project)
        mock_get.return_value = _FakeLLMClient(stream_items=[])

        events = _read_sse(self._post_generate())
        self.assertEqual(events[-1]['type'], 'error')
        self.assertIn('时间线生成失败', events[-1]['message'])

    def test_missing_worldview_returns_400(self):
        """项目没有世界观时返回 400"""
        response = self._post_generate()
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['error'], 'no_worldview')


class TimelineChatGenerateStreamTest(_TimelineLLMTestCase):
    """时间线增量生成 SSE 接口迁移后的协议测试"""

    def _post_chat(self, data=None):
        from apps.timeline.views import ApiTimelineChatGenerateView
        return self._post(
            ApiTimelineChatGenerateView,
            f'/api/projects/{self.project.pk}/timeline/chat-generate/',
            data,
        )

    @patch('apps.timeline.views.get_llm_client')
    def test_stream_flat_complete_items(self, mock_get):
        """complete 为扁平结构且含 items，task_type=timeline_chat"""
        _create_worldview(self.project)
        fake = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data={'items': [{'operation': 'add', 'title': '新增事件'}]},
                        raw_content='{"items": [{"operation": "add", "title": "新增事件"}]}'),
        ])
        mock_get.return_value = fake

        events = _read_sse(self._post_chat({'user_input': '增加一个事件'}))
        self.assertEqual(events[-1]['type'], 'complete')
        self.assertEqual(events[-1]['items'], [{'operation': 'add', 'title': '新增事件'}])
        self.assertEqual(mock_get.call_args.kwargs['task_type'], 'timeline_chat')
        self.assertIsNotNone(mock_get.call_args.kwargs['json_schema'])
        # 无 last_ai_message 时不携带该变量
        self.assertNotIn('last_ai_message', fake.calls[0]['input_vars'])

    @patch('apps.timeline.views.get_llm_client')
    def test_with_last_ai_message_passes_variable(self, mock_get):
        """传入 last_ai_message 时该变量进入 chain 输入"""
        _create_worldview(self.project)
        fake = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data={'items': []}, raw_content='{"items": []}'),
        ])
        mock_get.return_value = fake

        events = _read_sse(self._post_chat({
            'user_input': '继续', 'last_ai_message': '上一段回答', 'current_timeline': '事件A',
        }))
        self.assertEqual(events[-1]['items'], [])
        self.assertEqual(fake.calls[0]['input_vars']['last_ai_message'], '上一段回答')
        self.assertEqual(fake.calls[0]['input_vars']['current_timeline'], '事件A')

    def test_missing_worldview_returns_400(self):
        """项目没有世界观时返回 400"""
        response = self._post_chat({'user_input': 'x'})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['error'], 'no_worldview')


class TimelineSingleOptimizeStreamTest(_TimelineLLMTestCase):
    """单事件优化 SSE 接口迁移后的协议测试"""

    def _post_optimize(self, data=None):
        from apps.timeline.views import ApiTimelineSingleOptimizeView
        return self._post(
            ApiTimelineSingleOptimizeView,
            f'/api/projects/{self.project.pk}/timeline/optimize-single/',
            data,
        )

    @patch('apps.timeline.views.get_llm_client')
    def test_stream_flat_complete_dict(self, mock_get):
        """complete 为扁平 dict（事件字段直接平铺）"""
        _create_worldview(self.project)
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data={'title': '优化后标题', 'content': '优化后内容'},
                        raw_content='{"title": "优化后标题", "content": "优化后内容"}'),
        ])

        events = _read_sse(self._post_optimize({'title': '原标题', 'content': '原内容'}))
        self.assertEqual(events[-1]['type'], 'complete')
        self.assertEqual(events[-1]['title'], '优化后标题')
        self.assertEqual(events[-1]['content'], '优化后内容')
        self.assertEqual(mock_get.call_args.kwargs['task_type'], 'timeline_single_optimize')

    @patch('apps.timeline.views.get_llm_client')
    def test_non_dict_result_falls_back_to_empty(self, mock_get):
        """LLM 输出非 dict 时 complete 为仅含 type 的扁平结构"""
        _create_worldview(self.project)
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data=['不是对象'], raw_content='["不是对象"]'),
        ])

        events = _read_sse(self._post_optimize({'title': '原标题'}))
        self.assertEqual(events[-1], {'type': 'complete'})

    @patch('apps.timeline.views.get_llm_client')
    def test_with_prev_next_context(self, mock_get):
        """传入相邻事件时构建上下文文本"""
        _create_worldview(self.project)
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data={'title': '优化标题'}, raw_content='{"title": "优化标题"}'),
        ])

        events = _read_sse(self._post_optimize({
            'title': '原标题',
            'prev_item': {'title': '上一个', 'start_year': 1, 'content': '前情'},
            'next_item': {'title': '下一个', 'start_year': 5, 'description': '后续'},
        }))
        self.assertEqual(events[-1]['title'], '优化标题')

    def test_empty_title_and_content_returns_400(self):
        """标题和内容同时为空时参数校验失败"""
        response = self._post_optimize({})
        self.assertEqual(response.status_code, 400)

    def test_missing_worldview_returns_400(self):
        """项目没有世界观时返回 400"""
        response = self._post_optimize({'title': '标题'})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['error'], 'no_worldview')


class TimelineGenerateFieldsStreamTest(_TimelineLLMTestCase):
    """事件字段生成 SSE 接口迁移后的协议测试"""

    def _post_fields(self, data=None):
        from apps.timeline.views import ApiTimelineGenerateFieldsView
        return self._post(
            ApiTimelineGenerateFieldsView,
            f'/api/projects/{self.project.pk}/timeline/generate-fields/',
            data,
        )

    @patch('apps.timeline.views.get_llm_client')
    def test_stream_flat_complete_dict(self, mock_get):
        """complete 为扁平 dict，task_type=timeline_generate_fields"""
        _create_worldview(self.project)
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data={'title': '生成标题', 'start_year': 3},
                        raw_content='{"title": "生成标题", "start_year": 3}'),
        ])

        events = _read_sse(self._post_fields({'description': '主角出山'}))
        self.assertEqual(events[-1]['title'], '生成标题')
        self.assertEqual(events[-1]['start_year'], 3)
        self.assertEqual(mock_get.call_args.kwargs['task_type'], 'timeline_generate_fields')

    def test_missing_description_returns_400(self):
        """缺少描述时参数校验失败"""
        response = self._post_fields({})
        self.assertEqual(response.status_code, 400)

    def test_missing_worldview_returns_400(self):
        """项目没有世界观时返回 400"""
        response = self._post_fields({'description': '主角出山'})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['error'], 'no_worldview')


class TimelineMergeViewTest(_TimelineLLMTestCase):
    """合并事件接口从正则解析迁移到 invoke_chain 后的行为"""

    def setUp(self):
        super().setUp()
        _create_worldview(self.project)
        self.e1 = _create_event(self.project, title='事件甲', start_year=1)
        self.e2 = _create_event(self.project, title='事件乙', start_year=2)

    def _post_merge(self, data):
        from apps.timeline.views import ApiTimelineMergeView
        return self._post(
            ApiTimelineMergeView,
            f'/api/projects/{self.project.pk}/timeline/merge/',
            data,
        )

    @patch('apps.timeline.views.get_llm_client')
    def test_merge_uses_invoke_chain_result(self, mock_get):
        """合并结果取自 invoke_chain 返回的 dict"""
        mock_get.return_value = _FakeLLMClient(invoke_chain_result=LLMResponse(
            type='json', data={'title': '合并标题', 'description': '合并描述'}))
        response = self._post_merge({'event_ids': [self.e1.id, self.e2.id]})

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['success'])
        self.assertEqual(response.data['event']['title'], '合并标题')
        self.assertEqual(response.data['event']['description'], '合并描述')
        self.assertEqual(TimelineEvent.objects.filter(project=self.project).count(), 1)
        self.assertEqual(mock_get.call_args.kwargs['task_type'], 'timeline_merge')

    @patch('apps.timeline.views.get_llm_client')
    def test_merge_llm_error_falls_back_to_first_event(self, mock_get):
        """LLM 调用异常时回退为第一个事件的标题与描述"""
        mock_get.return_value = _FakeLLMClient(invoke_chain_error=RuntimeError('boom'))
        response = self._post_merge({'event_ids': [self.e1.id, self.e2.id]})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['event']['title'], '事件甲')

    @patch('apps.timeline.views.get_llm_client')
    def test_merge_without_ai_title_falls_back_to_joined_titles(self, mock_get):
        """LLM 未返回标题时用事件标题拼接"""
        mock_get.return_value = _FakeLLMClient(invoke_chain_result=LLMResponse(
            type='json', data={}))
        response = self._post_merge({'event_ids': [self.e1.id, self.e2.id]})

        self.assertEqual(response.status_code, 200)
        self.assertIn('事件甲', response.data['event']['title'])
        self.assertIn('事件乙', response.data['event']['title'])

    def test_merge_too_few_ids_returns_400(self):
        """少于 2 个事件时参数校验失败"""
        response = self._post_merge({'event_ids': [self.e1.id]})
        self.assertEqual(response.status_code, 400)

    def test_merge_unknown_event_returns_404(self):
        """事件不存在时返回 404"""
        response = self._post_merge({'event_ids': [self.e1.id, 999999]})
        self.assertEqual(response.status_code, 404)

    def test_merge_missing_worldview_returns_400(self):
        """项目没有世界观时返回 400"""
        from apps.worldview.models import WorldView
        WorldView.objects.filter(project=self.project).delete()
        response = self._post_merge({'event_ids': [self.e1.id, self.e2.id]})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['error'], 'no_worldview')


class TimelineCheckStreamTest(_TimelineLLMTestCase):
    """时间线一致性检查 SSE 接口迁移后的协议测试"""

    def _post_check(self, data=None):
        from apps.timeline.views import ApiTimelineCheckView
        return self._post(
            ApiTimelineCheckView,
            f'/api/projects/{self.project.pk}/timeline/check/',
            data,
        )

    @patch('apps.timeline.views.get_llm_client')
    def test_stream_flat_complete_issues(self, mock_get):
        """complete 为扁平结构且含 issues，task_type=timeline_check"""
        _create_worldview(self.project)
        _create_event(self.project, title='事件甲', start_year=1)
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data={'issues': [{'type': 'duplicate', 'description': '重复'}]},
                        raw_content='{"issues": [{"type": "duplicate", "description": "重复"}]}'),
        ])

        events = _read_sse(self._post_check())
        self.assertEqual(events[-1]['type'], 'complete')
        self.assertEqual(events[-1]['issues'], [{'type': 'duplicate', 'description': '重复'}])
        self.assertEqual(mock_get.call_args.kwargs['task_type'], 'timeline_check')
        self.assertIsNotNone(mock_get.call_args.kwargs['json_schema'])

    @patch('apps.timeline.views.get_llm_client')
    def test_non_list_result_falls_back_to_empty(self, mock_get):
        """LLM 输出非数组时 complete 为空 issues"""
        _create_worldview(self.project)
        _create_event(self.project, title='事件甲', start_year=1)
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data={'type': 'pass'}, raw_content='{"type": "pass"}'),
        ])

        events = _read_sse(self._post_check())
        self.assertEqual(events[-1]['issues'], [])

    @patch('apps.timeline.views.get_llm_client')
    def test_check_narrows_events_by_volume_version(self, mock_get):
        """一致性检查按卷版本收窄：其它版本事件不得进入提示词

        回归背景：不加收窄会把全项目事件（含历史存量 vv=None）都塞进提示词，
        实测 14 条事件时 mimo 输出失控撞满 max_tokens 截断（finish_reason=length）。
        """
        from apps.outline.models import Outline
        from apps.volume.models import VolumeVersion
        _create_worldview(self.project)
        outline = Outline.objects.create(project=self.project, version=1, content='大纲')
        vv = VolumeVersion.objects.create(project=self.project, outline=outline, version=1)
        _create_event(self.project, title='本版本事件', volume_version=vv)
        _create_event(self.project, title='其它版本事件')
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data={'issues': []}, raw_content='{"issues": []}'),
        ])

        _read_sse(self._post_check({'volume_version_id': vv.pk}))

        fake = mock_get.return_value
        current_timeline = fake.calls[0]['input_vars']['current_timeline']
        self.assertIn('本版本事件', current_timeline)
        self.assertNotIn('其它版本事件', current_timeline)

    def test_no_worldview_returns_400(self):
        """项目没有世界观时返回 400"""
        response = self._post_check()
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['error'], 'no_worldview')

    def test_no_events_returns_400(self):
        """没有时间线事件时返回 400"""
        _create_worldview(self.project)
        response = self._post_check()
        self.assertEqual(response.status_code, 400)
        self.assertIn('没有时间线事件', response.data['message'])


class TimelineCheckOptimizeStreamTest(_TimelineLLMTestCase):
    """时间线检查修复 SSE 接口迁移后的协议测试"""

    def setUp(self):
        super().setUp()
        _create_worldview(self.project)
        self.event = _create_event(self.project, title='事件甲', start_year=1)

    def _post_check_optimize(self, data):
        from apps.timeline.views import ApiTimelineCheckOptimizeView
        return self._post(
            ApiTimelineCheckOptimizeView,
            f'/api/projects/{self.project.pk}/timeline/check/optimize/',
            data,
        )

    @patch('apps.timeline.views.get_llm_client')
    def test_stream_flat_complete_items_by_id(self, mock_get):
        """按 id 解析事件，complete 含 items"""
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data={'items': [{'match_title': '事件甲', 'title': '修正标题'}]},
                        raw_content='{"items": [{"match_title": "事件甲", "title": "修正标题"}]}'),
        ])

        events = _read_sse(self._post_check_optimize({
            'events': [{'id': self.event.id, 'title': '事件甲', 'reasons': ['时间冲突']}],
            'user_solution': '调整为第二年',
        }))
        self.assertEqual(events[-1]['type'], 'complete')
        self.assertEqual(events[-1]['items'], [{'match_title': '事件甲', 'title': '修正标题'}])
        self.assertEqual(mock_get.call_args.kwargs['task_type'], 'timeline_check_optimize')
        self.assertIsNotNone(mock_get.call_args.kwargs['json_schema'])

    @patch('apps.timeline.views.get_llm_client')
    def test_resolve_event_by_title(self, mock_get):
        """无 id 时按标题解析事件"""
        mock_get.return_value = _FakeLLMClient(stream_items=[
            LLMResponse(type='json', data={'items': []}, raw_content='{"items": []}'),
        ])

        events = _read_sse(self._post_check_optimize({
            'events': [{'title': '事件甲', 'reasons': ['逻辑矛盾']}],
        }))
        self.assertEqual(events[-1]['items'], [])

    def test_unresolved_events_returns_400(self):
        """没有任何事件匹配时返回 400"""
        response = self._post_check_optimize({
            'events': [{'id': 999999, 'title': '不存在'}],
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn('未找到任何对应的事件', response.data['message'])

    def test_missing_worldview_returns_400(self):
        """项目没有世界观时返回 400"""
        from apps.worldview.models import WorldView
        WorldView.objects.filter(project=self.project).delete()
        response = self._post_check_optimize({
            'events': [{'id': self.event.id, 'title': '事件甲'}],
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn('世界观', response.data['message'])

    def test_invalid_events_param_returns_400(self):
        """缺少 events 参数时参数校验失败"""
        response = self._post_check_optimize({'user_solution': 'x'})
        self.assertEqual(response.status_code, 400)


# ============ 非 LLM 接口测试（事件 CRUD / 拆分 / 图谱过滤）============

class TimelineEventCrudApiTest(_TimelineLLMTestCase):
    """时间线事件列表与详情接口测试"""

    def _list_url(self):
        return f'/api/projects/{self.project.pk}/timeline/events/'

    def _detail_url(self, event_id):
        return f'/api/projects/{self.project.pk}/timeline/events/{event_id}/'

    def _request(self, method, view, url, data=None, **kwargs):
        if method == 'get':
            request = self.factory.get(url)
        elif method == 'put':
            request = self.factory.put(url, data=data, content_type='application/json')
        elif method == 'patch':
            request = self.factory.patch(url, data=data, content_type='application/json')
        elif method == 'delete':
            request = self.factory.delete(url)
        else:
            request = self.factory.post(url, data=data, content_type='application/json')
        force_authenticate(request, user=self.user)
        return view.as_view()(request, project_id=self.project.pk, **kwargs)

    def test_list_with_worldview_overview(self):
        """列表返回事件与截断后的世界观概览"""
        from apps.timeline.views import ApiTimelineEventListView
        _create_worldview(self.project, content='世' * 150)
        _create_event(self.project, title='事件甲', start_year=1, location='青云城')

        response = self._request('get', ApiTimelineEventListView, self._list_url())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data['events']), 1)
        self.assertEqual(response.data['events'][0]['title'], '事件甲')
        self.assertTrue(response.data['worldview_info']['overview'].endswith('...'))

    def test_list_without_worldview(self):
        """没有世界观时 worldview_info 为 None"""
        from apps.timeline.views import ApiTimelineEventListView
        event = _create_event(self.project, title='事件甲', start_year=1)
        request = self.factory.get(self._list_url())
        force_authenticate(request, user=self.user)
        response = ApiTimelineEventListView.as_view()(request, project_id=self.project.pk)

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.data['worldview_info'])

    def test_create_event(self):
        """创建事件返回 success 并落库"""
        from apps.timeline.views import ApiTimelineEventListView
        payload = {
            'title': '新建事件', 'description': '描述', 'era_unit': '开元',
            'start_year': 1, 'start_month': 1, 'end_year': 2, 'end_month': 2,
        }
        with self.captureOnCommitCallbacks(execute=True):
            response = ApiTimelineEventListView.as_view()(
                self._auth_post(self._list_url(), payload), project_id=self.project.pk)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['success'])
        self.assertEqual(response.data['title'], '新建事件')
        self.assertTrue(TimelineEvent.objects.filter(project=self.project, title='新建事件').exists())

    def test_update_event_via_post(self):
        """带 id 的 POST 更新已有事件"""
        from apps.timeline.views import ApiTimelineEventListView
        event = _create_event(self.project, title='旧标题', start_year=1)
        payload = {
            'id': event.id, 'title': '新标题', 'description': '新描述', 'era_unit': '',
            'start_year': 3, 'start_month': 0, 'end_year': 4, 'end_month': 0,
        }
        with self.captureOnCommitCallbacks(execute=True):
            response = ApiTimelineEventListView.as_view()(
                self._auth_post(self._list_url(), payload), project_id=self.project.pk)

        self.assertEqual(response.status_code, 200)
        event.refresh_from_db()
        self.assertEqual(event.title, '新标题')

    def test_update_unknown_event_returns_404(self):
        """POST 更新不存在的事件返回 404"""
        from apps.timeline.views import ApiTimelineEventListView
        payload = {
            'id': 999999, 'title': '标题', 'description': '', 'era_unit': '',
            'start_year': 1, 'start_month': 0, 'end_year': 1, 'end_month': 0,
        }
        response = ApiTimelineEventListView.as_view()(
            self._auth_post(self._list_url(), payload), project_id=self.project.pk)
        self.assertEqual(response.status_code, 404)

    def test_create_invalid_returns_400(self):
        """缺少必填字段时参数校验失败"""
        from apps.timeline.views import ApiTimelineEventListView
        response = ApiTimelineEventListView.as_view()(
            self._auth_post(self._list_url(), {'title': '只有标题'}), project_id=self.project.pk)
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.data['success'])

    def test_detail_get(self):
        """详情 GET 返回事件数据"""
        from apps.timeline.views import ApiTimelineEventDetailView
        event = _create_event(self.project, title='事件甲', start_year=1)
        response = self._request('get', ApiTimelineEventDetailView,
                                 self._detail_url(event.id), pk=event.id)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['title'], '事件甲')

    def test_detail_get_not_found(self):
        """详情 GET 不存在的事件返回 404"""
        from apps.timeline.views import ApiTimelineEventDetailView
        response = self._request('get', ApiTimelineEventDetailView,
                                 self._detail_url(999999), pk=999999)
        self.assertEqual(response.status_code, 404)

    def test_detail_put(self):
        """详情 PUT 全量更新事件"""
        from apps.timeline.views import ApiTimelineEventDetailView
        event = _create_event(self.project, title='事件甲', start_year=1)
        payload = {
            'title': '事件乙', 'description': 'x', 'era_unit': '', 'start_year': 2,
            'start_month': 0, 'end_year': 2, 'end_month': 0, 'is_active': True,
        }
        response = self._request('put', ApiTimelineEventDetailView,
                                 self._detail_url(event.id), data=payload, pk=event.id)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['success'])

    def test_detail_put_invalid_returns_400(self):
        """详情 PUT 参数非法返回 400"""
        from apps.timeline.views import ApiTimelineEventDetailView
        event = _create_event(self.project, title='事件甲', start_year=1)
        response = self._request('put', ApiTimelineEventDetailView,
                                 self._detail_url(event.id), data={'title': ''}, pk=event.id)
        self.assertEqual(response.status_code, 400)

    def test_detail_patch(self):
        """详情 PATCH 局部更新事件"""
        from apps.timeline.views import ApiTimelineEventDetailView
        event = _create_event(self.project, title='事件甲', start_year=1)
        response = self._request('patch', ApiTimelineEventDetailView,
                                 self._detail_url(event.id), data={'title': '事件丙'}, pk=event.id)
        self.assertEqual(response.status_code, 200)
        event.refresh_from_db()
        self.assertEqual(event.title, '事件丙')

    def test_detail_patch_invalid_returns_400(self):
        """详情 PATCH 参数非法返回 400"""
        from apps.timeline.views import ApiTimelineEventDetailView
        event = _create_event(self.project, title='事件甲', start_year=1)
        response = self._request('patch', ApiTimelineEventDetailView,
                                 self._detail_url(event.id), data={'start_month': -1}, pk=event.id)
        self.assertEqual(response.status_code, 400)

    def test_detail_delete(self):
        """详情 DELETE 删除事件"""
        from apps.timeline.views import ApiTimelineEventDetailView
        event = _create_event(self.project, title='事件甲', start_year=1)
        with self.captureOnCommitCallbacks(execute=True):
            response = self._request('delete', ApiTimelineEventDetailView,
                                     self._detail_url(event.id), pk=event.id)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(TimelineEvent.objects.filter(id=event.id).exists())

    def _auth_post(self, url, data):
        request = self.factory.post(url, data=data, content_type='application/json')
        force_authenticate(request, user=self.user)
        return request


class TimelineSplitViewTest(_TimelineLLMTestCase):
    """时间线拆分接口测试"""

    def _post_split(self, data):
        from apps.timeline.views import ApiTimelineSplitView
        return self._post(
            ApiTimelineSplitView,
            f'/api/projects/{self.project.pk}/timeline/split/',
            data,
        )

    def test_split_event_into_two(self):
        """按拆分点把一个事件拆成两个，原事件被删除"""
        event = _create_event(self.project, title='长事件', start_year=1, end_year=5)
        response = self._post_split({
            'event_id': event.id, 'era_unit': '开元',
            'split_points': [{'year': 3, 'month': 6}],
        })

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['success'])
        self.assertEqual(len(response.data['events']), 2)
        self.assertFalse(TimelineEvent.objects.filter(id=event.id).exists())

    def test_split_invalid_points_returns_400(self):
        """拆分点为空时参数校验失败"""
        event = _create_event(self.project, title='长事件', start_year=1, end_year=5)
        response = self._post_split({'event_id': event.id, 'split_points': []})
        self.assertEqual(response.status_code, 400)

    def test_split_unknown_event_returns_404(self):
        """事件不存在时返回 404"""
        response = self._post_split({
            'event_id': 999999, 'split_points': [{'year': 2, 'month': 0}],
        })
        self.assertEqual(response.status_code, 404)


class TimelineGraphFilterTest(TestCase):
    """图谱接口的过滤与轨迹附加分支测试"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.view = ApiTimelineGraphView.as_view()

    def _get(self, params=''):
        request = self.factory.get(f'/api/projects/{self.project.pk}/timeline/graph/{params}')
        force_authenticate(request, user=self.user)
        return self.view(request, project_id=self.project.pk)

    def test_graph_year_window_filters(self):
        """start_year / end_year 过滤生效"""
        _create_event(self.project, title='早事件', start_year=1)
        _create_event(self.project, title='晚事件', start_year=10)

        response = self._get('?start_year=5&end_year=15')
        self.assertEqual(response.status_code, 200)
        titles = [e['title'] for e in response.data['data']['timeline']]
        self.assertEqual(titles, ['晚事件'])

    def test_graph_invalid_year_params_ignored(self):
        """非法年份参数被忽略（不抛异常）"""
        _create_event(self.project, title='事件甲', start_year=1)
        response = self._get('?start_year=abc&end_year=xyz')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data['data']['timeline']), 1)

    def test_graph_character_view_with_trajectory_chapters(self):
        """人物视图附加角色轨迹及其章节信息"""
        from apps.outline.models import Outline
        from apps.volume.tests.factory import make_volume
        from apps.chapter.models import ChapterList
        character = _create_character(self.project, name='林风')
        event = _create_event(self.project, title='林风入门', start_year=1)
        event.characters.add(character)

        outline = Outline.objects.create(project=self.project, version=1, content='大纲', is_locked=True)
        volume = make_volume(self.project, outline, version=1, volume_number=1, title='第一卷')
        chapter = ChapterList.objects.create(volume=volume, chapter_number=1, title='第一章')
        _create_trajectory(
            character, self.project, title='入门', order=1, start_time='第1年',
            chapter_ids=[chapter.id], details={'location': '青云城', 'power_level': '练气'},
        )

        response = self._get(f'?view=character&character_id={character.id}')
        self.assertEqual(response.status_code, 200)
        trajectories = response.data['data']['trajectories']
        self.assertEqual(len(trajectories), 1)
        self.assertEqual(trajectories[0]['chapters'][0]['title'], '第一章')
        self.assertEqual(trajectories[0]['location'], '青云城')


class TimelineGraphStatsLocationTest(TestCase):
    """图谱统计接口的地点统计分支测试"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user()
        self.project = _create_project(self.user)

    def test_stats_top_locations(self):
        """统计按地点聚合计数"""
        _create_event(self.project, title='事件甲', start_year=1, location='青云城')
        _create_event(self.project, title='事件乙', start_year=2, location='青云城')
        _create_event(self.project, title='事件丙', start_year=3, location='天玄宗')

        request = self.factory.get(f'/api/projects/{self.project.pk}/timeline/graph/stats/')
        force_authenticate(request, user=self.user)
        response = ApiTimelineGraphStatsView.as_view()(request, project_id=self.project.pk)

        self.assertEqual(response.status_code, 200)
        top = response.data['data']['top_locations']
        self.assertEqual(top[0], {'name': '青云城', 'count': 2})
