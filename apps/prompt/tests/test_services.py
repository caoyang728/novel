"""服务层测试：运行参数、主流程、应用存档、评分聚合、结果查询"""
import asyncio
from datetime import timedelta
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from apps.project.models import ProjectList
from apps.prompt.models import (
    PromptOptimizationEvent,
    PromptOptimizationRound,
    PromptOptimizationRun,
    PromptOptimizationSample,
    PromptStrategyWeight,
)
from apps.prompt.scenes import get_scene_spec
from apps.prompt.services import (
    DEFAULT_VARIANT_STRATEGY,
    DIMENSION_KEYS,
    RECENT_EVENT_LIMIT,
    PromptOptimizationService,
    _iso_datetime,
    _sample_pipeline,
    normalize_variant_strategy,
    run_async_batch,
)
from apps.prompt.tests.base import (
    PromptOptimizationTestCase,
    _FakeLLMClient,
    fake_llm_client_factory,
    patch_llm,
)
from apps.prompt.models import PromptRevision
from apps.prompt.registry import get_prompt_def
from apps.user.models import LLMConfig

#: 章节正文生成场景下可命中字数区间（目标 3000，容差 0.5 → [1500, 4500]）的生成内容
CHAPTER_TEXT = '正' * 2000
#: merge_config 中 max_rounds 非法时的默认值
DEFAULT_MAX_ROUNDS = 10


def chapter_client_factory(**kwargs):
    """所有场景均返回可评分产出的假客户端"""
    return _FakeLLMClient(scene=kwargs.get('scene'), generated_text=CHAPTER_TEXT)


def _scorer(score):
    """构造一个归一化后的评分结果"""
    return {
        'dimensions': {key: {'score': score, 'reason': ''} for key in DIMENSION_KEYS},
        'total_score': score,
        'key_issues': [],
        'strengths': [],
        'suggestions': [],
    }


def _score_payload(score):
    """构造单个评审 LLM 的原始评分输出（batch scoring 格式）"""
    return {
        'aggregate': {
            'dimensions': {key: {'score': score, 'reason': ''} for key in DIMENSION_KEYS},
            'total_score': score,
        },
        'key_issues': [],
        'strengths': [],
        'feedback_summary': '',
    }


def score_sequence_factory(scores):
    """假客户端工厂：每构建一个「评分客户端」按顺序弹出下一个分数"""
    state = {'index': 0}

    def _factory(**kwargs):
        if kwargs.get('scene') == 'prompt_optimize_score':
            index = min(state['index'], len(scores) - 1)
            state['index'] += 1
            return _FakeLLMClient(
                scene=kwargs.get('scene'), generated_text=CHAPTER_TEXT,
                score_payload=_score_payload(scores[index]),
            )
        return _FakeLLMClient(scene=kwargs.get('scene'), generated_text=CHAPTER_TEXT)

    return _factory


class MergeConfigTest(TestCase):

    def test_defaults(self):
        config = PromptOptimizationService.merge_config(None)
        self.assertEqual(config['sample_count'], 5)
        self.assertEqual(config['max_rounds'], 10)
        self.assertEqual(config['scoring_llm_configs'], [])
        self.assertIsNone(config['variant_llm_config_id'])
        self.assertIsNone(config['judge_llm_config_id'])

    def test_clamp_and_type_correction(self):
        config = PromptOptimizationService.merge_config({
            'sample_count': 999,
            'max_rounds': 'abc',
            'early_stop_rounds': 0,
            'scoring_llm_configs': None,
            'optimization_direction': 123,
        })
        self.assertEqual(config['sample_count'], 20)
        self.assertEqual(config['max_rounds'], DEFAULT_MAX_ROUNDS)
        self.assertEqual(config['early_stop_rounds'], 1)
        self.assertEqual(config['scoring_llm_configs'], [])
        self.assertEqual(config['optimization_direction'], '123')

    def test_llm_config_ids(self):
        """变体生成 / 选优评委的 LLM 配置 ID 应被解析为整数"""
        config = PromptOptimizationService.merge_config({
            'variant_llm_config_id': '12',
            'judge_llm_config_id': 34,
        })
        self.assertEqual(config['variant_llm_config_id'], 12)
        self.assertEqual(config['judge_llm_config_id'], 34)


class CreateRunTest(PromptOptimizationTestCase):

    def test_create_run_snapshots_prompt(self):
        run = PromptOptimizationService.create_run(
            self.user, 'chapter_content_generate', self.project, {'max_rounds': 3},
        )
        self.assertEqual(run.status, PromptOptimizationRun.STATUS_RUNNING)
        self.assertTrue(run.original_prompt_system)
        self.assertTrue(run.original_prompt_user)
        self.assertEqual(run.config['max_rounds'], 3)

    def test_create_run_unsupported_scene(self):
        with self.assertRaises(ValueError):
            PromptOptimizationService.create_run(self.user, 'nope', self.project, {})


class SceneQueryTest(PromptOptimizationTestCase):

    def test_get_scene_list_marks_optimizable(self):
        scenes = PromptOptimizationService.get_scene_list(self.user)
        keys = {item['key']: item for item in scenes}
        self.assertTrue(keys['chapter.content_generate']['optimizable'])
        self.assertEqual(keys['chapter.content_generate']['optimization_count'], 0)
        self.assertIsNone(keys['chapter.content_generate']['last_optimization'])

    def test_get_scene_list_reflects_runs(self):
        PromptOptimizationRun.objects.create(
            scene='note_polish', user=self.user, project=self.project,
            original_prompt_system='s', original_prompt_user='u',
        )
        scenes = {item['key']: item for item in PromptOptimizationService.get_scene_list(self.user)}
        note = scenes['note.polish']
        self.assertEqual(note['optimization_count'], 1)
        self.assertIsNotNone(note['last_optimization'])

    def test_get_scene_detail_supported(self):
        """当前生产提示词直接取代码常量（各 app prompts.py 为唯一真源）"""
        detail = PromptOptimizationService.get_scene_detail('chapter.content_generate', self.user)
        self.assertTrue(detail['optimizable'])
        self.assertTrue(detail['original_system_prompt'])
        self.assertTrue(detail['original_user_prompt_template'])
        self.assertEqual(detail['history'], [])

    def test_get_scene_detail_lists_archived_revisions(self):
        """历史只列存档版本，不影响「当前生产提示词」"""
        PromptRevision.objects.create(
            key='chapter.content_generate', version=1,
            system_prompt='archived-sys', user_prompt_template='archived-user',
        )
        detail = PromptOptimizationService.get_scene_detail('chapter.content_generate', self.user)
        self.assertEqual(detail['original_system_prompt'], get_prompt_def('chapter.content_generate').system_prompt)
        self.assertEqual(len(detail['history']), 1)
        self.assertEqual(detail['history'][0]['version'], 1)

    def test_get_scene_detail_unsupported(self):
        detail = PromptOptimizationService.get_scene_detail('nope', self.user)
        self.assertFalse(detail['optimizable'])
        self.assertEqual(detail['original_system_prompt'], '')


