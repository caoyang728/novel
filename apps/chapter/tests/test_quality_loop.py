"""
chapter 章节内部流程测试（角色状态提取 + 质量闭环）

覆盖 services 层在生成过程中调用的内部处理链路：
- 角色状态合并提取 `ChapterStateService.extract_and_update_character_states` 及其子方法
  （状态更新 / 新角色 / 时间线事件 / 角色轨迹 / 章节故事时间）
- 单章质量闭环 `ChapterQualityService.audit_chapter` / `should_fix` / `_apply_fix` /
  `fix_single_chapter` / `auto_verify_fix_loop` / `auto_rewrite_loop`

运行命令:
    docker compose exec django python manage.py test apps.chapter.tests.test_quality_loop --keepdb
"""
from unittest.mock import patch

from apps.characters.models import Character, CharacterTrajectory
from apps.timeline.models import TimelineEvent
from apps.chapter.services import ChapterQualityService, ChapterStateService
from agent.llm_client import LLMResponse

from apps.chapter.tests.base import (
    _FakeLLMClient, _ChapterViewTestCase,
)


class ExtractCharacterStatesTest(_ChapterViewTestCase):
    """extract_and_update_character_states 合并提取链路"""

    @patch('apps.chapter.services.get_llm_client')
    def test_no_characters_skips_llm(self, mock_get):
        result = ChapterStateService.extract_and_update_character_states(
            self.project, '正文', self.user, chapter=self.chapter,
        )
        self.assertIsNone(result)
        mock_get.assert_not_called()

    @patch.object(ChapterStateService, '_fallback_state_only_extract')
    @patch('apps.chapter.services.get_llm_client')
    def test_non_dict_result_falls_back(self, mock_get, mock_fallback):
        Character.objects.create(project=self.project, name='林风')
        mock_get.return_value = _FakeLLMClient(
            invoke_result=LLMResponse(type='json', data=None, raw_content='[...]'),
        )

        ChapterStateService.extract_and_update_character_states(
            self.project, '正文', self.user, chapter=self.chapter,
        )

        mock_fallback.assert_called_once()

    @patch('apps.chapter.services.get_llm_client')
    def test_full_extraction_creates_records(self, mock_get):
        Character.objects.create(project=self.project, name='林风')
        payload = {
            'state_updates': [
                {'character_name': '林风', 'updates': {
                    'current_location': '青云城', 'power_level': '',
                    'faction': '', 'identity': '', 'emotional_state': '坚定',
                    'physical_state': '', 'relationship_changes': '',
                    'ability_progress': '', 'key_events': [],
                }},
            ],
            'new_characters': [
                {'name': '苏瑶', 'role_type': '女主', 'gender': '女', 'age': 0,
                 'identity': '剑修', 'faction': '', 'tagline': '', 'content': '',
                 'relationships': [], 'summary': '本章初登场'},
            ],
            'timeline_events': [
                {'title': '初入青云', 'description': '入门', 'location': '青云城',
                 'characters': ['林风', '苏瑶'], 'event_type': 'main',
                 'start_year': 1, 'start_month': 0, 'end_year': 0, 'end_month': 0,
                 'is_time_estimated': True},
            ],
            'current_story_time': {'year': 1, 'month': 3},
        }
        mock_get.return_value = _FakeLLMClient(
            invoke_result=LLMResponse(type='json', data=payload, raw_content='{}'),
        )

        ChapterStateService.extract_and_update_character_states(
            self.project, '正文内容', self.user, chapter=self.chapter,
        )

        lin = Character.objects.get(project=self.project, name='林风')
        self.assertEqual(lin.dynamic_states.get('current_location'), '青云城')
        self.assertTrue(Character.objects.filter(project=self.project, name='苏瑶').exists())
        self.assertTrue(TimelineEvent.objects.filter(project=self.project, title='初入青云').exists())
        self.assertTrue(CharacterTrajectory.objects.filter(project=self.project, character=lin).exists())

    @patch('apps.chapter.services.get_llm_client')
    def test_exception_is_swallowed(self, mock_get):
        Character.objects.create(project=self.project, name='林风')
        mock_get.side_effect = RuntimeError('boom')

        # 非致命：不抛异常
        ChapterStateService.extract_and_update_character_states(
            self.project, '正文', self.user, chapter=self.chapter,
        )


