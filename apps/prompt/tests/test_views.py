"""API 视图测试：场景查询 / 任务管理 / 状态与结果 / 应用与停止"""
import json
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.cache import cache
from rest_framework.test import force_authenticate

from apps.project.models import ProjectList
from apps.prompt.models import (
    PromptOptimizationEvent,
    PromptOptimizationRound,
    PromptOptimizationRun,
    PromptTestSample,
)
from apps.prompt.tests.base import PromptOptimizationTestCase
from apps.prompt.services import PromptOptimizationService
from apps.prompt.views import (
    ApiPromptApplyView,
    ApiPromptResultView,
    ApiPromptRunListView,
    ApiPromptSceneDetailView,
    ApiPromptSceneListView,
    ApiPromptStartView,
    ApiPromptStatusView,
    ApiPromptStopView,
    ApiPromptStreamView,
    ApiPromptTestSampleDetailView,
    ApiPromptTestSampleListView,
    ApiPromptWorkspaceView,
)
from apps.prompt.models import PromptRevision


def _body(response):
    """DRF Response 直接读取已解析的数据（as_view() 调用不会触发模板渲染）"""
    return response.data


def _read_sse_events(response):
    """消费 StreamingHttpResponse，解析出全部 SSE 事件"""
    body = b''.join(response.streaming_content).decode('utf-8')
    return [
        json.loads(line[len('data: '):])
        for line in body.split('\n')
        if line.startswith('data: ')
    ]


class PromptSceneApiTest(PromptOptimizationTestCase):

    def setUp(self):
        super().setUp()
        cache.clear()

    def test_scene_list(self):
        request = self._auth_request('get')
        response = ApiPromptSceneListView.as_view()(request)
        self.assertEqual(response.status_code, 200)
        payload = _body(response)
        self.assertTrue(payload['success'])
        keys = [item['key'] for item in payload['scenes']]
        self.assertIn('chapter.content_generate', keys)

    def test_scene_detail(self):
        request = self._auth_request('get')
        response = ApiPromptSceneDetailView.as_view()(request, scene_key='chapter.content_generate')
        self.assertEqual(response.status_code, 200)
        payload = _body(response)
        self.assertTrue(payload['optimizable'])
        self.assertTrue(payload['original_system_prompt'])

    def test_scene_detail_unsupported(self):
        request = self._auth_request('get')
        response = ApiPromptSceneDetailView.as_view()(request, scene_key='nope')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(_body(response)['optimizable'])


class PromptRunApiTest(PromptOptimizationTestCase):

    def setUp(self):
        super().setUp()
        cache.clear()

    def _make_run(self, scene='chapter_content_generate'):
        return PromptOptimizationRun.objects.create(
            scene=scene, user=self.user, project=self.project,
            original_prompt_system='s', original_prompt_user='u',
        )

    def test_run_list_and_filter(self):
        self._make_run()
        self._make_run(scene='note_polish')

        request = self._auth_request('get')
        response = ApiPromptRunListView.as_view()(request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(_body(response)['runs']), 2)

        request = self.factory.get('/x/', {'scene': 'note_polish'})
        force_authenticate(request, user=self.user)
        response = ApiPromptRunListView.as_view()(request)
        runs = _body(response)['runs']
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]['scene'], 'note_polish')
        self.assertEqual(runs[0]['project_id'], self.project.pk)

    def test_run_list_visible_across_users(self):
        """优化记录不做用户隔离：其他用户的运行记录同样可见"""
        other = User.objects.create_user(username='prompt_opt_other', password='testpass123')
        other_project = ProjectList.objects.create(user=other, title='他人项目')
        PromptOptimizationRun.objects.create(
            scene='note_polish', user=other, project=other_project,
            original_prompt_system='s', original_prompt_user='u',
        )

        request = self._auth_request('get')
        response = ApiPromptRunListView.as_view()(request)
        self.assertEqual(response.status_code, 200)
        runs = _body(response)['runs']
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]['project_title'], '他人项目')

    def test_run_list_contains_duration_and_cost(self):
        run = self._make_run()
        run.input_tokens = 100
        run.output_tokens = 200
        run.estimated_cost = 0.123456
        run.save(update_fields=['input_tokens', 'output_tokens', 'estimated_cost'])

        request = self._auth_request('get')
        response = ApiPromptRunListView.as_view()(request)
        item = _body(response)['runs'][0]
        self.assertGreaterEqual(item['duration_seconds'], 0)
        self.assertEqual(item['token_usage']['total_tokens'], 300)
        self.assertEqual(item['token_usage']['estimated_cost'], 0.1235)