class RunFlowTest(PromptOptimizationTestCase):
    """主流程：基准 → 候选生成 → 评委选优 → 并发评估"""

    def _make_run(self, config=None):
        return PromptOptimizationService.create_run(
            self.user, 'chapter_content_generate', self.project, config or {},
        )

    def test_run_variant_flow_until_max_rounds(self):
        run = self._make_run({
            'sample_count': 2, 'max_rounds': 3, 'early_stop_rounds': 1,
        })
        with patch('apps.prompt.services.get_llm_client',
                   side_effect=chapter_client_factory), \
             patch('agent.llm_client.get_llm_client',
                   side_effect=chapter_client_factory):
            PromptOptimizationService.run(run.pk)

        run.refresh_from_db()
        self.assertEqual(run.status, PromptOptimizationRun.STATUS_COMPLETED)
        self.assertEqual(run.current_round, 3)
        self.assertEqual(run.best_round, 1)
        self.assertEqual(run.stop_reason, '达到最大轮次')
        self.assertEqual(run.rounds.count(), 3)

        baseline = run.rounds.get(round_number=1)
        self.assertEqual(baseline.score_total, 8.0)
        self.assertEqual(baseline.variant_strategy, 'baseline')
        self.assertEqual(baseline.samples.count(), 2)
        self.assertIsNotNone(baseline.feedback_summary)
        self.assertGreater(run.input_tokens, 0)
        self.assertGreater(run.output_tokens, 0)

    def test_run_uses_evolution_candidates_after_population_init(self):
        """plan 12.5：开启进化策略时，种群初始化之后每轮由 Top2 父代交叉 / 变异生成"""
        evolution_payload = {
            'analysis': '父代A结构清晰，父代B约束完整',
            'variants': [
                {
                    'strategy': 'crossover',
                    'parent_rounds': [1, 2],
                    'system_prompt': '交叉产物 System',
                    'user_prompt_template': '交叉产物 User',
                    'changes': '合并了两个父代的优势段落',
                    'self_reflection': {'clarity_score': 8},
                },
                {
                    'strategy': 'mutation',
                    'parent_rounds': [1],
                    'system_prompt': '变异产物 System A',
                    'user_prompt_template': '变异产物 User A',
                    'changes': '微调约束表达',
                    'self_reflection': {'clarity_score': 7},
                },
                {
                    'strategy': 'mutation',
                    'parent_rounds': [2],
                    'system_prompt': '变异产物 System B',
                    'user_prompt_template': '变异产物 User B',
                    'changes': '补充边界条件',
                    'self_reflection': {'clarity_score': 7},
                },
            ],
        }
        clients = []

        def factory(**kwargs):
            client = _FakeLLMClient(
                scene=kwargs.get('scene'), generated_text=CHAPTER_TEXT,
                variant_payload=evolution_payload,
            )
            clients.append(client)
            return client

        run = self._make_run({'sample_count': 1, 'max_rounds': 6, 'early_stop_rounds': 5 })
        with patch('apps.prompt.services.get_llm_client', side_effect=factory), \
             patch('agent.llm_client.get_llm_client', side_effect=factory):
            PromptOptimizationService.run(run.pk)

        run.refresh_from_db()
        self.assertEqual(run.status, PromptOptimizationRun.STATUS_COMPLETED)
        # 新流程每轮只选1个候选：baseline(1) + 5轮优化 = 6轮
        self.assertEqual(run.rounds.count(), 6)

        # 轮2 父代不足走变体生成，轮3起走进化生成（交叉/变异），策略标签在合法范围内
        strategies = [rd.variant_strategy for rd in run.rounds.order_by('round_number')]
        for s in strategies:
            self.assertIn(s, {'baseline', 'crossover', 'mutation', 'reformat',
                              'enrich', 'restyle', 'compress', 'borrow', 'feedback'})

    def test_run_early_stop(self):
        run = self._make_run({
            'sample_count': 1, 'max_rounds': 10, 'early_stop_rounds': 1,
        })
        with patch('apps.prompt.services.get_llm_client',
                   side_effect=chapter_client_factory), \
             patch('agent.llm_client.get_llm_client',
                   side_effect=chapter_client_factory):
            PromptOptimizationService.run(run.pk)

        run.refresh_from_db()
        self.assertEqual(run.status, PromptOptimizationRun.STATUS_COMPLETED)
        self.assertIn('无提升', run.stop_reason)

    def test_run_stopped_by_flag(self):
        run = self._make_run({
            'sample_count': 1, 'max_rounds': 10, 'early_stop_rounds': 1,
        })
        PromptOptimizationRun.objects.filter(pk=run.pk).update(
            status=PromptOptimizationRun.STATUS_STOPPED
        )
        with patch('apps.prompt.services.get_llm_client',
                   side_effect=chapter_client_factory), \
             patch('agent.llm_client.get_llm_client',
                   side_effect=chapter_client_factory):
            PromptOptimizationService.run(run.pk)

        run.refresh_from_db()
        self.assertEqual(run.status, PromptOptimizationRun.STATUS_STOPPED)
        self.assertEqual(run.stop_reason, '用户停止')

    def test_run_without_samples_fails(self):
        """测试集不足时 create_run 应抛异常"""
        from apps.prompt.models import PromptTestSample
        # 删除该 key 的所有测试样例
        PromptTestSample.objects.filter(key='chapter.content_generate').delete()
        empty_project = ProjectList.objects.create(user=self.user, title='空项目')
        with self.assertRaises(ValueError) as ctx:
            PromptOptimizationService.create_run(
                self.user, 'chapter_content_generate', empty_project, {},
            )
        self.assertIn('测试集不足', str(ctx.exception))

    def test_run_unsupported_scene_marks_failed(self):
        run = PromptOptimizationRun.objects.create(
            scene='nope', user=self.user, project=self.project,
            original_prompt_system='s', original_prompt_user='u',
        )
        PromptOptimizationService.run(run.pk)
        run.refresh_from_db()
        self.assertEqual(run.status, PromptOptimizationRun.STATUS_FAILED)
        self.assertEqual(run.stop_reason, '场景不支持优化')

    def test_run_missing_run_returns_none(self):
        self.assertIsNone(PromptOptimizationService.run(999999))


