"""
generation 应用测试

覆盖跨 app 共用的「生成任务」基础设施：
- `GenerationTask` / `GenerationTaskEvent`：字段默认值、`__str__`、C10 唯一约束
- `GenerationTaskService`：创建 / 提交 / 查询 / 进度 / 终态 / 僵死回收
- `apps/generation/views.py`：任务列表 / 状态 / 停止 / 重新发起
- `apps/generation/tasks.py`：Beat 回收任务 + Celery 撤销
- `apps/chapter/tasks.py`：章节 Celery 任务体转发

运行命令:
    docker compose exec django python manage.py test apps.generation --keepdb
    docker compose exec django python manage.py test apps.generation.GenerationTaskServiceTest --keepdb
"""
import json
import time
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIRequestFactory, force_authenticate

from apps.generation.models import GenerationTask, GenerationTaskEvent
from apps.generation.services import GenerationTaskService
from apps.generation.tasks import (
    STALE_TASK_SECONDS, reap_stale_generation_tasks, revoke_stale_celery_tasks,
)
from apps.generation.views import (
    ApiGenerationTaskListView, ApiGenerationTaskStatusView,
    ApiGenerationTaskStopView, ApiGenerationTaskRestartView,
)
from apps.project.models import ProjectList
from apps.volume.models import Volume


def _create_user(username='gen_user', password='pass12345'):
    return User.objects.create_user(username=username, password=password)


def _create_project(user, title='任务测试项目'):
    return ProjectList.objects.create(user=user, title=title, genre='xuanhuan')


def _create_volume(project, volume_number=1, version=1):
    from apps.outline.models import Outline
    from apps.volume.tests.factory import make_volume
    outline = Outline.objects.create(project=project, version=version, content='大纲')
    return make_volume(project, outline, version=version, volume_number=volume_number, title=f'第{volume_number}卷', content='卷内容')