class PromptStartApiTest(PromptOptimizationTestCase):

    def setUp(self):
        super().setUp()
        cache.clear()

    def test_missing_scene(self):
        request = self._auth_request('post', {'project_id': self.project.pk})
        response = ApiPromptStartView.as_view()(request)
        self.assertEqual(response.status_code, 400)

    def test_missing_project_starts_without_project(self):
        """project_id 可选：缺省时以 project=None 启动（测试集已改为独立样例）"""
        request = self._auth_request('post', {'scene': 'chapter_content_generate'})
        response = ApiPromptStartView.as_view()(request)
        self.assertEqual(response.status_code, 200)
        run = PromptOptimizationRun.objects.get(pk=_body(response)['run_id'])
        self.assertIsNone(run.project_id)

    def test_project_not_found(self):
        other = User.objects.create_user(username='other_prompt_user', password='x')
        other_project = ProjectList.objects.create(user=other, title='他人项目')
        request = self._auth_request('post', {
            'scene': 'chapter_content_generate', 'project_id': other_project.pk,
        })
        response = ApiPromptStartView.as_view()(request)
        self.assertEqual(response.status_code, 404)

    def test_unsupported_scene(self):
        request = self._auth_request('post', {
            'scene': 'nope', 'project_id': self.project.pk,
        })
        response = ApiPromptStartView.as_view()(request)
        self.assertEqual(response.status_code, 400)

    def test_start_success(self):
        request = self._auth_request('post', {
            'scene': 'chapter_content_generate',
            'project_id': self.project.pk,
            'max_rounds': 2,
        })
        with patch('apps.prompt.views.enqueue_run') as enqueue:
            response = ApiPromptStartView.as_view()(request)
        self.assertEqual(response.status_code, 200)
        payload = _body(response)
        self.assertTrue(payload['success'])
        self.assertTrue(
            PromptOptimizationRun.objects.filter(pk=payload['run_id'], user=self.user).exists()
        )
        enqueue.assert_called_once_with(payload['run_id'])