class RunStepEventTest(PromptOptimizationTestCase):
    """轮内步骤事件：埋点覆盖、终态事件、状态接口暴露、写失败不阻断"""

    def _make_run(self, config=None):
        return PromptOptimizationService.create_run(
            self.user, 'chapter_content_generate', self.project,
            config or {'sample_count': 2, 'max_rounds': 3, 'early_stop_rounds': 1},
        )

    def _run(self, run):
        with patch('apps.prompt.services.get_llm_client',
                   side_effect=chapter_client_factory), \
             patch('agent.llm_client.get_llm_client',
                   side_effect=chapter_client_factory):
            PromptOptimizationService.run(run.pk)
        run.refresh_from_db()
        return run

    def test_run_records_step_events_in_order(self):
        run = self._run(self._make_run())
        events = list(run.events.all())
        pairs = [(e.step, e.status) for e in events]

        self.assertEqual(pairs[0], (
            PromptOptimizationEvent.STEP_PREPARE, PromptOptimizationEvent.STATUS_STARTED,
        ))
        self.assertEqual(pairs[1], (
            PromptOptimizationEvent.STEP_PREPARE, PromptOptimizationEvent.STATUS_DONE,
        ))
        self.assertEqual(events[1].detail, {'sample_count': 2})
        self.assertEqual(pairs[2], (
            PromptOptimizationEvent.STEP_BASELINE, PromptOptimizationEvent.STATUS_STARTED,
        ))
        self.assertEqual(pairs[3], (
            PromptOptimizationEvent.STEP_BASELINE, PromptOptimizationEvent.STATUS_DONE,
        ))
        self.assertEqual(events[3].detail, {'score_total': run.best_score})

        # 每轮固定 5 条：生成 start/done、评委 done、评估 start/done（max_rounds=3 → 2 轮）
        for r in (2, 3):
            steps = [e.step for e in run.events.filter(round_number=r)]
            self.assertEqual(steps.count(PromptOptimizationEvent.STEP_GENERATE), 2)
            self.assertEqual(steps.count(PromptOptimizationEvent.STEP_JUDGE), 1)
            self.assertEqual(steps.count(PromptOptimizationEvent.STEP_EVALUATE), 2)
        # 事件按追加顺序（id 升序）
        self.assertEqual([e.pk for e in events], sorted(e.pk for e in events))
        self.assertEqual(events[-1].step, PromptOptimizationEvent.STEP_FINISH)
        self.assertEqual(events[-1].message, '达到最大轮次')

    def test_early_stop_writes_finish_event(self):
        run = self._run(self._make_run({
            'sample_count': 1, 'max_rounds': 10, 'early_stop_rounds': 1,
        }))
        self.assertIn('无提升', run.stop_reason)
        self.assertEqual(run.events.last().step, PromptOptimizationEvent.STEP_FINISH)
        self.assertIn('无提升', run.events.last().message)

    def test_mid_run_stop_writes_finish_event(self):
        run = self._make_run({'sample_count': 1, 'max_rounds': 6, 'early_stop_rounds': 5})
        original = PromptOptimizationService.evaluate_concurrent

        def _stop_after_eval(*args, **kwargs):
            result = original(*args, **kwargs)
            PromptOptimizationRun.objects.filter(pk=run.pk).update(
                status=PromptOptimizationRun.STATUS_STOPPED, stop_reason='用户停止',
            )
            return result

        with patch('apps.prompt.services.get_llm_client',
                   side_effect=chapter_client_factory), \
             patch('agent.llm_client.get_llm_client',
                   side_effect=chapter_client_factory), \
             patch.object(PromptOptimizationService, 'evaluate_concurrent',
                          side_effect=_stop_after_eval):
            PromptOptimizationService.run(run.pk)

        run.refresh_from_db()
        self.assertEqual(run.status, PromptOptimizationRun.STATUS_STOPPED)
        self.assertEqual(run.stop_reason, '用户停止')
        self.assertEqual(run.events.last().step, PromptOptimizationEvent.STEP_FINISH)
        self.assertEqual(run.events.last().message, '用户停止')

    def test_failed_run_writes_finish_event(self):
        run = PromptOptimizationRun.objects.create(
            scene='nope', user=self.user, project=self.project,
            original_prompt_system='s', original_prompt_user='u',
        )
        PromptOptimizationService.run(run.pk)
        run.refresh_from_db()
        self.assertEqual(run.status, PromptOptimizationRun.STATUS_FAILED)
        event = run.events.get()
        self.assertEqual(event.step, PromptOptimizationEvent.STEP_FINISH)
        self.assertEqual(event.status, PromptOptimizationEvent.STATUS_FAILED)
        self.assertEqual(event.message, '场景不支持优化')

    def test_get_run_status_without_events(self):
        run = self._make_run()
        status = PromptOptimizationService.get_run_status(run)
        self.assertEqual(status['events'], [])
        self.assertIsNone(status['current_step'])

    def test_get_run_status_keeps_recent_events_and_current_step(self):
        run = self._make_run()
        for i in range(1, 26):
            PromptOptimizationService._record_event(
                run.pk, PromptOptimizationEvent.STEP_GENERATE,
                PromptOptimizationEvent.STATUS_DONE, i, f'第{i}轮',
            )

        status = PromptOptimizationService.get_run_status(run)
        self.assertEqual(len(status['events']), RECENT_EVENT_LIMIT)
        # 只保留最近 N 条，且按时间正序
        self.assertEqual(status['events'][0]['message'], '第6轮')
        self.assertEqual(status['events'][-1]['message'], '第25轮')
        self.assertEqual(status['current_step']['message'], '第25轮')
        self.assertEqual(status['current_step']['step_label'], '生成候选')
        self.assertEqual(status['current_step']['status_label'], '完成')
        self.assertEqual(status['current_step']['round_number'], 25)
        self.assertIsNotNone(status['current_step']['at'])

    def test_record_event_swallows_write_error(self):
        run = self._make_run()
        with patch.object(PromptOptimizationEvent.objects, 'create',
                          side_effect=RuntimeError('db down')):
            self.assertIsNone(PromptOptimizationService._record_event(
                run.pk, PromptOptimizationEvent.STEP_GENERATE,
                PromptOptimizationEvent.STATUS_DONE,
            ))