class CharacterStateSubMethodsTest(_ChapterViewTestCase):
    """_fallback_state_only_extract / _process_* / _create_* / _update_* 分支"""

    def test_fallback_from_parsed_list(self):
        char = Character.objects.create(project=self.project, name='林风')
        ChapterStateService._fallback_state_only_extract(
            [{'character_name': '林风', 'updates': {'mood': '紧张'}}],
            [char], '[{"character_name":"林风"}]', self.project,
        )
        char.refresh_from_db()
        self.assertEqual(char.dynamic_states.get('mood'), '紧张')

    @patch('apps.chapter.services.safe_parse_json',
           return_value=[{'character_name': '林风', 'updates': {'mood': '平静'}}])
    def test_fallback_from_text_array(self, mock_parse):
        """文本中提取到数组形式旧数据时执行状态更新"""
        char = Character.objects.create(project=self.project, name='林风')
        ChapterStateService._fallback_state_only_extract(
            None, [char],
            '[{"character_name": "林风", "updates": {"mood": "平静"}}]',
            self.project,
        )
        char.refresh_from_db()
        self.assertEqual(char.dynamic_states.get('mood'), '平静')

    def test_fallback_text_without_list_returns_silently(self):
        """文本中仅能解析出非数组数据时直接返回，不更新状态"""
        char = Character.objects.create(project=self.project, name='林风')
        ChapterStateService._fallback_state_only_extract(
            None, [char], '[{"character_name": "林风"}]', self.project,
        )
        char.refresh_from_db()
        self.assertEqual(char.dynamic_states, {})

    def test_fallback_unparseable_returns_silently(self):
        # 不可解析文本 + parsed 非列表 → 直接返回，无异常
        ChapterStateService._fallback_state_only_extract(None, [], 'no json here', self.project)

    def test_process_state_updates_skips_invalid(self):
        char = Character.objects.create(project=self.project, name='林风')
        ChapterStateService._process_state_updates([
            {'character_name': '', 'updates': {'a': 1}},       # 无名字
            {'character_name': '林风', 'updates': {}},          # 无更新
            {'character_name': '不存在', 'updates': {'a': 1}},  # 角色不存在
            {'character_name': '林风', 'updates': {'level': 5}},
        ], [char], self.project)
        char.refresh_from_db()
        self.assertEqual(char.dynamic_states, {'level': 5})

    def test_process_new_characters_skips_duplicates_and_invalid(self):
        Character.objects.create(project=self.project, name='林风')
        ChapterStateService._process_new_characters([
            'not-a-dict',
            {'name': ''},
            {'name': '林风'},
            {'name': '苏瑶', 'role_type': '女主', 'identity': '剑修'},
        ], self.project, self.chapter)
        self.assertTrue(Character.objects.filter(project=self.project, name='苏瑶').exists())
        self.assertEqual(Character.objects.filter(project=self.project).count(), 2)

    def test_process_timeline_events_skips_invalid(self):
        char = Character.objects.create(project=self.project, name='林风')
        ChapterStateService._process_timeline_events([
            'not-a-dict',
            {'title': ''},
            {'title': '事件一', 'characters': ['林风', '未知'], 'start_year': 2},
        ], self.project, self.chapter, [char])
        ev = TimelineEvent.objects.get(project=self.project, title='事件一')
        self.assertEqual(list(ev.characters.values_list('name', flat=True)), ['林风'])

    def test_create_character_trajectories(self):
        char = Character.objects.create(project=self.project, name='林风')
        ChapterStateService._create_character_trajectories(
            [{'character_name': '林风', 'updates': {
                'current_location': '青云城', 'emotional_state': '坚定',
                'key_events': ['入门'], 'power_level': '练气',
            }}],
            self.project, self.chapter, [char], {'year': 3, 'month': 5},
        )
        traj = CharacterTrajectory.objects.get(character=char)
        self.assertEqual(traj.start_time, '开元3年5月')
        self.assertEqual(traj.order, 1)
        self.assertIn('所在地：青云城', traj.details['summary'])

    def test_create_character_trajectories_skips_unknown(self):
        ChapterStateService._create_character_trajectories(
            [{'character_name': ''}, {'character_name': '未知'}],
            self.project, self.chapter, [], None,
        )
        self.assertFalse(CharacterTrajectory.objects.exists())


