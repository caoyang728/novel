"""Celery 任务测试：任务执行、入队兜底、僵死运行回收"""
from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.utils import timezone

from apps.prompt.models import PromptOptimizationEvent, PromptOptimizationRun
from apps.prompt.tasks import (
    STALE_RUN_SECONDS,
    enqueue_run,
    reap_stale_runs_task,
    run_prompt_optimization_task,
)
from apps.prompt.tests.base import PromptOptimizationTestCase


class RunPromptOptimizationTaskTest(PromptOptimizationTestCase):

    def test_task_invokes_service(self):
        run = PromptOptimizationRun.objects.create(
            scene='chapter_content_generate', user=self.user, project=self.project,
            original_prompt_system='s', original_prompt_user='u',
        )
        with patch(
            'apps.prompt.services.PromptOptimizationService.run'
        ) as mocked:
            result = run_prompt_optimization_task(run.pk)
        mocked.assert_called_once_with(run.pk)
        self.assertEqual(result, {'run_id': run.pk})


class EnqueueRunTest(PromptOptimizationTestCase):

    def _make_run(self):
        return PromptOptimizationRun.objects.create(
            scene='chapter_content_generate', user=self.user, project=self.project,
            original_prompt_system='s', original_prompt_user='u',
        )

    def test_enqueue_success(self):
        run = self._make_run()
        mock_result = MagicMock()
        with patch.object(
            run_prompt_optimization_task, 'delay', return_value=mock_result
        ) as delay:
            result = enqueue_run(run.pk)
        delay.assert_called_once_with(run.pk)
        self.assertEqual(result, mock_result)
        run.refresh_from_db()
        self.assertEqual(run.status, PromptOptimizationRun.STATUS_RUNNING)

    def test_enqueue_failure_marks_run_failed(self):
        run = self._make_run()
        with patch.object(
            run_prompt_optimization_task, 'delay', side_effect=RuntimeError('no broker')
        ):
            result = enqueue_run(run.pk)
        self.assertIsNone(result)
        run.refresh_from_db()
        self.assertEqual(run.status, PromptOptimizationRun.STATUS_FAILED)
        self.assertEqual(run.stop_reason, '任务队列不可用')
        self.assertIsNotNone(run.completed_at)


class ReapStaleRunsTest(PromptOptimizationTestCase):
    """僵死运行回收：以「最新步骤事件时间」为心跳"""

    def _make_run(self, status=PromptOptimizationRun.STATUS_RUNNING, age_seconds=0):
        run = PromptOptimizationRun.objects.create(
            scene='chapter_content_generate', user=self.user, project=self.project,
            original_prompt_system='s', original_prompt_user='u', status=status,
        )
        if age_seconds:
            PromptOptimizationRun.objects.filter(pk=run.pk).update(
                created_at=timezone.now() - timedelta(seconds=age_seconds),
            )
        return run

    def _add_event(self, run, age_seconds=None):
        event = PromptOptimizationEvent.objects.create(
            run=run, round_number=2, step=PromptOptimizationEvent.STEP_GENERATE,
            status=PromptOptimizationEvent.STATUS_STARTED, message='生成候选提示词',
        )
        if age_seconds:
            PromptOptimizationEvent.objects.filter(pk=event.pk).update(
                created_at=timezone.now() - timedelta(seconds=age_seconds),
            )
        return event

    def test_reaps_run_without_events(self):
        run = self._make_run(age_seconds=3600)
        result = reap_stale_runs_task(stale_seconds=1800)

        self.assertEqual(result, {'reaped': 1, 'run_ids': [run.pk]})
        run.refresh_from_db()
        self.assertEqual(run.status, PromptOptimizationRun.STATUS_FAILED)
        self.assertEqual(run.stop_reason, 'Worker 中断（长时间无进展）')
        self.assertIsNotNone(run.completed_at)

        event = run.events.get()
        self.assertEqual(event.step, PromptOptimizationEvent.STEP_FINISH)
        self.assertEqual(event.status, PromptOptimizationEvent.STATUS_FAILED)

    def test_keeps_fresh_run(self):
        run = self._make_run()

        self.assertEqual(reap_stale_runs_task(stale_seconds=1800)['reaped'], 0)
        run.refresh_from_db()
        self.assertEqual(run.status, PromptOptimizationRun.STATUS_RUNNING)
        self.assertFalse(run.events.exists())

    def test_recent_event_keeps_old_run_alive(self):
        """运行记录很老，但轮内步骤事件仍在推进 —— 视为存活"""
        run = self._make_run(age_seconds=7200)
        self._add_event(run)

        self.assertEqual(reap_stale_runs_task(stale_seconds=1800)['reaped'], 0)
        run.refresh_from_db()
        self.assertEqual(run.status, PromptOptimizationRun.STATUS_RUNNING)

    def test_reaps_run_with_stale_event(self):
        run = self._make_run(age_seconds=7200)
        self._add_event(run, age_seconds=7200)

        result = reap_stale_runs_task(stale_seconds=1800)
        self.assertEqual(result['run_ids'], [run.pk])
        run.refresh_from_db()
        self.assertEqual(run.status, PromptOptimizationRun.STATUS_FAILED)

    def test_ignores_finished_runs(self):
        run = self._make_run(status=PromptOptimizationRun.STATUS_COMPLETED, age_seconds=7200)

        self.assertEqual(reap_stale_runs_task(stale_seconds=1800)['reaped'], 0)
        run.refresh_from_db()
        self.assertEqual(run.status, PromptOptimizationRun.STATUS_COMPLETED)

    def test_uses_default_threshold_when_not_given(self):
        run = self._make_run(age_seconds=STALE_RUN_SECONDS + 60)

        self.assertEqual(reap_stale_runs_task()['run_ids'], [run.pk])