class GenerationTaskModelTest(TestCase):
    """模型字段默认值 / 展示 / 唯一约束"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.volume = _create_volume(self.project)

    def test_defaults(self):
        task = GenerationTask.objects.create(
            project=self.project, user=self.user,
            task_kind=GenerationTask.KIND_CHAPTER_SUMMARY, volume=self.volume,
        )
        self.assertEqual(task.status, GenerationTask.STATUS_RUNNING)
        self.assertEqual(task.scope, {})
        self.assertEqual(task.progress, {})
        self.assertEqual(task.depends_on, [])
        self.assertEqual(task.result, {})
        self.assertEqual(task.error, '')
        self.assertEqual(task.stop_reason, '')
        self.assertEqual(task.celery_task_id, '')
        self.assertEqual(task.created_by, GenerationTask.CREATED_BY_HUMAN)
        self.assertIsNotNone(task.created_at)
        self.assertIsNone(task.completed_at)
        self.assertIsNone(task.heartbeat_at)

    def test_str(self):
        task = GenerationTask.objects.create(
            project=self.project, user=self.user,
            task_kind=GenerationTask.KIND_CHAPTER_CONTENT, volume=self.volume,
        )
        self.assertIn(f'Task#{task.pk}', str(task))
        self.assertIn(GenerationTask.KIND_CHAPTER_CONTENT, str(task))

    def test_event_str(self):
        task = GenerationTask.objects.create(
            project=self.project, user=self.user,
            task_kind=GenerationTask.KIND_CHAPTER_SUMMARY, volume=self.volume,
        )
        event = GenerationTaskEvent.objects.create(
            task=task, step=GenerationTaskEvent.STEP_PREPARE,
            status=GenerationTaskEvent.STATUS_STARTED,
        )
        self.assertIn(f'Task#{task.pk}', str(event))
        self.assertIn('prepare', str(event))

    def test_volume_can_be_null(self):
        """卷大纲类任务可能还没落到具体卷"""
        task = GenerationTask.objects.create(
            project=self.project, user=self.user,
            task_kind=GenerationTask.KIND_VOLUME_PLAN,
        )
        self.assertIsNone(task.volume)

    def test_c10_unique_running_per_volume_kind(self):
        """C10：同卷 + 同类型同时只允许一个 running"""
        GenerationTask.objects.create(
            project=self.project, user=self.user,
            task_kind=GenerationTask.KIND_CHAPTER_SUMMARY, volume=self.volume,
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                GenerationTask.objects.create(
                    project=self.project, user=self.user,
                    task_kind=GenerationTask.KIND_CHAPTER_SUMMARY,
                    volume=self.volume,
                )

    def test_same_volume_different_kind_allowed(self):
        GenerationTask.objects.create(
            project=self.project, user=self.user,
            task_kind=GenerationTask.KIND_CHAPTER_SUMMARY, volume=self.volume,
        )
        GenerationTask.objects.create(
            project=self.project, user=self.user,
            task_kind=GenerationTask.KIND_CHAPTER_CONTENT, volume=self.volume,
        )
        self.assertEqual(GenerationTask.objects.count(), 2)

    def test_finished_task_does_not_block_new_running(self):
        GenerationTask.objects.create(
            project=self.project, user=self.user,
            task_kind=GenerationTask.KIND_CHAPTER_SUMMARY, volume=self.volume,
            status=GenerationTask.STATUS_COMPLETED,
        )
        GenerationTask.objects.create(
            project=self.project, user=self.user,
            task_kind=GenerationTask.KIND_CHAPTER_SUMMARY, volume=self.volume,
        )
        self.assertEqual(GenerationTask.objects.count(), 2)

    def test_events_ordering(self):
        task = GenerationTask.objects.create(
            project=self.project, user=self.user,
            task_kind=GenerationTask.KIND_CHAPTER_SUMMARY, volume=self.volume,
        )
        for step in (GenerationTaskEvent.STEP_PREPARE, GenerationTaskEvent.STEP_ACT):
            GenerationTaskEvent.objects.create(
                task=task, step=step, status=GenerationTaskEvent.STATUS_STARTED,
            )
        self.assertEqual(
            [e.step for e in task.events.all()],
            [GenerationTaskEvent.STEP_PREPARE, GenerationTaskEvent.STEP_ACT],
        )


class GenerationTaskServiceTest(TestCase):
    """服务层：创建 / 提交 / 查询 / 进度 / 终态"""

    def setUp(self):
        self.user = _create_user()
        self.other_user = _create_user(username='gen_other')
        self.project = _create_project(self.user)
        self.volume = _create_volume(self.project)

    def _create_task(self, **kwargs):
        defaults = dict(
            user=self.user, project=self.project,
            task_kind=GenerationTask.KIND_CHAPTER_SUMMARY, volume=self.volume,
        )
        defaults.update(kwargs)
        return GenerationTaskService.create_task(**defaults)

    # ---------- 创建 ----------

    def test_create_task_sets_scope_volume_id(self):
        task = self._create_task(scope={'outline_version_id': 3})
        self.assertEqual(task.scope['volume_id'], self.volume.pk)
        self.assertEqual(task.scope['outline_version_id'], 3)
        self.assertEqual(task.status, GenerationTask.STATUS_RUNNING)

    def test_create_task_without_volume(self):
        task = self._create_task(
            volume=None, task_kind=GenerationTask.KIND_VOLUME_PLAN,
        )
        self.assertIsNone(task.volume)
        self.assertEqual(task.scope, {})

    def test_create_task_persists_trace_id(self):
        """`trace_id` 必须落库：Celery worker 侧无 HTTP 上下文，只能靠任务带走"""
        task = self._create_task(trace_id='trace-abcdef12')
        self.assertEqual(task.trace_id, 'trace-abcdef12')
        self.assertEqual(GenerationTask.objects.get(pk=task.pk).trace_id, 'trace-abcdef12')

    def test_create_task_trace_id_defaults_blank_and_truncated(self):
        self.assertEqual(self._create_task().trace_id, '')

        # 换一个卷 / 类型，避免撞「同卷同类型只允许一个 running」约束
        truncated = self._create_task(volume=None, task_kind=GenerationTask.KIND_VOLUME_PLAN, trace_id='t' * 50)
        self.assertEqual(truncated.trace_id, 't' * 36)

    def test_create_task_rejects_duplicate_running(self):
        self._create_task()
        with self.assertRaises(ValueError) as ctx:
            self._create_task()
        self.assertIn('已有任务在运行中', str(ctx.exception))

    def test_create_task_integrity_error_falls_back(self):
        """并发提交同时通过前置查询 → 由 DB 约束兜住并转成可读错误"""
        self._create_task()
        with patch.object(
            GenerationTaskService, 'find_running_task', return_value=None,
        ):
            with self.assertRaises(ValueError) as ctx:
                self._create_task()
        self.assertIn('已有任务在运行中', str(ctx.exception))

    def test_create_task_auto_created_by(self):
        task = self._create_task(created_by=GenerationTask.CREATED_BY_AUTO)
        self.assertEqual(task.created_by, GenerationTask.CREATED_BY_AUTO)

    def test_create_task_with_depends_on(self):
        task = self._create_task(depends_on=[1, 2])
        self.assertEqual(task.depends_on, [1, 2])

    # ---------- 查询 ----------

    def test_find_running_task(self):
        task = self._create_task()
        found = GenerationTaskService.find_running_task(
            self.volume, GenerationTask.KIND_CHAPTER_SUMMARY,
        )
        self.assertEqual(found.pk, task.pk)
        self.assertIsNone(GenerationTaskService.find_running_task(
            self.volume, GenerationTask.KIND_CHAPTER_CONTENT,
        ))
        self.assertIsNone(GenerationTaskService.find_running_task(
            None, GenerationTask.KIND_CHAPTER_SUMMARY,
        ))

    def test_has_running_task(self):
        self.assertFalse(GenerationTaskService.has_running_task(self.volume))
        self.assertFalse(GenerationTaskService.has_running_task(None))
        task = self._create_task()
        self.assertTrue(GenerationTaskService.has_running_task(self.volume))
        GenerationTaskService.mark_completed(task)
        self.assertFalse(GenerationTaskService.has_running_task(self.volume))

    def test_get_task_scoped_by_user(self):
        task = self._create_task()
        self.assertEqual(GenerationTaskService.get_task(self.user, task.pk).pk, task.pk)
        self.assertIsNone(GenerationTaskService.get_task(self.other_user, task.pk))
        self.assertIsNone(GenerationTaskService.get_task(self.user, 999999))

    def test_is_running(self):
        self.assertFalse(GenerationTaskService.is_running(None))
        task = self._create_task()
        self.assertTrue(GenerationTaskService.is_running(task))
        GenerationTaskService.stop_task(task)
        self.assertFalse(GenerationTaskService.is_running(task))

    # ---------- 进度与事件 ----------

    def test_record_event_truncates_message_and_refreshes_heartbeat(self):
        task = self._create_task()
        event = GenerationTaskService.record_event(
            task.pk, GenerationTaskEvent.STEP_ACT,
            GenerationTaskEvent.STATUS_STARTED, 'x' * 500, detail={'act_number': 1},
        )
        self.assertEqual(len(event.message), 200)
        self.assertEqual(event.detail, {'act_number': 1})
        task.refresh_from_db()
        self.assertIsNotNone(task.heartbeat_at)

    def test_update_progress_merges(self):
        task = self._create_task()
        GenerationTaskService.update_progress(task, done_acts=1, total_acts=4)
        progress = GenerationTaskService.update_progress(task, current_act=2)
        self.assertEqual(progress, {
            'done_acts': 1, 'total_acts': 4, 'current_act': 2,
        })
        task.refresh_from_db()
        self.assertEqual(task.progress['done_acts'], 1)

    def test_get_task_status_snapshot(self):
        task = self._create_task(scope={'volume_id': self.volume.pk})
        GenerationTaskService.update_progress(task, done_acts=1)
        GenerationTaskService.record_event(
            task.pk, GenerationTaskEvent.STEP_ACT,
            GenerationTaskEvent.STATUS_STARTED, '第一幕',
        )

        snapshot = GenerationTaskService.get_task_status(task)
        self.assertEqual(snapshot['task_id'], task.pk)
        self.assertEqual(snapshot['task_kind'], GenerationTask.KIND_CHAPTER_SUMMARY)
        self.assertEqual(snapshot['status'], GenerationTask.STATUS_RUNNING)
        self.assertEqual(snapshot['progress']['done_acts'], 1)
        self.assertEqual(snapshot['current_step']['message'], '第一幕')
        self.assertEqual(len(snapshot['events']), 1)
        self.assertEqual(snapshot['result'], {})
        self.assertIsNone(snapshot['completed_at'])
        self.assertGreaterEqual(snapshot['duration_seconds'], 0)

    def test_get_task_status_events_capped_and_chronological(self):
        """状态快照只回最近 10 条事件，且按时间正序（前端直接追加展示）"""
        task = self._create_task()
        for i in range(15):
            GenerationTaskService.record_event(
                task.pk, GenerationTaskEvent.STEP_ACT,
                GenerationTaskEvent.STATUS_STARTED, f'第{i}条',
            )
        snapshot = GenerationTaskService.get_task_status(task)
        self.assertEqual(len(snapshot['events']), 10)
        self.assertEqual(snapshot['events'][0]['message'], '第5条')
        self.assertEqual(snapshot['events'][-1]['message'], '第14条')

    def test_get_task_status_without_created_at_duration_zero(self):
        task = self._create_task()
        with patch.object(GenerationTask, 'created_at', None):
            self.assertEqual(
                GenerationTaskService.get_task_status(task)['duration_seconds'], 0,
            )

    def test_serialize_event_null_created_at(self):
        """事件时间序列化对空值容错"""
        from apps.generation.services import _iso_datetime
        self.assertIsNone(_iso_datetime(None))

    # ---------- 终态 ----------

    def test_mark_completed(self):
        task = self._create_task()
        updated = GenerationTaskService.mark_completed(
            task, result={'generated_chapters': 3}, message='完成',
        )
        self.assertEqual(updated, 1)
        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_COMPLETED)
        self.assertEqual(task.result, {'generated_chapters': 3})
        self.assertIsNotNone(task.completed_at)
        self.assertEqual(
            task.events.last().step, GenerationTaskEvent.STEP_FINISH,
        )

    def test_mark_completed_without_message_writes_no_event(self):
        task = self._create_task()
        GenerationTaskService.mark_completed(task)
        self.assertFalse(task.events.exists())

    def test_mark_completed_does_not_override_stopped(self):
        """已被用户停止的任务不再被任务体写成 completed"""
        task = self._create_task()
        GenerationTaskService.stop_task(task)
        self.assertEqual(GenerationTaskService.mark_completed(task), 0)
        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_STOPPED)

    def test_mark_failed(self):
        task = self._create_task()
        updated = GenerationTaskService.mark_failed(
            task, '幕生成失败', stop_reason='幕生成失败',
        )
        self.assertEqual(updated, 1)
        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_FAILED)
        self.assertEqual(task.error, '幕生成失败')
        self.assertEqual(task.stop_reason, '幕生成失败')
        self.assertEqual(
            task.events.last().status, GenerationTaskEvent.STATUS_FAILED,
        )

    def test_mark_failed_does_not_override_completed(self):
        task = self._create_task()
        GenerationTaskService.mark_completed(task)
        self.assertEqual(GenerationTaskService.mark_failed(task, '晚到的失败'), 0)
        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_COMPLETED)

    def test_stop_task(self):
        task = self._create_task()
        self.assertTrue(GenerationTaskService.stop_task(task, reason='用户停止'))
        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_STOPPED)
        self.assertEqual(task.stop_reason, '用户停止')
        self.assertIsNotNone(task.completed_at)

    def test_stop_task_twice_returns_false(self):
        """已终止的任务再次停止不再生效（`stop_task` 直接读对象上的 status）"""
        task = self._create_task()
        GenerationTaskService.stop_task(task)
        task.refresh_from_db()
        self.assertFalse(GenerationTaskService.stop_task(task))

    # ---------- Celery 提交 ----------

    def test_enqueue_dispatches_by_kind(self):
        """提交时按 task_kind 懒加载对应 Celery 任务"""
        from apps.chapter import tasks as chapter_tasks
        task = self._create_task()
        async_result = MagicMock(id='celery-abc')
        with patch.object(
            chapter_tasks.run_chapter_summary_task, 'delay', return_value=async_result,
        ) as mock_delay:
            result = GenerationTaskService.enqueue(task)

        mock_delay.assert_called_once_with(task.pk)
        self.assertIs(result, async_result)
        task.refresh_from_db()
        self.assertEqual(task.celery_task_id, 'celery-abc')

    def test_enqueue_unknown_kind_marks_failed(self):
        task = GenerationTask.objects.create(
            project=self.project, user=self.user,
            task_kind=GenerationTask.KIND_VOLUME_PLAN, volume=self.volume,
        )
        self.assertIsNone(GenerationTaskService.enqueue(task))
        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_FAILED)
        self.assertIn('未实现的任务类型', task.error)

    def test_enqueue_broker_failure_marks_failed(self):
        """队列不可用时不能把任务留在 running，否则前端一直等待"""
        from apps.chapter import tasks as chapter_tasks
        task = self._create_task()
        with patch.object(
            chapter_tasks.run_chapter_summary_task, 'delay',
            side_effect=RuntimeError('broker down'),
        ):
            self.assertIsNone(GenerationTaskService.enqueue(task))

        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_FAILED)
        self.assertEqual(task.error, '任务队列不可用')

    # ---------- 僵死回收 ----------

    def test_reap_stale_tasks_marks_dead_by_created_at(self):
        """无任何事件时以创建时间为心跳"""
        task = self._create_task()
        GenerationTask.objects.filter(pk=task.pk).update(
            created_at=timezone.now() - timedelta(seconds=1000),
        )
        result = GenerationTaskService.reap_stale_tasks(460)

        self.assertEqual(result['reaped'], 1)
        self.assertEqual(result['task_ids'], [task.pk])
        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_FAILED)
        self.assertIn('Worker 中断', task.stop_reason)

    def test_reap_stale_tasks_keeps_fresh_task(self):
        task = self._create_task()
        GenerationTaskService.record_event(
            task.pk, GenerationTaskEvent.STEP_ACT,
            GenerationTaskEvent.STATUS_STARTED, '还在跑',
        )
        result = GenerationTaskService.reap_stale_tasks(460)

        self.assertEqual(result, {'reaped': 0, 'task_ids': []})
        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_RUNNING)

    def test_reap_stale_tasks_uses_latest_event_as_heartbeat(self):
        """旧事件不影响判活：只要最新事件是新的就视为存活"""
        task = self._create_task()
        GenerationTask.objects.filter(pk=task.pk).update(
            created_at=timezone.now() - timedelta(seconds=5000),
        )
        GenerationTaskService.record_event(
            task.pk, GenerationTaskEvent.STEP_ACT,
            GenerationTaskEvent.STATUS_STARTED, '刚开始的一幕',
        )
        self.assertEqual(GenerationTaskService.reap_stale_tasks(460)['reaped'], 0)

    def test_reap_stale_tasks_filters_by_kind(self):
        task = self._create_task()
        GenerationTask.objects.filter(pk=task.pk).update(
            created_at=timezone.now() - timedelta(seconds=1000),
        )
        result = GenerationTaskService.reap_stale_tasks(
            460, task_kinds=[GenerationTask.KIND_CHAPTER_CONTENT],
        )
        self.assertEqual(result['reaped'], 0)
        task.refresh_from_db()
        self.assertEqual(task.status, GenerationTask.STATUS_RUNNING)

    def test_reap_stale_tasks_ignores_finished(self):
        task = self._create_task()
        GenerationTaskService.mark_completed(task)
        GenerationTask.objects.filter(pk=task.pk).update(
            created_at=timezone.now() - timedelta(seconds=5000),
        )
        self.assertEqual(GenerationTaskService.reap_stale_tasks(460)['reaped'], 0)


class GenerationTaskViewTest(TestCase):
    """任务列表 / 状态 / 停止 / 重新发起"""

    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.volume = _create_volume(self.project)
        self.other_project = _create_project(self.user, title='另一个项目')

        self.task = GenerationTaskService.create_task(
            user=self.user, project=self.project,
            task_kind=GenerationTask.KIND_CHAPTER_SUMMARY, volume=self.volume,
        )

    def _get(self, view, query=None, **url_kwargs):
        request = self.factory.get('/x/', query or {})
        force_authenticate(request, user=self.user)
        url_kwargs.setdefault('project_id', self.project.pk)
        return view.as_view()(request, **url_kwargs)

    def _post(self, view, **url_kwargs):
        request = self.factory.post('/x/', {}, content_type='application/json')
        force_authenticate(request, user=self.user)
        url_kwargs.setdefault('project_id', self.project.pk)
        return view.as_view()(request, **url_kwargs)

    def test_list_returns_running_by_default(self):
        resp = self._get(ApiGenerationTaskListView)
        data = json.loads(resp.content)
        self.assertTrue(data['success'])
        self.assertEqual(len(data['tasks']), 1)
        self.assertEqual(data['tasks'][0]['task_id'], self.task.pk)

    def test_list_excludes_finished_by_default(self):
        GenerationTaskService.mark_completed(self.task)
        data = json.loads(self._get(ApiGenerationTaskListView).content)
        self.assertEqual(data['tasks'], [])

    def test_list_explicit_status_filter(self):
        GenerationTaskService.mark_completed(self.task)
        data = json.loads(self._get(
            ApiGenerationTaskListView, {'status': GenerationTask.STATUS_COMPLETED},
        ).content)
        self.assertEqual(len(data['tasks']), 1)

    def test_list_unfinished_includes_failed_and_stopped(self):
        """未完成口径：running / failed / stopped 都回（供前端恢复「继续补全」入口）"""
        GenerationTaskService.mark_failed(self.task, '幕生成失败')
        stopped = GenerationTask.objects.create(
            project=self.project, user=self.user,
            task_kind=GenerationTask.KIND_CHAPTER_CONTENT, volume=self.volume,
            status=GenerationTask.STATUS_STOPPED,
        )
        completed = GenerationTask.objects.create(
            project=self.project, user=self.user,
            task_kind=GenerationTask.KIND_VOLUME_PLAN, volume=None,
            status=GenerationTask.STATUS_COMPLETED,
        )

        data = json.loads(self._get(
            ApiGenerationTaskListView, {'status': 'unfinished'},
        ).content)

        ids = {t['task_id'] for t in data['tasks']}
        self.assertEqual(ids, {self.task.pk, stopped.pk})
        self.assertNotIn(completed.pk, ids)

    def test_list_filter_by_volume_and_kind(self):
        data = json.loads(self._get(
            ApiGenerationTaskListView,
            {'volume_id': self.volume.pk, 'task_kind': GenerationTask.KIND_CHAPTER_SUMMARY},
        ).content)
        self.assertEqual(len(data['tasks']), 1)

        data = json.loads(self._get(
            ApiGenerationTaskListView, {'volume_id': 999999},
        ).content)
        self.assertEqual(data['tasks'], [])

    def test_list_scoped_to_project(self):
        data = json.loads(self._get(
            ApiGenerationTaskListView, project_id=self.other_project.pk,
        ).content)
        self.assertEqual(data['tasks'], [])

    def test_list_unknown_project_returns_404(self):
        resp = self._get(ApiGenerationTaskListView, project_id=999999)
        self.assertEqual(resp.status_code, 404)

    def test_status_snapshot(self):
        data = json.loads(self._get(
            ApiGenerationTaskStatusView, task_id=self.task.pk,
        ).content)
        self.assertTrue(data['success'])
        self.assertEqual(data['task_id'], self.task.pk)
        self.assertEqual(data['status'], GenerationTask.STATUS_RUNNING)

    def test_status_missing_task_returns_404(self):
        resp = self._get(ApiGenerationTaskStatusView, task_id=999999)
        self.assertEqual(resp.status_code, 404)

    def test_status_unknown_project_returns_404(self):
        resp = self._get(
            ApiGenerationTaskStatusView, project_id=999999, task_id=self.task.pk,
        )
        self.assertEqual(resp.status_code, 404)

    def test_stop_running_task(self):
        data = json.loads(self._post(
            ApiGenerationTaskStopView, task_id=self.task.pk,
        ).content)
        self.assertTrue(data['success'])
        self.assertEqual(data['status'], GenerationTask.STATUS_STOPPED)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, GenerationTask.STATUS_STOPPED)

    def test_stop_finished_task_returns_400(self):
        GenerationTaskService.mark_completed(self.task)
        resp = self._post(ApiGenerationTaskStopView, task_id=self.task.pk)
        self.assertEqual(resp.status_code, 400)
        self.assertIn('未在运行中', json.loads(resp.content)['message'])

    def test_stop_missing_task_returns_404(self):
        resp = self._post(ApiGenerationTaskStopView, task_id=999999)
        self.assertEqual(resp.status_code, 404)

    def test_restart_finished_task_revokes_celery(self):
        """重新发起：清场（撤销 Worker 侧旧任务）后由前端按缺口重提交"""
        GenerationTask.objects.filter(pk=self.task.pk).update(
            status=GenerationTask.STATUS_FAILED, celery_task_id='celery-old',
        )
        with patch(
            'apps.generation.tasks.revoke_stale_celery_tasks',
            return_value={'revoked': ['celery-old']},
        ) as mock_revoke:
            data = json.loads(self._post(
                ApiGenerationTaskRestartView, task_id=self.task.pk,
            ).content)

        self.assertTrue(data['success'])
        self.assertEqual(data['revoked'], ['celery-old'])
        mock_revoke.assert_called_once_with(task_ids=[self.task.pk])

    def test_restart_running_task_returns_400(self):
        resp = self._post(ApiGenerationTaskRestartView, task_id=self.task.pk)
        self.assertEqual(resp.status_code, 400)
        self.assertIn('仍在运行中', json.loads(resp.content)['message'])

    def test_restart_missing_task_returns_404(self):
        resp = self._post(ApiGenerationTaskRestartView, task_id=999999)
        self.assertEqual(resp.status_code, 404)

    def test_restart_unknown_project_returns_404(self):
        resp = self._post(
            ApiGenerationTaskRestartView, project_id=999999, task_id=self.task.pk,
        )
        self.assertEqual(resp.status_code, 404)


class TaskHeartbeatTest(TransactionTestCase):
    """长耗时任务体的后台心跳（防僵死回收误判）

    用 `TransactionTestCase`：心跳在独立线程里写库，`TestCase` 的行锁会把它挡死。
    """

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.volume = _create_volume(self.project)
        self.task = GenerationTaskService.create_task(
            user=self.user, project=self.project,
            task_kind=GenerationTask.KIND_CHAPTER_CONTENT, volume=self.volume,
        )
        self.stale = timezone.now() - timedelta(seconds=1000)

    def _wait_until_refreshed(self, timeout=5):
        """等待心跳线程至少刷新一次 `heartbeat_at`"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.task.refresh_from_db()
            if self.task.heartbeat_at and self.task.heartbeat_at > self.stale:
                return True
            time.sleep(0.1)
        return False

    def test_default_interval_below_stale_threshold(self):
        from apps.generation.services import HEARTBEAT_INTERVAL_SECONDS
        self.assertEqual(HEARTBEAT_INTERVAL_SECONDS, 60)
        self.assertLess(HEARTBEAT_INTERVAL_SECONDS, STALE_TASK_SECONDS)

    def test_heartbeat_refreshes_heartbeat_at(self):
        GenerationTask.objects.filter(pk=self.task.pk).update(heartbeat_at=self.stale)
        with GenerationTaskService.heartbeat(self.task.pk, interval=1):
            self.assertTrue(self._wait_until_refreshed())

    def test_heartbeat_keeps_task_alive_for_reaper(self):
        """心跳生效后，回收任务不应再判死「正在跑长 LLM 调用」的任务"""
        GenerationTask.objects.filter(pk=self.task.pk).update(
            created_at=self.stale, heartbeat_at=self.stale,
        )
        with GenerationTaskService.heartbeat(self.task.pk, interval=1):
            self.assertTrue(self._wait_until_refreshed())
            result = GenerationTaskService.reap_stale_tasks(460)
        self.assertEqual(result['reaped'], 0)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, GenerationTask.STATUS_RUNNING)

    def test_stale_task_without_heartbeat_still_reaped(self):
        """对照组：心跳线程没跑时，僵死任务照旧被回收"""
        GenerationTask.objects.filter(pk=self.task.pk).update(
            created_at=self.stale, heartbeat_at=self.stale,
        )
        result = GenerationTaskService.reap_stale_tasks(460)
        self.assertEqual(result['reaped'], 1)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, GenerationTask.STATUS_FAILED)

    def test_heartbeat_stops_after_context_exit(self):
        heartbeat = GenerationTaskService.heartbeat(self.task.pk, interval=1)
        with heartbeat:
            self.assertIsNotNone(heartbeat._thread)
        self.assertIsNone(heartbeat._thread)

    def test_stop_is_idempotent(self):
        heartbeat = GenerationTaskService.heartbeat(self.task.pk, interval=1)
        heartbeat.start().stop().stop()
        self.assertIsNone(heartbeat._thread)

    def test_heartbeat_swallows_db_errors(self):
        """心跳刷新失败只告警，不中断线程，也不影响任务体"""
        with patch(
            'apps.generation.services.GenerationTask.objects.filter',
            side_effect=RuntimeError('db down'),
        ):
            heartbeat = GenerationTaskService.heartbeat(self.task.pk, interval=1).start()
            time.sleep(1.2)
            self.assertTrue(heartbeat._thread.is_alive())
        heartbeat.stop()