class PromptRunDetailApiTest(PromptOptimizationTestCase):

    def setUp(self):
        super().setUp()
        cache.clear()
        self.run = PromptOptimizationRun.objects.create(
            scene='chapter_content_generate', user=self.user, project=self.project,
            original_prompt_system='s', original_prompt_user='u',
            best_round=1, best_score=8.0, status=PromptOptimizationRun.STATUS_COMPLETED,
        )
        self.round = PromptOptimizationRound.objects.create(
            run=self.run, round_number=1, prompt_system='sys', prompt_user='user',
            variant_strategy='baseline', score_total=8.0,
        )

    def test_status_success(self):
        request = self._auth_request('get')
        response = ApiPromptStatusView.as_view()(request, run_id=self.run.pk)
        self.assertEqual(response.status_code, 200)
        payload = _body(response)
        self.assertEqual(payload['score_trend'], [8.0])

    def test_status_not_found(self):
        request = self._auth_request('get')
        response = ApiPromptStatusView.as_view()(request, run_id=999999)
        self.assertEqual(response.status_code, 404)

    def test_status_exposes_step_events(self):
        PromptOptimizationEvent.objects.create(
            run=self.run, round_number=2, step=PromptOptimizationEvent.STEP_GENERATE,
            status=PromptOptimizationEvent.STATUS_DONE, message='生成 3 个候选',
            detail={'candidate_count': 3},
        )
        request = self._auth_request('get')
        response = ApiPromptStatusView.as_view()(request, run_id=self.run.pk)
        payload = _body(response)

        self.assertEqual(len(payload['events']), 1)
        self.assertEqual(payload['current_step']['step'], 'generate')
        self.assertEqual(payload['current_step']['step_label'], '生成候选')
        self.assertEqual(payload['current_step']['status_label'], '完成')
        self.assertEqual(payload['current_step']['message'], '生成 3 个候选')
        self.assertEqual(payload['current_step']['detail'], {'candidate_count': 3})

    def test_result_success(self):
        request = self._auth_request('get')
        response = ApiPromptResultView.as_view()(request, run_id=self.run.pk)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(_body(response)['best_system_prompt'], 'sys')

    def test_result_contains_token_usage(self):
        self.run.input_tokens = 120
        self.run.output_tokens = 380
        self.run.estimated_cost = 0.012345
        self.run.save(update_fields=['input_tokens', 'output_tokens', 'estimated_cost'])

        request = self._auth_request('get')
        response = ApiPromptResultView.as_view()(request, run_id=self.run.pk)
        usage = _body(response)['token_usage']
        self.assertEqual(usage['total_input_tokens'], 120)
        self.assertEqual(usage['total_output_tokens'], 380)
        self.assertEqual(usage['total_tokens'], 500)
        self.assertEqual(usage['estimated_cost'], 0.0123)

    def test_result_not_found(self):
        request = self._auth_request('get')
        response = ApiPromptResultView.as_view()(request, run_id=999999)
        self.assertEqual(response.status_code, 404)

    def test_other_user_run_accessible(self):
        """运行详情不做用户隔离：其他用户的运行记录可直接查看，不返回 404"""
        other = User.objects.create_user(username='prompt_opt_other', password='testpass123')
        other_run = PromptOptimizationRun.objects.create(
            scene='chapter_content_generate', user=other, project=None,
            original_prompt_system='s', original_prompt_user='u',
            best_round=1, best_score=7.5, status=PromptOptimizationRun.STATUS_COMPLETED,
        )
        PromptOptimizationRound.objects.create(
            run=other_run, round_number=1, prompt_system='他人 sys', prompt_user='他人 user',
            variant_strategy='baseline', score_total=7.5,
        )

        request = self._auth_request('get')
        response = ApiPromptStatusView.as_view()(request, run_id=other_run.pk)
        self.assertEqual(response.status_code, 200)

        request = self._auth_request('get')
        response = ApiPromptResultView.as_view()(request, run_id=other_run.pk)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(_body(response)['best_score'], 7.5)
        self.assertEqual(_body(response)['best_system_prompt'], '他人 sys')

    def test_apply_not_found(self):
        request = self._auth_request('post')
        response = ApiPromptApplyView.as_view()(request, run_id=999999)
        self.assertEqual(response.status_code, 404)

    def test_apply_default_best_round(self):
        request = self._auth_request('post')
        response = ApiPromptApplyView.as_view()(request, run_id=self.run.pk)
        self.assertEqual(response.status_code, 200)
        payload = _body(response)
        self.assertTrue(payload['success'])
        self.assertEqual(payload['template']['version'], 1)
        self.assertTrue(
            PromptRevision.objects.filter(key='chapter.content_generate').exists()
        )

    def test_apply_invalid_round_number(self):
        request = self._auth_request('post', {'round_number': 'abc'})
        response = ApiPromptApplyView.as_view()(request, run_id=self.run.pk)
        self.assertEqual(response.status_code, 400)

    def test_apply_missing_round(self):
        request = self._auth_request('post', {'round_number': 99})
        response = ApiPromptApplyView.as_view()(request, run_id=self.run.pk)
        self.assertEqual(response.status_code, 400)


class PromptStopApiTest(PromptOptimizationTestCase):

    def setUp(self):
        super().setUp()
        cache.clear()

    def _make_run(self, status):
        return PromptOptimizationRun.objects.create(
            scene='chapter_content_generate', user=self.user, project=self.project,
            original_prompt_system='s', original_prompt_user='u', status=status,
        )

    def test_stop_not_found(self):
        request = self._auth_request('post')
        response = ApiPromptStopView.as_view()(request, run_id=999999)
        self.assertEqual(response.status_code, 404)

    def test_stop_not_running(self):
        run = self._make_run(PromptOptimizationRun.STATUS_COMPLETED)
        request = self._auth_request('post')
        response = ApiPromptStopView.as_view()(request, run_id=run.pk)
        self.assertEqual(response.status_code, 400)

    def test_stop_success(self):
        run = self._make_run(PromptOptimizationRun.STATUS_RUNNING)
        request = self._auth_request('post')
        response = ApiPromptStopView.as_view()(request, run_id=run.pk)
        self.assertEqual(response.status_code, 200)
        run.refresh_from_db()
        self.assertEqual(run.status, PromptOptimizationRun.STATUS_STOPPED)
        self.assertEqual(run.stop_reason, '用户停止')