class ChapterQualityLoopTest(_ChapterViewTestCase):
    """audit_chapter / should_fix / _apply_fix / auto_verify_fix_loop 分支"""

    def _info(self):
        return {'chapter_number': 1, 'title': '第1章', 'summary': '概述'}

    # ---------- _dimension_scores ----------

    def test_dimension_scores_supports_both_shapes(self):
        """兼容 {dim: {score: N}} 与 {dim: N} 两种结构，非数值项丢弃"""
        scores = {'logic': {'score': 80}, 'plot': 70, 'bad': 'x', 'none': None}
        self.assertEqual(
            ChapterQualityService._dimension_scores(scores),
            {'logic': 80.0, 'plot': 70.0},
        )

    def test_dimension_scores_non_dict_returns_empty(self):
        self.assertEqual(ChapterQualityService._dimension_scores(None), {})
        self.assertEqual(ChapterQualityService._dimension_scores([]), {})

    # ---------- _normalize_audit ----------

    def test_normalize_audit_fills_average_from_dimensions(self):
        """缺 average 时按各维度均值兜底，并过滤非 dict 的 issue"""
        result = ChapterQualityService._normalize_audit({
            'scores': {'logic': {'score': 80}, 'plot': {'score': 70}},
            'issues': [{'type': 'logic'}, 'bad', None],
        })
        self.assertEqual(result['average'], 75.0)
        self.assertEqual(result['issues'], [{'type': 'logic'}])
        self.assertEqual(result['low_dimensions'], [])

    def test_normalize_audit_keeps_explicit_average_and_low_dims(self):
        result = ChapterQualityService._normalize_audit({
            'scores': {}, 'average': 88.5, 'low_dimensions': ['plot'], 'issues': [],
        })
        self.assertEqual(result['average'], 88.5)
        self.assertEqual(result['low_dimensions'], ['plot'])

    def test_normalize_audit_empty_scores_average_zero(self):
        result = ChapterQualityService._normalize_audit({})
        self.assertEqual(result['average'], 0)
        self.assertEqual(result['scores'], {})

    # ---------- should_fix ----------

    def test_should_fix_skips_when_audit_failed(self):
        need_fix, reason = ChapterQualityService.should_fix({'score_failed': True})
        self.assertFalse(need_fix)
        self.assertIn('审核失败', reason)

    def test_should_fix_word_count_shortcut(self):
        need_fix, reason = ChapterQualityService.should_fix({'low_dimensions': ['word_count']})
        self.assertTrue(need_fix)
        self.assertIn('字数不足', reason)

    def test_should_fix_triggers_on_low_average(self):
        need_fix, reason = ChapterQualityService.should_fix({
            'average': 60, 'scores': {}, 'issues': [],
        })
        self.assertTrue(need_fix)
        self.assertIn('综合评分', reason)

    def test_should_fix_triggers_on_dimension_floor(self):
        """总分达标但单维度塌陷，仍要修复"""
        need_fix, reason = ChapterQualityService.should_fix({
            'average': 90, 'scores': {'logic': {'score': 50}}, 'issues': [],
        })
        self.assertTrue(need_fix)
        self.assertIn('单维度', reason)

    def test_should_fix_triggers_on_multiple_low_dims(self):
        """无单维塌陷，但低分维度数量达阈值，仍要修复"""
        need_fix, reason = ChapterQualityService.should_fix({
            'average': 90,
            'scores': {'logic': {'score': 68}, 'plot': {'score': 65}},
            'issues': [],
        })
        self.assertTrue(need_fix)
        self.assertIn('低分维度', reason)

    def test_should_fix_triggers_on_high_severity_issue(self):
        need_fix, reason = ChapterQualityService.should_fix({
            'average': 95, 'scores': {}, 'issues': [{'severity': 'high'}],
        })
        self.assertTrue(need_fix)
        self.assertIn('高优先级问题', reason)

    def test_should_fix_passes_when_all_clear(self):
        need_fix, reason = ChapterQualityService.should_fix({
            'average': 95,
            'scores': {'logic': {'score': 90}, 'plot': {'score': 88}},
            'issues': [{'severity': 'low'}],
        })
        self.assertFalse(need_fix)
        self.assertEqual(reason, '')

    def test_should_fix_handles_none(self):
        self.assertEqual(ChapterQualityService.should_fix(None), (False, ''))

    # ---------- build_audit_input_vars ----------

    def test_build_audit_input_vars_fills_next_and_characters(self):
        """未显式传下一章/角色时自动补全（含无下一章兜底）"""
        Character.objects.create(project=self.project, name='林风', tagline='主角')
        self._new_chapter(chapter_number=2, title='第2章', summary='后续概述')

        vars_ = ChapterQualityService.build_audit_input_vars(
            self.volume, 1, '第1章', '正文',
        )

        self.assertEqual(vars_['next_chapter_summary'], '后续概述')
        self.assertIn('林风', vars_['related_characters'])
        self.assertIn('开篇', vars_['prev_chapter_content'])

    def test_build_audit_input_vars_volume_end_fallback(self):
        """卷末无下一章时给兜底文案"""
        vars_ = ChapterQualityService.build_audit_input_vars(
            self.volume, 1, '第1章', '正文', prev_content='上章末尾',
        )
        self.assertEqual(vars_['next_chapter_summary'], '（本章为卷末，无下一章）')
        self.assertEqual(vars_['prev_chapter_content'], '上章末尾')

    # ---------- audit_chapter ----------

    def test_audit_chapter_empty_content_returns_perfect(self):
        result = ChapterQualityService.audit_chapter(
            self.volume, self._info(), '', user=self.user, project=self.project,
        )
        self.assertEqual(result['average'], 100)
        self.assertEqual(result['issues'], [])

    def test_audit_chapter_short_content_marks_word_count(self):
        """字数不足时不调 LLM，直接标 word_count 低分"""
        result = ChapterQualityService.audit_chapter(
            self.volume, self._info(), '太短', user=self.user, project=self.project,
            min_words=3000,
        )
        self.assertEqual(result['average'], 0)
        self.assertEqual(result['low_dimensions'], ['word_count'])
        self.assertIn('word_count', result['suggestions'])

    @patch('apps.chapter.services.get_llm_client')
    def test_audit_chapter_success_normalizes(self, mock_get):
        mock_get.return_value = _FakeLLMClient(
            invoke_result=LLMResponse(
                type='json',
                data={'scores': {'logic': {'score': 82}}, 'average': 82.0,
                      'low_dimensions': [], 'issues': [{'type': 'logic'}]},
                raw_content='{}',
            ),
        )
        result = ChapterQualityService.audit_chapter(
            self.volume, self._info(), '正文' * 10, user=self.user, project=self.project,
            min_words=1,
        )
        self.assertEqual(result['average'], 82.0)
        self.assertEqual(result['issues'], [{'type': 'logic'}])

    @patch('apps.chapter.services.get_llm_client')
    def test_audit_chapter_non_dict_retries_then_marks_failed(self, mock_get):
        """返回非 dict 时重试耗尽 → score_failed，跳过质量门槛"""
        mock_get.return_value = _FakeLLMClient(
            invoke_result=LLMResponse(type='json', data=None, raw_content='bad'),
        )
        result = ChapterQualityService.audit_chapter(
            self.volume, self._info(), '正文' * 10, user=self.user, project=self.project,
            min_words=1, max_retries=1,
        )
        self.assertTrue(result['score_failed'])
        self.assertEqual(mock_get.call_count, 2)

    @patch('apps.chapter.services.get_llm_client')
    def test_audit_chapter_exception_retries_then_failed(self, mock_get):
        mock_get.return_value = _FakeLLMClient(invoke_error=RuntimeError('boom'))
        result = ChapterQualityService.audit_chapter(
            self.volume, self._info(), '正文' * 10, user=self.user, project=self.project,
            min_words=1, max_retries=1,
        )
        self.assertTrue(result['score_failed'])
        self.assertEqual(mock_get.call_count, 2)

    # ---------- auto_verify_fix_loop ----------

    @patch.object(ChapterQualityService, 'audit_chapter',
                  return_value={'average': 95, 'scores': {}, 'issues': []})
    def test_auto_verify_fix_loop_passes_without_fix(self, _audit):
        content, score_info = ChapterQualityService.auto_verify_fix_loop(
            self.volume, '正文', self._info(), max_loops=2,
        )
        self.assertEqual(content, '正文')
        self.assertEqual(score_info['average'], 95)
        self.assertEqual(_audit.call_count, 1)

    @patch.object(ChapterQualityService, '_apply_fix', return_value='修复后的正文')
    @patch.object(ChapterQualityService, 'audit_chapter')
    def test_auto_verify_fix_loop_applies_fix_and_reaudits(self, mock_audit, _fix):
        """初检不合格 → 修复 → 全文复验（共 2 次审核）"""
        mock_audit.side_effect = [
            {'average': 50, 'scores': {}, 'issues': [{'severity': 'high'}]},
            {'average': 92, 'scores': {}, 'issues': []},
        ]
        content, score_info = ChapterQualityService.auto_verify_fix_loop(
            self.volume, '原始', self._info(), max_loops=2,
        )
        self.assertEqual(content, '修复后的正文')
        self.assertEqual(score_info['average'], 92)
        self.assertEqual(mock_audit.call_count, 2)

    @patch.object(ChapterQualityService, '_apply_fix', return_value='')
    @patch.object(ChapterQualityService, 'audit_chapter',
                  return_value={'average': 50, 'scores': {}, 'issues': [{'severity': 'high'}]})
    def test_auto_verify_fix_loop_keeps_content_when_fix_empty(self, _audit, _fix):
        content, _score = ChapterQualityService.auto_verify_fix_loop(
            self.volume, '原始', self._info(), max_loops=2,
        )
        self.assertEqual(content, '原始')
        self.assertEqual(_audit.call_count, 1)

    @patch.object(ChapterQualityService, 'audit_chapter',
                  return_value={'score_failed': True, 'average': None, 'issues': []})
    def test_auto_verify_fix_loop_stops_on_audit_failed(self, _audit):
        content, score_info = ChapterQualityService.auto_verify_fix_loop(
            self.volume, '正文', self._info(), max_loops=2,
        )
        self.assertEqual(content, '正文')
        self.assertTrue(score_info['score_failed'])
        self.assertEqual(_audit.call_count, 1)

    def test_auto_verify_fix_loop_empty_content_short_circuits(self):
        content, score_info = ChapterQualityService.auto_verify_fix_loop(
            self.volume, '', self._info(), max_loops=2,
        )
        self.assertEqual(content, '')
        self.assertEqual(score_info, {})

    # ---------- _apply_fix ----------

    @patch.object(ChapterQualityService, 'auto_rewrite_loop', return_value='扩写后')
    def test_apply_fix_word_count_uses_rewrite(self, _rewrite):
        result = ChapterQualityService._apply_fix(
            self.volume, self._info(), '原始',
            {'low_dimensions': ['word_count']}, user=self.user, project=self.project,
        )
        self.assertEqual(result, '扩写后')
        _rewrite.assert_called_once()

    def test_apply_fix_without_issues_returns_empty(self):
        result = ChapterQualityService._apply_fix(
            self.volume, self._info(), '原始',
            {'low_dimensions': [], 'issues': []}, user=self.user, project=self.project,
        )
        self.assertEqual(result, '')

    @patch.object(ChapterQualityService, 'fix_single_chapter', return_value='定向修复后')
    def test_apply_fix_with_issues_uses_fix(self, _fix):
        result = ChapterQualityService._apply_fix(
            self.volume, self._info(), '原始',
            {'low_dimensions': [], 'issues': [{'type': 'logic', 'severity': 'high',
                                               'description': '漏洞', 'suggestion': '补铺垫'}]},
            user=self.user, project=self.project,
        )
        self.assertEqual(result, '定向修复后')

    @patch.object(ChapterQualityService, 'fix_single_chapter', side_effect=RuntimeError('boom'))
    def test_apply_fix_error_returns_empty(self, _fix):
        result = ChapterQualityService._apply_fix(
            self.volume, self._info(), '原始',
            {'low_dimensions': [], 'issues': [{'type': 'logic', 'description': '漏洞'}]},
            user=self.user, project=self.project,
        )
        self.assertEqual(result, '')

    # ---------- fix_single_chapter ----------

    @patch('apps.chapter.services.get_llm_client')
    def test_fix_single_chapter_returns_text(self, mock_get):
        mock_get.return_value = _FakeLLMClient(
            invoke_result=LLMResponse(type='text', data='修复后', raw_content='修复后'),
        )
        self.assertEqual(
            ChapterQualityService.fix_single_chapter(self.volume, 1, '第1章', '正文', '问题'),
            '修复后',
        )