class GenerationCeleryTaskTest(TestCase):
    """Beat 回收任务 + Celery 撤销"""

    def setUp(self):
        self.user = _create_user()
        self.project = _create_project(self.user)
        self.volume = _create_volume(self.project)
        self.task = GenerationTaskService.create_task(
            user=self.user, project=self.project,
            task_kind=GenerationTask.KIND_CHAPTER_SUMMARY, volume=self.volume,
        )

    def test_stale_threshold_default(self):
        self.assertEqual(STALE_TASK_SECONDS, 460)

    def test_reap_task_delegates_with_default_threshold(self):
        with patch.object(
            GenerationTaskService, 'reap_stale_tasks',
            return_value={'reaped': 1, 'task_ids': [1]},
        ) as mock_reap:
            result = reap_stale_generation_tasks()
        mock_reap.assert_called_once_with(STALE_TASK_SECONDS, task_kinds=None)
        self.assertEqual(result['reaped'], 1)

    def test_reap_task_accepts_overrides(self):
        with patch.object(
            GenerationTaskService, 'reap_stale_tasks',
            return_value={'reaped': 0, 'task_ids': []},
        ) as mock_reap:
            reap_stale_generation_tasks(
                stale_seconds=10, task_kinds=[GenerationTask.KIND_CHAPTER_CONTENT],
            )
        mock_reap.assert_called_once_with(
            10, task_kinds=[GenerationTask.KIND_CHAPTER_CONTENT],
        )

    def test_reap_task_real_reaping(self):
        GenerationTask.objects.filter(pk=self.task.pk).update(
            created_at=timezone.now() - timedelta(seconds=1000),
        )
        result = reap_stale_generation_tasks(stale_seconds=460)
        self.assertEqual(result['reaped'], 1)
        self.task.refresh_from_db()
        self.assertEqual(self.task.status, GenerationTask.STATUS_FAILED)

    def test_revoke_stale_celery_skips_without_celery_id(self):
        result = revoke_stale_celery_tasks(task_ids=[self.task.pk])
        self.assertEqual(result, {'revoked': []})

    def test_revoke_stale_celery_revokes_terminate(self):
        GenerationTask.objects.filter(pk=self.task.pk).update(
            celery_task_id='celery-old',
        )
        with patch('celery.result.AsyncResult') as mock_result:
            result = revoke_stale_celery_tasks(task_ids=[self.task.pk])

        mock_result.assert_called_once_with('celery-old')
        mock_result.return_value.revoke.assert_called_once_with(terminate=True)
        self.assertEqual(result, {'revoked': ['celery-old']})

    def test_revoke_stale_celery_swallows_errors(self):
        GenerationTask.objects.filter(pk=self.task.pk).update(
            celery_task_id='celery-old',
        )
        with patch('celery.result.AsyncResult', side_effect=RuntimeError('boom')):
            result = revoke_stale_celery_tasks(task_ids=[self.task.pk])
        self.assertEqual(result, {'revoked': []})

    def test_revoke_stale_celery_empty_ids(self):
        self.assertEqual(revoke_stale_celery_tasks(), {'revoked': []})


class ChapterCeleryTaskWiringTest(TestCase):
    """apps/chapter/tasks.py 的 Celery 任务体转发"""

    def test_summary_task_delegates(self):
        from apps.chapter import tasks as chapter_tasks
        from apps.chapter.services import ChapterSummaryTaskService
        with patch.object(GenerationTaskService, 'heartbeat') as mock_hb, \
                patch.object(ChapterSummaryTaskService, 'run') as mock_run:
            result = chapter_tasks.run_chapter_summary_task(123)
        mock_run.assert_called_once_with(123)
        mock_hb.assert_called_once_with(123)
        self.assertEqual(result, {'task_id': 123})

    def test_content_task_delegates(self):
        from apps.chapter import tasks as chapter_tasks
        from apps.chapter.services import ChapterContentTaskService
        with patch.object(GenerationTaskService, 'heartbeat') as mock_hb, \
                patch.object(ChapterContentTaskService, 'run') as mock_run:
            result = chapter_tasks.run_chapter_content_task(456)
        mock_run.assert_called_once_with(456)
        mock_hb.assert_called_once_with(456)
        self.assertEqual(result, {'task_id': 456})