class PromptStreamApiTest(PromptOptimizationTestCase):
    """plan 8.1：SSE 进度推送"""

    def setUp(self):
        super().setUp()
        cache.clear()

    def _make_run(self, **kwargs):
        kwargs.setdefault('status', PromptOptimizationRun.STATUS_COMPLETED)
        return PromptOptimizationRun.objects.create(
            scene='chapter_content_generate', user=self.user, project=self.project,
            original_prompt_system='s', original_prompt_user='u',
            input_tokens=10, output_tokens=20, estimated_cost=0.5, **kwargs
        )

    def test_stream_completed_run_sends_status_then_complete(self):
        run = self._make_run(best_round=1, best_score=8.0)
        request = self._auth_request('get')
        response = ApiPromptStreamView.as_view()(request, run_id=run.pk)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response['Content-Type'].startswith('text/event-stream'))
        self.assertEqual(response['Cache-Control'], 'no-cache')

        events = _read_sse_events(response)
        self.assertEqual([evt['type'] for evt in events], ['status', 'complete'])
        self.assertEqual(events[0]['run_id'], run.pk)
        self.assertEqual(events[0]['token_usage']['estimated_cost'], 0.5)
        self.assertEqual(events[-1]['status'], PromptOptimizationRun.STATUS_COMPLETED)

    def test_stream_running_run_pushes_until_finished(self):
        run = self._make_run(status=PromptOptimizationRun.STATUS_RUNNING)

        def _fake_sleep(_seconds):
            """把「等待间隔」替换为一次状态流转，避免测试真的阻塞"""
            PromptOptimizationRun.objects.filter(pk=run.pk).update(
                status=PromptOptimizationRun.STATUS_COMPLETED, stop_reason='连续无提升',
            )

        request = self._auth_request('get')
        with patch('apps.prompt.views.time.sleep', side_effect=_fake_sleep) as sleep:
            response = ApiPromptStreamView.as_view()(request, run_id=run.pk)
            events = _read_sse_events(response)

        sleep.assert_called_once()
        self.assertEqual([evt['type'] for evt in events], ['status', 'status', 'complete'])
        self.assertEqual(events[0]['status'], PromptOptimizationRun.STATUS_RUNNING)
        self.assertEqual(events[-1]['stop_reason'], '连续无提升')

    def test_stream_aborts_when_no_progress(self):
        run = self._make_run(status=PromptOptimizationRun.STATUS_RUNNING)
        request = self._auth_request('get')
        with patch('apps.prompt.views.time.sleep'), \
                patch('apps.prompt.views.STREAM_MAX_IDLE', 2):
            response = ApiPromptStreamView.as_view()(request, run_id=run.pk)
            events = _read_sse_events(response)

        self.assertEqual([evt['type'] for evt in events], ['status', 'status', 'status', 'error'])
        self.assertIn('连接超时', events[-1]['message'])

    def test_stream_status_carries_step_events(self):
        run = self._make_run(status=PromptOptimizationRun.STATUS_RUNNING)
        PromptOptimizationEvent.objects.create(
            run=run, round_number=2, step=PromptOptimizationEvent.STEP_JUDGE,
            status=PromptOptimizationEvent.STATUS_DONE, message='评委选中「细节增强」',
        )

        def _fake_sleep(_seconds):
            PromptOptimizationRun.objects.filter(pk=run.pk).update(
                status=PromptOptimizationRun.STATUS_COMPLETED,
            )

        request = self._auth_request('get')
        with patch('apps.prompt.views.time.sleep', side_effect=_fake_sleep):
            response = ApiPromptStreamView.as_view()(request, run_id=run.pk)
            events = _read_sse_events(response)

        self.assertEqual(events[0]['current_step']['step_label'], '评委选优')
        self.assertEqual(events[0]['current_step']['message'], '评委选中「细节增强」')
        self.assertEqual(len(events[0]['events']), 1)

    def test_stream_step_event_defers_idle_abort(self):
        """轮内步骤事件推进时重置停滞计数，不触发连接超时"""
        run = self._make_run(status=PromptOptimizationRun.STATUS_RUNNING)
        state = {'calls': 0}

        def _fake_sleep(_seconds):
            state['calls'] += 1
            if state['calls'] == 1:
                PromptOptimizationEvent.objects.create(
                    run=run, round_number=2, step=PromptOptimizationEvent.STEP_EVALUATE,
                    status=PromptOptimizationEvent.STATUS_STARTED, message='评估中',
                )
            else:
                PromptOptimizationRun.objects.filter(pk=run.pk).update(
                    status=PromptOptimizationRun.STATUS_COMPLETED,
                )

        request = self._auth_request('get')
        with patch('apps.prompt.views.time.sleep', side_effect=_fake_sleep), \
                patch('apps.prompt.views.STREAM_MAX_IDLE', 2):
            response = ApiPromptStreamView.as_view()(request, run_id=run.pk)
            events = _read_sse_events(response)

        self.assertEqual(
            [evt['type'] for evt in events], ['status', 'status', 'status', 'complete'],
        )
        self.assertIsNone(events[0]['current_step'])
        self.assertEqual(events[1]['current_step']['message'], '评估中')

    def test_stream_not_found(self):
        request = self._auth_request('get')
        response = ApiPromptStreamView.as_view()(request, run_id=999999)

        self.assertEqual(response.status_code, 200)
        events = _read_sse_events(response)
        self.assertEqual(events[0]['type'], 'error')
        self.assertEqual(events[0]['message'], '任务不存在')

    def test_stream_error_when_run_vanishes(self):
        """首轮推送后运行记录被删除：下一轮返回「任务不存在」并结束"""
        run = self._make_run(status=PromptOptimizationRun.STATUS_RUNNING)

        def _fake_sleep(_seconds):
            PromptOptimizationRun.objects.filter(pk=run.pk).delete()

        request = self._auth_request('get')
        with patch('apps.prompt.views.time.sleep', side_effect=_fake_sleep):
            response = ApiPromptStreamView.as_view()(request, run_id=run.pk)
            events = _read_sse_events(response)

        self.assertEqual([evt['type'] for evt in events], ['status', 'error'])
        self.assertEqual(events[-1]['message'], '任务不存在')

    def test_stream_aborts_on_elapsed_timeout(self):
        """累计耗时超过 STREAM_TIMEOUT 时主动断开"""
        run = self._make_run(status=PromptOptimizationRun.STATUS_RUNNING)
        request = self._auth_request('get')
        with patch('apps.prompt.views.time.sleep') as sleep, \
                patch('apps.prompt.views.STREAM_TIMEOUT', 2):
            response = ApiPromptStreamView.as_view()(request, run_id=run.pk)
            events = _read_sse_events(response)

        sleep.assert_not_called()
        self.assertEqual([evt['type'] for evt in events], ['status', 'error'])
        self.assertIn('连接超时', events[-1]['message'])