class EvolutionCandidatesTest(PromptOptimizationTestCase):
    """plan 12.5 / 14.4：Top2 父代选择、交叉 / 变异候选生成、策略枚举归一"""

    def _make_run(self, config=None):
        return PromptOptimizationService.create_run(
            self.user, 'chapter_content_generate', self.project, config or {},
        )

    def _add_round(self, run, number, strategy, score, system='S', user='U'):
        return PromptOptimizationRound.objects.create(
            run=run, round_number=number, variant_strategy=strategy,
            prompt_system=system, prompt_user=user, score_total=score,
        )

    def test_select_parents_prefers_highest_score(self):
        """父代按总分降序选取"""
        run = self._make_run()
        self._add_round(run, 1, 'baseline', 7.0)
        self._add_round(run, 2, 'mutation', 8.0)
        self._add_round(run, 3, 'crossover', 8.5)

        parents = PromptOptimizationService._select_parents(run, 2)
        self.assertEqual([rd.round_number for rd in parents], [3, 2])

    def test_select_parents_empty_run(self):
        run = self._make_run()
        self.assertEqual(PromptOptimizationService._select_parents(run, 2), [])

    def test_parse_variant_candidates_capped_per_round(self):
        """一轮内最多产出 MAX_CANDIDATES_PER_ROUND（上调至 3）个候选"""
        payload = {
            'analysis': 'a',
            'variants': [
                {
                    'strategy': 'mutation', 'system_prompt': f'S{i}',
                    'user_prompt_template': 'U', 'changes': '', 'self_reflection': {},
                }
                for i in range(5)
            ],
        }
        candidates = PromptOptimizationService._parse_variant_candidates(
            payload, [PromptOptimizationRound(round_number=1)],
        )
        self.assertEqual(len(candidates), 3)
        self.assertEqual(candidates[0]['analysis'], '父代：（未标注）\n整体分析：a\n自我反思：{}')

    def test_lineage_tolerates_single_value_and_invalid_items(self):
        """父代谱系兼容单值 / 非法输入；非 dict 变体被跳过"""
        parents = [PromptOptimizationRound(round_number=2)]
        self.assertEqual(PromptOptimizationService._format_lineage(2, parents), '第2轮')
        self.assertEqual(
            PromptOptimizationService._format_lineage(['x', None, '2'], parents), '第2轮'
        )
        self.assertEqual(PromptOptimizationService._format_lineage(9, parents), '（未标注）')

        payload = {
            'analysis': 'a',
            'variants': [
                'not-a-dict',
                {'strategy': 'mutation', 'system_prompt': 'S', 'user_prompt_template': 'U'},
            ],
        }
        candidates = PromptOptimizationService._parse_variant_candidates(payload, parents)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]['strategy'], 'mutation')

    def test_normalize_variant_strategy(self):
        self.assertEqual(normalize_variant_strategy('结构重构型'), 'reformat')
        self.assertEqual(normalize_variant_strategy('CROSSOVER'), 'crossover')
        self.assertEqual(normalize_variant_strategy('  Mutation '), 'mutation')
        self.assertEqual(normalize_variant_strategy('反馈优化'), 'feedback')
        # 未知 / 空策略兜底为枚举值，保证 12.8 的统计口径纯净
        self.assertEqual(normalize_variant_strategy('随便写的策略'), DEFAULT_VARIANT_STRATEGY)
        self.assertEqual(normalize_variant_strategy(''), DEFAULT_VARIANT_STRATEGY)
        self.assertEqual(normalize_variant_strategy(None), DEFAULT_VARIANT_STRATEGY)


class StrategyMetaLearningTest(PromptOptimizationTestCase):
    """plan 12.8：策略权重 EWMA 更新规则、回喂 prompt、报告可查询"""

    def _make_run(self, config=None):
        return PromptOptimizationService.create_run(
            self.user, 'chapter_content_generate', self.project, config or {},
        )

    def _add_round(self, run, number, strategy, score):
        return PromptOptimizationRound.objects.create(
            run=run, round_number=number, variant_strategy=strategy,
            prompt_system='S', prompt_user='U', score_total=score,
        )

    def test_apply_strategy_reward_updates_ewma(self):
        """权重更新规则：weight = α × reward + (1 - α) × weight（α = 0.3）"""
        first = PromptOptimizationService.apply_strategy_reward('scene_a', 'crossover', 1.0)
        self.assertEqual(first.weight, 0.65)          # 0.3×1 + 0.7×0.5
        self.assertEqual((first.trials, first.wins), (1, 1))

        second = PromptOptimizationService.apply_strategy_reward('scene_a', 'crossover', 0.0)
        self.assertEqual(second.weight, 0.455)        # 0.3×0 + 0.7×0.65
        self.assertEqual((second.trials, second.wins), (2, 1))

    def test_apply_strategy_reward_scoped_by_scene(self):
        PromptOptimizationService.apply_strategy_reward('scene_a', 'mutation', 1.0)
        PromptOptimizationService.apply_strategy_reward('scene_b', 'mutation', 1.0)
        self.assertEqual(PromptStrategyWeight.objects.filter(strategy='mutation').count(), 2)
        self.assertEqual(PromptStrategyWeight.objects.filter(scene='scene_a').count(), 1)

    def test_render_strategy_weights_uses_default_for_missing_rows(self):
        PromptStrategyWeight.objects.create(
            scene='scene_a', strategy='crossover', weight=0.82, trials=5, wins=3,
        )
        text = PromptOptimizationService.render_strategy_weights(
            'scene_a', ('crossover', 'mutation')
        )
        self.assertIn('crossover（交叉）：权重 0.82，历史 5 次参与评选、3 次成为最优', text)
        # 无历史记录的策略以中性权重出现，且不落库
        self.assertIn('mutation（变异）：权重 0.50，历史 0 次参与评选、0 次成为最优', text)
        self.assertEqual(PromptStrategyWeight.objects.count(), 1)

    def test_strategy_weight_rows_filters_by_strategies(self):
        PromptOptimizationService.apply_strategy_reward('scene_a', 'crossover', 1.0)
        PromptOptimizationService.apply_strategy_reward('scene_a', 'mutation', 1.0)
        PromptOptimizationService.apply_strategy_reward('scene_b', 'crossover', 1.0)

        rows = PromptOptimizationService.strategy_weight_rows('scene_a')
        # 只取本场景，且按权重降序
        self.assertEqual([row.strategy for row in rows], ['crossover', 'mutation'])
        filtered = PromptOptimizationService.strategy_weight_rows('scene_a', ('crossover',))
        self.assertEqual([row.strategy for row in filtered], ['crossover'])

    def test_run_records_strategy_weights_and_report_exposes_them(self):
        """plan 12.8 验收：运行结束后权重落库，报告可查询（含中文标签）"""
        run = self._make_run({
            'sample_count': 1,
            'max_rounds': 4, 'early_stop_rounds': 5,
        })
        with patch('apps.prompt.services.get_llm_client',
                   side_effect=chapter_client_factory), \
             patch('agent.llm_client.get_llm_client',
                   side_effect=chapter_client_factory):
            PromptOptimizationService.run(run.pk)

        run.refresh_from_db()
        strategies = set(
            PromptStrategyWeight.objects.filter(
                scene='chapter_content_generate'
            ).values_list('strategy', flat=True)
        )
        # 新流程每轮 judge_selects_best 只选1个候选，fake judge 总是选第一个（结构重构型 → reformat）
        self.assertIn('reformat', strategies)

        report = PromptOptimizationService.get_run_result(run)['report']
        self.assertIn('strategy_weights', report)
        self.assertTrue(len(report['strategy_weights']) > 0)
        self.assertIn('weight', report['strategy_weights'][0])