class SingleChapterHelpersTest(_ChapterViewTestCase):
    """auto_rewrite_loop（单章版）分支"""

    def _chapter_info(self):
        return {'chapter_number': 1, 'title': '第1章', 'summary': '概述'}

    @patch('apps.chapter.services.get_llm_client')
    def test_auto_rewrite_loop_rewrites_low_score(self, mock_get):
        """低分章节触发重写，返回重写后的纯文本"""
        mock_get.return_value = _FakeLLMClient(
            invoke_result=LLMResponse(type='text', data='重写后的正文', raw_content='重写后的正文'),
        )
        score_info = {
            'average': 50,
            'low_dimensions': ['word_count'],
            'suggestions': {'word_count': '扩写'},
        }

        result = ChapterQualityService.auto_rewrite_loop(
            self.volume, '原始正文', self._chapter_info(), score_info,
            max_loops=1, user=self.user, project=self.project, system_text='系统提示',
        )

        self.assertEqual(result, '重写后的正文')

    @patch('apps.chapter.services.get_llm_client')
    def test_auto_rewrite_loop_default_hint_and_empty_result(self, mock_get):
        """低分维度无建议时使用默认提示；重写返回空内容时保留原文"""
        mock_get.return_value = _FakeLLMClient(
            invoke_result=LLMResponse(type='text', data='', raw_content=''),
        )
        result = ChapterQualityService.auto_rewrite_loop(
            self.volume, '原始', self._chapter_info(),
            {'average': 10, 'low_dimensions': ['logic'], 'suggestions': {}},
            max_loops=1, user=self.user, project=self.project, system_text='S',
        )
        self.assertEqual(result, '原始')

    @patch('apps.chapter.services.get_llm_client')
    def test_auto_rewrite_loop_error_keeps_content(self, mock_get):
        mock_get.return_value = _FakeLLMClient(invoke_error=RuntimeError('boom'))
        result = ChapterQualityService.auto_rewrite_loop(
            self.volume, '原始', self._chapter_info(),
            {'average': 10, 'low_dimensions': [], 'suggestions': {}},
            max_loops=1, user=self.user, project=self.project, system_text='S',
        )
        self.assertEqual(result, '原始')

    @patch('apps.chapter.services.get_llm_client')
    def test_auto_rewrite_loop_skips_when_pass(self, mock_get):
        """评分达标时跳过重写"""
        mock_get.return_value = _FakeLLMClient(
            invoke_result=LLMResponse(type='text', data='不应被使用', raw_content='不应被使用'),
        )

        result = ChapterQualityService.auto_rewrite_loop(
            self.volume, '原始正文', self._chapter_info(), {'average': 95, 'low_dimensions': []},
            max_loops=1, user=self.user, project=self.project, system_text='系统提示',
        )

        self.assertEqual(result, '原始正文')
        mock_get.assert_not_called()
