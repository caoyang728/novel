"""模型测试"""
from django.db import IntegrityError
from django.test import TestCase

from apps.prompt.models import (
    PromptOptimizationEvent,
    PromptOptimizationRound,
    PromptOptimizationRun,
    PromptOptimizationSample,
    PromptStrategyWeight,
    PromptTemplate,
)
from apps.prompt.tests.base import PromptOptimizationTestCase


class PromptTemplateModelTest(PromptOptimizationTestCase):

    def test_create_and_str(self):
        template = PromptTemplate.objects.create(
            scene='note_polish', user=self.user, version=1,
            system_prompt='sys', user_prompt_template='user', score=8.5,
        )
        self.assertIn('note_polish', str(template))
        self.assertIn('8.5', str(template))

    def test_no_active_semantics(self):
        """「激活 / 生效」字段已移除：本表为只读历史表，不参与运行时取词"""
        field_names = {f.name for f in PromptTemplate._meta.get_fields()}
        self.assertNotIn('is_active', field_names)
        self.assertNotIn('applied_at', field_names)

    def test_unique_scene_version_per_user(self):
        PromptTemplate.objects.create(
            scene='note_polish', user=self.user, version=1,
            system_prompt='sys', user_prompt_template='user',
        )
        with self.assertRaises(IntegrityError):
            PromptTemplate.objects.create(
                scene='note_polish', user=self.user, version=1,
                system_prompt='sys2', user_prompt_template='user2',
            )


class PromptOptimizationRunModelTest(PromptOptimizationTestCase):

    def test_create_and_str(self):
        run = PromptOptimizationRun.objects.create(
            scene='chapter_content_generate', project=self.project, user=self.user,
            original_prompt_system='sys', original_prompt_user='user',
        )
        self.assertIn('chapter_content_generate', str(run))
        self.assertEqual(run.status, PromptOptimizationRun.STATUS_RUNNING)
        self.assertEqual(run.current_round, 0)
        self.assertEqual(run.config, {})

    def test_related_names(self):
        run = PromptOptimizationRun.objects.create(
            scene='note_polish', user=self.user,
            original_prompt_system='sys', original_prompt_user='user',
        )
        self.assertEqual(self.project.prompt_optimization_runs.count(), 0)
        self.assertEqual(self.user.prompt_optimization_runs.count(), 1)
        self.assertEqual(run, self.user.prompt_optimization_runs.first())


class PromptOptimizationRoundModelTest(PromptOptimizationTestCase):

    def setUp(self):
        super().setUp()
        self.run = PromptOptimizationRun.objects.create(
            scene='note_polish', user=self.user,
            original_prompt_system='sys', original_prompt_user='user',
        )

    def test_create_and_str(self):
        round_obj = PromptOptimizationRound.objects.create(
            run=self.run, round_number=1, prompt_system='sys', prompt_user='user',
            variant_strategy='baseline', score_total=8.0,
        )
        self.assertIn('Round1', str(round_obj))

    def test_unique_run_round(self):
        PromptOptimizationRound.objects.create(
            run=self.run, round_number=1, prompt_system='sys', prompt_user='user',
        )
        with self.assertRaises(IntegrityError):
            PromptOptimizationRound.objects.create(
                run=self.run, round_number=1, prompt_system='sys2', prompt_user='user2',
            )


class PromptOptimizationSampleModelTest(PromptOptimizationTestCase):

    def setUp(self):
        super().setUp()
        self.run = PromptOptimizationRun.objects.create(
            scene='note_polish', user=self.user,
            original_prompt_system='sys', original_prompt_user='user',
        )
        self.round = PromptOptimizationRound.objects.create(
            run=self.run, round_number=1, prompt_system='sys', prompt_user='user',
        )

    def test_create_and_str(self):
        sample = PromptOptimizationSample.objects.create(
            round=self.round, sample_index=0, input_context={'content': 'x'},
            generated_content='产出', scores={'llm_1': {'total_score': 8}},
        )
        self.assertIn('Sample0', str(sample))
        self.assertEqual(self.round.samples.count(), 1)


class PromptOptimizationEventModelTest(PromptOptimizationTestCase):
    """轮内步骤事件模型：字段默认值、展示、排序、级联删除"""

    def setUp(self):
        super().setUp()
        self.run = PromptOptimizationRun.objects.create(
            scene='note_polish', user=self.user,
            original_prompt_system='sys', original_prompt_user='user',
        )

    def test_create_and_str(self):
        event = PromptOptimizationEvent.objects.create(
            run=self.run, round_number=2, step=PromptOptimizationEvent.STEP_GENERATE,
            status=PromptOptimizationEvent.STATUS_DONE, message='生成 3 个候选',
            detail={'candidate_count': 3},
        )
        self.assertIn('generate', str(event))
        self.assertIn('done', str(event))
        self.assertEqual(event.get_step_display(), '生成候选')
        self.assertEqual(event.get_status_display(), '完成')
        self.assertEqual(event.detail, {'candidate_count': 3})
        self.assertEqual(self.run.events.count(), 1)

    def test_defaults_and_ordering(self):
        first = PromptOptimizationEvent.objects.create(
            run=self.run, step=PromptOptimizationEvent.STEP_PREPARE,
            status=PromptOptimizationEvent.STATUS_STARTED,
        )
        second = PromptOptimizationEvent.objects.create(
            run=self.run, round_number=1, step=PromptOptimizationEvent.STEP_BASELINE,
            status=PromptOptimizationEvent.STATUS_DONE,
        )
        # 默认按 id 正序（追加写的时间序）
        self.assertEqual(list(self.run.events.all()), [first, second])
        self.assertEqual(first.round_number, 0)
        self.assertEqual(first.message, '')
        self.assertEqual(first.detail, {})

    def test_cascade_delete_with_run(self):
        PromptOptimizationEvent.objects.create(
            run=self.run, step=PromptOptimizationEvent.STEP_FINISH,
            status=PromptOptimizationEvent.STATUS_DONE,
        )
        self.run.delete()
        self.assertEqual(PromptOptimizationEvent.objects.count(), 0)


class PromptStrategyWeightModelTest(PromptOptimizationTestCase):
    """plan 12.8：策略权重模型"""

    def test_create_and_str(self):
        row = PromptStrategyWeight.objects.create(
            scene='chapter_content_generate', strategy='crossover',
        )
        self.assertIn('chapter_content_generate', str(row))
        self.assertIn('crossover', str(row))
        self.assertEqual(row.weight, 0.5)
        self.assertEqual((row.trials, row.wins), (0, 0))

    def test_unique_scene_strategy(self):
        PromptStrategyWeight.objects.create(scene='note_polish', strategy='mutation')
        with self.assertRaises(IntegrityError):
            PromptStrategyWeight.objects.create(scene='note_polish', strategy='mutation')