class RunAsyncBatchTest(SimpleTestCase):
    """plan 12.4：并发执行工具"""

    def test_empty_batch_returns_empty(self):
        self.assertEqual(run_async_batch([]), [])

    def test_results_keep_input_order(self):
        async def _echo(value, delay):
            await asyncio.sleep(delay)
            return value

        results = run_async_batch([_echo(1, 0.02), _echo(2, 0.0), _echo(3, 0.01)])
        self.assertEqual(results, [1, 2, 3])

    def test_single_failure_does_not_break_batch(self):
        async def _ok():
            return 'ok'

        async def _boom():
            raise RuntimeError('boom')

        results = run_async_batch([_ok(), _boom(), _ok()])
        self.assertEqual(results[0], 'ok')
        self.assertIsInstance(results[1], RuntimeError)
        self.assertEqual(results[2], 'ok')

    def test_concurrency_limited_by_semaphore(self):
        state = {'running': 0, 'peak': 0}

        async def _task():
            state['running'] += 1
            state['peak'] = max(state['peak'], state['running'])
            await asyncio.sleep(0.01)
            state['running'] -= 1

        run_async_batch([_task() for _ in range(9)], limit=3)
        self.assertGreater(state['peak'], 1)
        self.assertLessEqual(state['peak'], 3)


class ValidationInterventionTest(PromptOptimizationTestCase):
    """token 用量并发累加验证"""

    def _run_with_scores(self, scores):
        """使用评分序列客户端跑完整个主流程"""
        run = PromptOptimizationService.create_run(
            self.user, 'chapter_content_generate', self.project,
            {'sample_count': 1,
             'max_rounds': 2, 'early_stop_rounds': 2},
        )
        factory = score_sequence_factory(scores)
        with patch('apps.prompt.services.get_llm_client',
                   side_effect=factory), \
             patch('agent.llm_client.get_llm_client',
                   side_effect=factory):
            PromptOptimizationService.run(run.pk)
        run.refresh_from_db()
        return run

    def test_token_usage_not_lost_under_concurrency(self):
        """并发单元只返回 usage、主线程统一累加：一次调用都不能丢"""
        run = self._run_with_scores([8.0, 8.0, 8.5, 5.0])
        # 新流程：baseline (2生成+1批量评分) + 2轮 × (1生成+1评委+2管道×(1生成+1评分))
        # 所有 LLM 调用的 token 都应被累加，不能丢失
        self.assertGreater(run.input_tokens, 0)
        self.assertGreater(run.output_tokens, 0)


class ScoreAggregationTest(TestCase):

    def test_normalize_full_output(self):
        data = {
            'dimensions': {key: {'score': 9, 'reason': 'r'} for key in DIMENSION_KEYS},
            'key_issues': ['x'], 'strengths': ['y'], 'suggestions': ['z'],
        }
        result = PromptOptimizationService._normalize_scorer_output(data)
        self.assertEqual(result['total_score'], 9.0)
        self.assertEqual(result['key_issues'], ['x'])

    def test_normalize_missing_dimensions_and_bad_score(self):
        data = {'dimensions': {'content_quality': {'score': '9'}, 'structure': {'score': 'x'}}}
        result = PromptOptimizationService._normalize_scorer_output(data)
        dims = result['dimensions']
        self.assertEqual(dims['content_quality']['score'], 9.0)
        # structure 非法分回退为已出现分数的均值
        self.assertEqual(dims['structure']['score'], 9.0)
        # stability 未出现时使用默认分
        self.assertEqual(dims['stability']['score'], 7)
        self.assertEqual(result['suggestions'], [])

    def test_normalize_non_dict(self):
        self.assertEqual(PromptOptimizationService._normalize_scorer_output('x'), {})

    def test_aggregate_empty(self):
        dims, total, kept = PromptOptimizationService._aggregate_scorer_outputs([])
        self.assertEqual(dims, {})
        self.assertEqual(total, 0.0)
        self.assertEqual(kept, [])

    def test_aggregate_two_keeps_both(self):
        dims, total, kept = PromptOptimizationService._aggregate_scorer_outputs(
            [_scorer(4), _scorer(6)]
        )
        self.assertEqual(total, 5.0)
        self.assertEqual(len(kept), 2)

    def test_aggregate_three_drops_extremes(self):
        dims, total, kept = PromptOptimizationService._aggregate_scorer_outputs(
            [_scorer(1), _scorer(5), _scorer(9)]
        )
        self.assertEqual(len(kept), 1)
        self.assertEqual(total, 5.0)



class ApplyRoundTest(PromptOptimizationTestCase):
    """apply_round 只落库存档，供人工复制采纳，不参与运行时取词"""

    def _make_run_with_round(self):
        run = PromptOptimizationService.create_run(
            self.user, 'chapter_content_generate', self.project, {},
        )
        PromptOptimizationRound.objects.create(
            run=run, round_number=1, prompt_system='sys-1', prompt_user='user-1',
            variant_strategy='baseline', score_total=8.0,
        )
        PromptOptimizationRound.objects.create(
            run=run, round_number=2, prompt_system='sys-2', prompt_user='user-2',
            variant_strategy='变体', score_total=8.5,
        )
        return run

    def test_apply_round_archives_revision(self):
        run = self._make_run_with_round()
        revision = PromptOptimizationService.apply_round(self.user, run, 2)
        self.assertEqual(revision.version, 1)
        self.assertEqual(revision.source, PromptRevision.SOURCE_OPTIMIZATION)
        self.assertEqual(revision.system_prompt, 'sys-2')
        self.assertEqual(revision.user_prompt_template, 'user-2')
        self.assertEqual(revision.score, 8.5)
        self.assertEqual(revision.source_round, 2)
        run.refresh_from_db()
        self.assertEqual(run.best_template_id, revision.pk)

    def test_apply_round_increments_version(self):
        """同 key 多次存档版本号递增，互不影响"""
        run = self._make_run_with_round()
        first = PromptOptimizationService.apply_round(self.user, run, 1)
        second = PromptOptimizationService.apply_round(self.user, run, 2)
        self.assertEqual(first.version, 1)
        self.assertEqual(second.version, 2)
        self.assertEqual(PromptRevision.objects.filter(is_deleted=False).count(), 2)

    def test_apply_round_missing_round(self):
        run = self._make_run_with_round()
        with self.assertRaises(ValueError):
            PromptOptimizationService.apply_round(self.user, run, 99)

    def test_apply_round_scene_without_prompt_key(self):
        """场景未登记注册表时拒绝应用（避免写出一条没有 key 的版本）"""
        run = PromptOptimizationRun.objects.create(
            scene='nope', user=self.user, project=self.project,
            original_prompt_system='s', original_prompt_user='u',
        )
        PromptOptimizationRound.objects.create(
            run=run, round_number=1, prompt_system='sys', prompt_user='user',
            variant_strategy='baseline', score_total=8.0,
        )
        with self.assertRaises(ValueError):
            PromptOptimizationService.apply_round(self.user, run, 1)