class PromptWorkspaceApiTest(PromptOptimizationTestCase):
    """GET /api/prompt/workspace/：列表 + 优化统计聚合"""

    def setUp(self):
        super().setUp()
        cache.clear()

    def test_workspace_merges_optimization_stats(self):
        PromptOptimizationRun.objects.create(
            scene='chapter_content_generate', user=self.user, project=self.project,
            original_prompt_system='s', original_prompt_user='u',
            status=PromptOptimizationRun.STATUS_COMPLETED, best_score=8.6,
        )

        request = self._auth_request('get')
        response = ApiPromptWorkspaceView.as_view()(request)
        self.assertEqual(response.status_code, 200)

        prompts = {p['key']: p for p in _body(response)['prompts']}
        self.assertIn('chapter.content_generate', prompts)
        stat = prompts['chapter.content_generate']
        self.assertEqual(stat['optimization_count'], 1)
        self.assertEqual(stat['best_score'], 8.6)
        self.assertIsNotNone(stat['last_optimization'])

    def test_workspace_supports_keyword_filter(self):
        request = self.factory.get('/x/', {'keyword': 'note'})
        force_authenticate(request, user=self.user)
        response = ApiPromptWorkspaceView.as_view()(request)

        keys = [p['key'] for p in _body(response)['prompts']]
        self.assertTrue(keys)
        self.assertTrue(all('note' in k for k in keys))

    def test_workspace_degrades_when_stats_fail(self):
        """优化统计查询异常时降级为空统计，不阻断列表展示"""
        request = self._auth_request('get')
        with patch.object(PromptOptimizationService, 'get_optimization_stats',
                          side_effect=RuntimeError('boom')):
            response = ApiPromptWorkspaceView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        prompts = _body(response)['prompts']
        self.assertTrue(prompts)
        self.assertEqual(prompts[0]['optimization_count'], 0)
        self.assertIsNone(prompts[0]['best_score'])