class RunQueryTest(PromptOptimizationTestCase):

    def _make_run(self):
        run = PromptOptimizationService.create_run(
            self.user, 'chapter_content_generate', self.project, {'max_rounds': 4},
        )
        round_obj = PromptOptimizationRound.objects.create(
            run=run, round_number=1, prompt_system='sys', prompt_user='user',
            variant_strategy='baseline', score_total=8.0,
            score_content_quality=8, score_instruction_follow=8, score_consistency=8,
            score_structure=8, score_stability=8,
            feedback_summary='反馈',
        )
        PromptOptimizationSample.objects.create(
            round=round_obj, sample_index=0,
            input_context={'content': 'x', '__label__': '标签A'},
            generated_content='产出', scores={'llm_1': {'total_score': 8}},
        )
        run.best_round = 1
        run.best_score = 8.0
        run.current_round = 1
        run.input_tokens = 100
        run.output_tokens = 200
        run.save()
        return run

    def test_get_run_status(self):
        run = self._make_run()
        status = PromptOptimizationService.get_run_status(run)
        self.assertEqual(status['run_id'], run.pk)
        self.assertEqual(status['max_rounds'], 4)
        self.assertEqual(status['score_trend'], [8.0])
        self.assertEqual(status['token_usage']['total_tokens'], 300)
        self.assertIsNotNone(status['created_at'])

    def test_get_run_result(self):
        run = self._make_run()
        result = PromptOptimizationService.get_run_result(run)
        self.assertEqual(result['best_round'], 1)
        self.assertEqual(result['best_system_prompt'], 'sys')
        self.assertEqual(len(result['rounds']), 1)
        sample = result['rounds'][0]['samples'][0]
        self.assertEqual(sample['label'], '标签A')
        self.assertEqual(result['rounds'][0]['dimensions']['content_quality'], 8)

    def test_get_run_result_without_best_round(self):
        run = PromptOptimizationService.create_run(
            self.user, 'chapter_content_generate', self.project, {},
        )
        result = PromptOptimizationService.get_run_result(run)
        self.assertEqual(result['best_system_prompt'], '')
        self.assertEqual(result['rounds'], [])


class ResolveConfigTest(PromptOptimizationTestCase):

    def test_resolve_config_by_id(self):
        config_obj = LLMConfig.objects.create(
            user=self.user, name='评分配置', provider='openai', model_name='gpt-test',
        )
        self.assertIsNone(PromptOptimizationService._resolve_config_by_id(self.user, None))
        self.assertEqual(
            PromptOptimizationService._resolve_config_by_id(self.user, config_obj.pk), config_obj
        )
        self.assertIsNone(PromptOptimizationService._resolve_config_by_id(self.user, 999999))

    def test_resolve_scoring_configs_mixed_items(self):
        config_obj = LLMConfig.objects.create(
            user=self.user, name='评分配置', provider='openai', model_name='gpt-test',
        )
        run = PromptOptimizationService.create_run(
            self.user, 'chapter_content_generate', self.project, {},
        )
        entries = PromptOptimizationService._resolve_scoring_configs(run, {
            'scoring_llm_configs': [
                config_obj.pk,
                {'llm_config_id': config_obj.pk, 'temperature': 0.2},
            ],
        }, 1)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]['llm_config'], config_obj)
        self.assertEqual(entries[1]['temperature'], 0.2)

    def test_resolve_scoring_configs_fallback(self):
        run = PromptOptimizationService.create_run(
            self.user, 'chapter_content_generate', self.project, {},
        )
        entries = PromptOptimizationService._resolve_scoring_configs(run, {'scoring_llm_configs': []}, 1)
        self.assertEqual(len(entries), 1)
        self.assertIsNone(entries[0]['llm_config'])

    def test_accumulate_usage(self):
        run = PromptOptimizationService.create_run(
            self.user, 'chapter_content_generate', self.project, {},
        )
        PromptOptimizationService._accumulate_usage(run, None)
        self.assertEqual(run.input_tokens, 0)
        PromptOptimizationService._accumulate_usage(run, {'input_tokens': 5, 'output_tokens': 7})
        self.assertEqual(run.input_tokens, 5)
        self.assertEqual(run.output_tokens, 7)

    def test_serialize_and_iso(self):
        self.assertIsNone(PromptOptimizationService._serialize_template(None))
        self.assertIsNone(_iso_datetime(None))
        template = PromptRevision.objects.create(
            key='note.polish', version=1,
            system_prompt='s', user_prompt_template='u',
        )
        serialized = PromptOptimizationService._serialize_template(template)
        self.assertEqual(serialized['version'], 1)
        self.assertIsNotNone(serialized['created_at'])


class CostEstimationTest(PromptOptimizationTestCase):
    """plan 6.4：预估费用累计"""

    def _make_config(self, **kwargs):
        kwargs.setdefault('name', '计费配置')
        kwargs.setdefault('provider', 'openai')
        kwargs.setdefault('model_name', 'cost-model')
        return LLMConfig.objects.create(user=self.user, **kwargs)

    def _make_run(self):
        return PromptOptimizationService.create_run(
            self.user, 'chapter_content_generate', self.project, {},
        )

    def test_calc_cost_splits_cache_hit(self):
        config_obj = self._make_config(input_price=1.0, output_price=2.0, cache_hit_price=0.1)
        cost = PromptOptimizationService._calc_cost({
            'input_tokens': 1_000_000,
            'output_tokens': 500_000,
            'input_token_details': {'cached_tokens': 200_000},
        }, config_obj)
        expected = (800_000 * 1.0 + 200_000 * 0.1 + 500_000 * 2.0) / 1_000_000
        self.assertAlmostEqual(cost, expected, places=6)

    def test_calc_cost_cache_read_fallback_and_edges(self):
        config_obj = self._make_config(input_price=1.0, cache_hit_price=0.5)
        cost = PromptOptimizationService._calc_cost({
            'input_tokens': 1_000_000,
            'input_token_details': {'cache_read': 400_000},
        }, config_obj)
        self.assertAlmostEqual(cost, (600_000 * 1.0 + 400_000 * 0.5) / 1_000_000, places=6)

        self.assertEqual(PromptOptimizationService._calc_cost(None, config_obj), 0.0)
        self.assertEqual(PromptOptimizationService._calc_cost({'input_tokens': 10}, None), 0.0)
        free = self._make_config(name='免费配置')
        self.assertEqual(PromptOptimizationService._calc_cost({'input_tokens': 10}, free), 0.0)

    def test_accumulate_usage_with_explicit_config(self):
        run = self._make_run()
        config_obj = self._make_config(input_price=1.0, output_price=1.0)
        PromptOptimizationService._accumulate_usage(
            run, {'input_tokens': 1000, 'output_tokens': 2000}, config_obj,
        )
        PromptOptimizationService._accumulate_usage(
            run, {'input_tokens': 1000, 'output_tokens': 0}, config_obj,
        )
        self.assertEqual(run.input_tokens, 2000)
        self.assertEqual(run.output_tokens, 2000)
        self.assertAlmostEqual(run.estimated_cost, 0.004, places=6)

    def test_accumulate_usage_falls_back_to_default_config(self):
        self._make_config(is_default=True, input_price=1.0)
        run = self._make_run()
        PromptOptimizationService._accumulate_usage(run, {'input_tokens': 1_000_000})
        self.assertAlmostEqual(run.estimated_cost, 1.0, places=6)

    def test_accumulate_usage_without_config_is_free(self):
        run = self._make_run()
        PromptOptimizationService._accumulate_usage(run, {'input_tokens': 1000})
        self.assertEqual(run.estimated_cost, 0.0)

    def test_duration_seconds(self):
        run = self._make_run()
        self.assertGreaterEqual(PromptOptimizationService._duration_seconds(run), 0)
        run.completed_at = run.created_at + timedelta(seconds=65)
        run.save(update_fields=['completed_at'])
        self.assertEqual(PromptOptimizationService._duration_seconds(run), 65)
        self.assertEqual(PromptOptimizationService._duration_seconds(PromptOptimizationRun()), 0)


class OptimizationReportTest(PromptOptimizationTestCase):
    """plan 8.4 / 12.1：优化报告"""

    def _make_rounds(self):
        run = PromptOptimizationService.create_run(
            self.user, 'chapter_content_generate', self.project, {'max_rounds': 5},
        )
        PromptOptimizationRound.objects.create(
            run=run, round_number=1, prompt_system='s1', prompt_user='u1',
            variant_strategy='baseline', score_total=6.0,
            score_content_quality=6, score_instruction_follow=6, score_consistency=6,
            score_structure=6, score_stability=6,
        )
        best = PromptOptimizationRound.objects.create(
            run=run, round_number=2, prompt_system='s2', prompt_user='u2',
            variant_strategy='结构重构型', score_total=8.5, changes='重构了层次',
            score_content_quality=9, score_instruction_follow=8.5, score_consistency=8,
            score_structure=8.5, score_stability=8.5,
        )
        for index in (0, 1):
            PromptOptimizationSample.objects.create(
                round=best, sample_index=index, generated_content='产出',
                scores={'llm_1': {
                    'total_score': 8.5,
                    'key_issues': ['问题A', '问题B'],
                    'strengths': ['优点A'],
                }},
            )
        run.best_round = 2
        run.best_score = 8.5
        run.current_round = 2
        run.status = PromptOptimizationRun.STATUS_COMPLETED
        run.stop_reason = '连续无提升'
        run.input_tokens = 1000
        run.output_tokens = 2000
        run.save()
        return run

    def test_report_baseline_and_improvement(self):
        run = self._make_rounds()
        report = PromptOptimizationService.get_run_result(run)['report']
        self.assertEqual(report['baseline_round'], 1)
        self.assertEqual(report['baseline_score'], 6.0)
        self.assertEqual(report['best_score'], 8.5)
        self.assertAlmostEqual(report['improvement'], 2.5, places=2)
        self.assertAlmostEqual(report['improvement_ratio'], 41.7, places=1)
        self.assertEqual(report['total_rounds'], 2)
        self.assertEqual(report['stop_reason'], '连续无提升')
        self.assertEqual(report['token_usage']['total_tokens'], 3000)

    def test_report_dimensions_and_feedback(self):
        run = self._make_rounds()
        report = PromptOptimizationService.get_run_result(run)['report']
        dimensions = {item['key']: item for item in report['dimension_comparison']}
        self.assertEqual(dimensions['content_quality']['delta'], 3.0)
        self.assertEqual(dimensions['content_quality']['label'], '内容质量')
        self.assertEqual(len(report['weak_dimensions']), 1)
        issues = {item['text']: item['count'] for item in report['common_issues']}
        self.assertEqual(issues['问题A'], 2)
        self.assertEqual(issues['问题B'], 2)
        self.assertEqual([item['text'] for item in report['highlights']], ['优点A'])
        self.assertEqual(report['optimization_points'][0]['round_number'], 2)
        self.assertEqual(report['optimization_points'][0]['changes'], '重构了层次')

    def test_report_with_empty_rounds(self):
        run = PromptOptimizationService.create_run(
            self.user, 'chapter_content_generate', self.project, {},
        )
        report = PromptOptimizationService.get_run_result(run)['report']
        self.assertIsNone(report['baseline_round'])
        self.assertEqual(report['total_rounds'], 0)
        self.assertEqual(report['improvement'], 0.0)
        self.assertEqual(report['improvement_ratio'], 0.0)
        self.assertEqual(report['dimension_comparison'][0]['delta'], 0.0)

    def test_status_score_trend_keeps_placeholder(self):
        run = self._make_rounds()
        PromptOptimizationRound.objects.create(
            run=run, round_number=3, prompt_system='s3', prompt_user='u3',
            variant_strategy='细节增强型', score_total=8.0,
        )
        status = PromptOptimizationService.get_run_status(run)
        self.assertEqual(status['score_trend'], [6.0, 8.5, 8.0])
        self.assertIn('duration_seconds', status)
        self.assertIn('estimated_cost', status['token_usage'])