class PromptTestSampleApiTest(PromptOptimizationTestCase):
    """测试样例 CRUD：/api/prompt/{key}/test-samples/ 与 /api/prompt/test-samples/{id}/"""

    KEY = 'note.polish'

    def setUp(self):
        super().setUp()
        cache.clear()

    def _make_sample(self, label='样例'):
        return PromptTestSample.objects.create(
            key=self.KEY, label=label, input_variables={'content': '正文'},
        )

    def _request(self, method, data=None):
        if method == 'get':
            request = self._auth_request('get')
        else:
            request = getattr(self.factory, method)(
                '/x/', data=data or {}, content_type='application/json',
            )
            force_authenticate(request, user=self.user)
        return request

    def test_list_samples(self):
        self._make_sample('样例A')
        expected = PromptTestSample.objects.filter(key=self.KEY).count()
        response = ApiPromptTestSampleListView.as_view()(self._request('get'), key=self.KEY)

        self.assertEqual(response.status_code, 200)
        samples = _body(response)['samples']
        self.assertEqual(len(samples), expected)
        self.assertIn('样例A', [s['label'] for s in samples])

    def test_list_unknown_key(self):
        response = ApiPromptTestSampleListView.as_view()(self._request('get'), key='nope.polish')
        self.assertEqual(response.status_code, 404)

    def test_create_sample(self):
        before = PromptTestSample.objects.filter(key=self.KEY).count()
        request = self._request('post', {'label': '样例B', 'input_variables': {'content': 'y'}})
        response = ApiPromptTestSampleListView.as_view()(request, key=self.KEY)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(_body(response)['sample']['label'], '样例B')
        self.assertEqual(PromptTestSample.objects.filter(key=self.KEY).count(), before + 1)

    def test_create_sample_invalid(self):
        request = self._request('post', {'input_variables': {}})
        response = ApiPromptTestSampleListView.as_view()(request, key=self.KEY)
        self.assertEqual(response.status_code, 400)

    def test_update_sample(self):
        sample = self._make_sample('旧标签')
        request = self._request('put', {'label': '新标签'})
        response = ApiPromptTestSampleDetailView.as_view()(request, sample_id=sample.pk)

        self.assertEqual(response.status_code, 200)
        sample.refresh_from_db()
        self.assertEqual(sample.label, '新标签')

    def test_update_sample_invalid(self):
        sample = self._make_sample()
        request = self._request('put', {'label': 'x' * 300})
        response = ApiPromptTestSampleDetailView.as_view()(request, sample_id=sample.pk)
        self.assertEqual(response.status_code, 400)

    def test_update_sample_not_found(self):
        request = self._request('put', {'label': '新标签'})
        response = ApiPromptTestSampleDetailView.as_view()(request, sample_id=999999)
        self.assertEqual(response.status_code, 404)

    def test_delete_sample(self):
        sample = self._make_sample('待删除')
        response = ApiPromptTestSampleDetailView.as_view()(
            self._request('delete'), sample_id=sample.pk,
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(PromptTestSample.objects.filter(pk=sample.pk).exists())

    def test_delete_sample_not_found(self):
        response = ApiPromptTestSampleDetailView.as_view()(
            self._request('delete'), sample_id=999999,
        )
        self.assertEqual(response.status_code, 404)

    def test_toggle_sample(self):
        sample = self._make_sample('开关')
        request = self._request('patch', {'is_active': False})
        response = ApiPromptTestSampleDetailView.as_view()(request, sample_id=sample.pk)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(_body(response)['is_active'])
        sample.refresh_from_db()
        self.assertFalse(sample.is_active)

    def test_toggle_sample_missing_flag(self):
        sample = self._make_sample('开关')
        response = ApiPromptTestSampleDetailView.as_view()(
            self._request('patch'), sample_id=sample.pk,
        )
        self.assertEqual(response.status_code, 400)

    def test_toggle_sample_not_found(self):
        request = self._request('patch', {'is_active': True})
        response = ApiPromptTestSampleDetailView.as_view()(request, sample_id=999999)
        self.assertEqual(response.status_code, 404)