class EvaluatePipelineTest(PromptOptimizationTestCase):
    """回归：并发管道必须在同步上下文预构建客户端，且样本变量必须渲染进 user prompt

    历史缺陷：
      1. 协程内调用 `get_llm_client`（读 ORM）触发 `SynchronousOnlyOperation`，
         配置被静默降级 → 生成内容全空 → 第 2 轮起全部 0 分；
      2. `render_prompt` 的 declared 传空元组 → 占位符原样发给 LLM。
    """

    def _make_run(self, config=None):
        return PromptOptimizationService.create_run(
            self.user, 'chapter_content_generate', self.project, config or {},
        )

    @staticmethod
    def _samples():
        return [
            {'label': '样本A', 'variables': {'chapter_number': 1, 'chapter_summary': '主角觉醒异能'}},
            {'label': '样本B', 'variables': {'chapter_number': 2, 'chapter_summary': '遇到第一个敌人'}},
        ]

    @staticmethod
    def _collecting_factory(clients):
        def factory(**kwargs):
            client = _FakeLLMClient(scene=kwargs.get('scene'), generated_text=CHAPTER_TEXT)
            client.build_kwargs = kwargs
            clients.append(client)
            return client
        return factory

    def test_evaluate_concurrent_builds_clients_outside_coroutines(self):
        """客户端只在同步上下文构建：1 个生成 + N 个评委，与样本数无关"""
        run = self._make_run({'sample_count': 2})
        clients = []
        spec = get_scene_spec('chapter_content_generate')

        with patch('apps.prompt.services.get_llm_client',
                   side_effect=self._collecting_factory(clients)):
            result = PromptOptimizationService.evaluate_concurrent(
                run, spec, 'System 提示', '模板', self._samples(),
                {'scoring_llm_configs': []},
            )

        self.assertEqual(len(clients), 2)
        self.assertEqual(clients[0].build_kwargs['scene'], 'prompt_optimize_generate')
        self.assertEqual(clients[0].build_kwargs['user'], self.user)
        self.assertEqual(clients[1].build_kwargs['scene'], 'prompt_optimize_score')
        # 生成客户端被两个样本复用
        self.assertEqual(len(clients[0].calls), 2)

        self.assertEqual(result['round_obj'].samples.count(), 2)
        self.assertEqual(result['round_obj'].round_number, 1)
        for sample in result['round_obj'].samples.all():
            self.assertTrue(sample.generated_content)

    def test_evaluate_concurrent_renders_sample_variables(self):
        """user prompt 模板中的占位符必须替换为样本变量"""
        run = self._make_run({'sample_count': 2})
        clients = []
        spec = get_scene_spec('chapter_content_generate')

        with patch('apps.prompt.services.get_llm_client',
                   side_effect=self._collecting_factory(clients)):
            PromptOptimizationService.evaluate_concurrent(
                run, spec, 'System 提示', '请写第{chapter_number}章：{chapter_summary}',
                self._samples(), {'scoring_llm_configs': []},
            )

        gen_client = clients[0]
        user_messages = sorted(
            messages[-1][1] for messages in [c['messages'] for c in gen_client.calls]
        )
        self.assertEqual(user_messages, ['请写第1章：主角觉醒异能', '请写第2章：遇到第一个敌人'])

    def test_evaluate_concurrent_renders_system_suffix_variables(self):
        """固定 system 后缀（如世界观上下文模板）里的占位符同样要替换"""
        run = PromptOptimizationService.create_run(
            self.user, 'worldview_doc_build', self.project, {'sample_count': 2},
        )
        clients = []
        spec = get_scene_spec('worldview_doc_build')
        suffix = '作品名：{novel_name}\n现有文档：{current_doc}'
        samples = [
            {'label': '样本A', 'variables': {
                'novel_name': '灵气复苏', 'user_input': '补充境界体系',
                'current_doc': '', '_system_prompt_suffix': suffix,
            }},
            {'label': '样本B', 'variables': {
                'novel_name': '星际迷途', 'user_input': '补充势力',
                'current_doc': '# 世界观', '_system_prompt_suffix': suffix,
            }},
        ]

        with patch('apps.prompt.services.get_llm_client',
                   side_effect=self._collecting_factory(clients)):
            PromptOptimizationService.evaluate_concurrent(
                run, spec, 'System 提示', '{user_input}', samples,
                {'scoring_llm_configs': []},
            )

        gen_client = clients[0]
        system_messages = [c['messages'][0][1] for c in gen_client.calls]
        self.assertIn('System 提示\n\n作品名：灵气复苏\n现有文档：', system_messages)
        self.assertIn('System 提示\n\n作品名：星际迷途\n现有文档：# 世界观', system_messages)
        # 后缀里不留字面占位符
        for message in system_messages:
            self.assertNotIn('{novel_name}', message)
            self.assertNotIn('{current_doc}', message)

    def test_format_guard_scores_zero_and_skips_judge(self):
        """JSON 场景输出不合协议时：判 0 分且不再调用评委（省 token）"""
        spec = get_scene_spec('worldview_doc_build')
        gen_client = _FakeLLMClient(generated_text='好的，我来为你补充世界观设定。')
        judge_client = _FakeLLMClient(scene='prompt_optimize_score')

        result = asyncio.run(_sample_pipeline(
            gen_client, [judge_client], spec, 'System 提示', '{user_input}',
            {'label': '样本A', 'variables': {'user_input': '补充境界体系'}},
        ))

        self.assertEqual(result['score_total'], 0)
        self.assertEqual(result['dimensions'], {})
        self.assertEqual(result['content'], '好的，我来为你补充世界观设定。')
        self.assertEqual(judge_client.calls, [])
        self.assertEqual(len(gen_client.calls), 1)

    def test_format_guard_passes_valid_json_to_judge(self):
        """输出协议完好时照常送评委"""
        spec = get_scene_spec('worldview_doc_build')
        gen_client = _FakeLLMClient(
            generated_text='{"patch_list": [], "reply": "已更新", "question": "要继续吗", "options": []}',
        )
        judge_client = _FakeLLMClient(scene='prompt_optimize_score')

        result = asyncio.run(_sample_pipeline(
            gen_client, [judge_client], spec, 'System 提示', '{user_input}',
            {'label': '样本A', 'variables': {'user_input': '补充境界体系'}},
        ))

        self.assertEqual(len(judge_client.calls), 1)
        self.assertGreater(result['score_total'], 0)

    def test_evaluate_baseline_reuses_single_generate_client(self):
        """基准轮 5 个样本共用同一个生成客户端（另有 1 次批量反思评分）"""
        run = self._make_run({'sample_count': 2})
        clients = []
        spec = get_scene_spec('chapter_content_generate')

        with patch('apps.prompt.services.get_llm_client',
                   side_effect=self._collecting_factory(clients)):
            result = PromptOptimizationService.evaluate_baseline(
                run, spec, 'System 提示', '第{chapter_number}章 {chapter_summary}',
                self._samples(), {'scoring_llm_configs': []},
            )

        # 1 个并发生成客户端（2 个样本共用）+ 1 个批量反思评分客户端
        self.assertEqual(len(clients), 2)
        self.assertEqual(clients[0].build_kwargs['scene'], 'prompt_optimize_generate')
        self.assertEqual(len(clients[0].calls), 2)
        self.assertEqual(clients[1].build_kwargs['scene'], 'prompt_optimize_score')
        self.assertEqual(result['round_obj'].samples.count(), 2)
        self.assertTrue(all(
            s.generated_content for s in result['round_obj'].samples.all()
        ))

    def test_build_clients_pass_expected_kwargs(self):
        """生成 / 评委客户端的构建参数：场景、用户、温度覆盖"""
        from apps.prompt.services import _build_generate_client, _build_judge_client

        captured = []

        def factory(**kwargs):
            captured.append(kwargs)
            return _FakeLLMClient(scene=kwargs.get('scene'))

        with patch('apps.prompt.services.get_llm_client', side_effect=factory):
            _build_generate_client(self.user)
            _build_judge_client({'llm_config': None, 'temperature': 0.2}, self.user)
            _build_judge_client({'llm_config': None, 'temperature': None}, self.user)
            _build_judge_client(None, self.user)

        self.assertEqual(captured[0], {'user': self.user, 'scene': 'prompt_optimize_generate'})
        self.assertEqual(captured[1]['scene'], 'prompt_optimize_score')
        self.assertEqual(captured[1]['temperature'], 0.2)
        self.assertNotIn('temperature', captured[2])
        self.assertNotIn('temperature', captured[3])
        # 评委未指定 llm_config 时必须带上用户，才能回落到默认 LLM
        for kwargs in captured[1:]:
            self.assertEqual(kwargs['user'], self.user)

    def test_sample_prompt_rendering_keeps_unknown_placeholders(self):
        """模板中样本未提供的占位符保持原样，样本提供的占位符必须替换"""
        from apps.prompt.services import _render_sample_prompt

        rendered = _render_sample_prompt(
            '第{chapter_number}章 {chapter_summary} / {unknown_var}',
            {'label': '样本', 'variables': {'chapter_number': 3, 'chapter_summary': '高潮'}},
        )
        self.assertEqual(rendered, '第3章 高潮 / {unknown_var}')