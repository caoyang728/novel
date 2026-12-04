"""场景注册表 / 样本抽取 / 程序化检查 / 模板渲染测试"""
from django.test import SimpleTestCase, TestCase

from apps.chapter.models import ChapterList
from apps.note.models import Note
from apps.outline.prompts import (
    OUTLINE_GENRE_SKELETONS_DICT,
    build_outline_genre_guide,
)
from apps.project.models import ProjectList
from apps.prompt import samples, scenes
from apps.prompt.rendering import render_prompt
from apps.prompt.services import _check_json_output, build_messages
from apps.prompt.tests.base import PromptOptimizationTestCase
from apps.prompt.registry import PROMPT_REGISTRY
from apps.volume.tests.factory import make_volume
from apps.worldview.prompts import (
    WORLDVIEW_GENRE_SKELETONS_DICT,
    build_worldview_genre_guide,
)


class RenderPromptTest(TestCase):
    """render_prompt 统一渲染测试（替代原 render_prompt_text）"""

    def test_replaces_known_placeholder(self):
        text = render_prompt('你好 {name}，欢迎', {'name': '世界'}, declared=('name',))
        self.assertEqual(text, '你好 世界，欢迎')

    def test_unknown_placeholder_kept(self):
        text = render_prompt('{missing} 保留', {}, declared=())
        self.assertEqual(text, '{missing} 保留')

    def test_unescaped_curly_braces_preserved(self):
        """JSON 示例 {{\"key\": ...}} 还原为字面花括号"""
        text = render_prompt('{{"title": "{name}"}}', {'name': 'x'}, declared=('name',))
        self.assertEqual(text, '{"title": "x"}')

    def test_none_value_becomes_empty(self):
        """build_messages 将 None 值转为空字符串"""
        messages = build_messages('sys {a}', 'user {b}', {'a': None, 'b': 2})
        self.assertEqual(messages, [('system', 'sys '), ('user', 'user 2')])

    def test_build_messages_returns_system_and_user(self):
        messages = build_messages('sys {a}', 'user {b}', {'a': 1, 'b': 2})
        self.assertEqual(messages, [('system', 'sys 1'), ('user', 'user 2')])


class SceneRegistryTest(TestCase):

    def test_supported_scene_keys(self):
        self.assertIn('chapter_content_generate', scenes.supported_scene_keys())
        self.assertTrue(scenes.is_supported('note_polish'))
        self.assertFalse(scenes.is_supported('unknown_scene'))

    def test_get_scene_spec(self):
        spec = scenes.get_scene_spec('chapter_content_generate')
        self.assertEqual(spec.response_format, 'text')
        self.assertEqual(spec.word_count_field, 'min_words_per_chapter')
        self.assertIsNone(scenes.get_scene_spec('nope'))


class ScenePromptKeyMappingTest(TestCase):
    """场景 → 提示词注册表 key 的映射一致性

    放在 `apps.prompt` 的优化场景侧而非注册表侧，避免注册表反向依赖优化模块。
    """

    def test_all_scene_specs_declare_prompt_key(self):
        """已登记场景必须填 prompt_key —— 防止漏填后取不到提示词（详情页显示为空）"""
        missing = [key for key, spec in scenes.SCENE_SPECS.items() if not spec.prompt_key]
        self.assertEqual(missing, [])

    def test_prompt_key_exists_in_registry(self):
        for scene_key, spec in scenes.SCENE_SPECS.items():
            with self.subTest(scene=scene_key):
                self.assertIn(spec.prompt_key, PROMPT_REGISTRY)

    def test_prompt_key_app_matches_scene_owner(self):
        """注册表 key 的 app 前缀须与场景归属一致，避免张冠李戴"""
        for scene_key, spec in scenes.SCENE_SPECS.items():
            with self.subTest(scene=scene_key):
                self.assertEqual(spec.prompt_key.split('.')[0], scene_key.split('_')[0])


class SamplesTest(PromptOptimizationTestCase):

    def test_evenly_pick(self):
        self.assertEqual(samples.evenly_pick([], 3), [])
        self.assertEqual(samples.evenly_pick([1, 2], 5), [1, 2])
        self.assertEqual(len(samples.evenly_pick(list(range(10)), 3)), 3)

    def test_select_samples(self):
        self.assertEqual(samples.select_samples([1, 2, 3], 0), [])
        self.assertEqual(samples.select_samples([1, 2, 3], 2), [1, 3])

    def test_build_chapter_content_candidates(self):
        candidates = samples.build_candidates(self.project, 'chapter_content_generate')
        self.assertEqual(len(candidates), 3)
        variables = candidates[0]['variables']
        self.assertEqual(variables['min_words_per_chapter'], 3000)
        self.assertIn('第1章', candidates[0]['label'])
        # 第三章为卷末
        self.assertIn('卷末', candidates[2]['variables']['next_chapters_context'])

    def test_build_volume_single_candidates(self):
        candidates = samples.build_candidates(self.project, 'volume_single_generate')
        self.assertEqual(len(candidates), 1)
        variables = candidates[0]['variables']
        self.assertEqual(variables['start_chapter'], 1)
        self.assertEqual(variables['end_chapter'], 3)
        self.assertIn('第一卷', variables['previous_volume_context'])

    def test_build_note_polish_candidates(self):
        Note.objects.create(user=self.user, project=self.project, title='', content='草稿内容')
        Note.objects.create(user=self.user, project=self.project, title='', content='   ')
        candidates = samples.build_candidates(self.project, 'note_polish')
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]['variables']['content'], '草稿内容')

    def test_build_candidates_unknown_scene(self):
        self.assertEqual(samples.build_candidates(self.project, 'nope'), [])

    def test_build_candidates_without_project(self):
        self.assertEqual(samples.build_candidates(None, 'note_polish'), [])

    def test_chapter_without_summary_skipped(self):
        ChapterList.objects.create(
            volume=self.volume, chapter_number=4, title='第4章', summary='', content='',
        )
        candidates = samples.build_candidates(self.project, 'chapter_content_generate')
        self.assertEqual(len(candidates), 3)

    def test_build_volume_single_without_volumes(self):
        empty_project = ProjectList.objects.create(user=self.user, title='无卷项目')
        self.assertEqual(
            samples.build_candidates(empty_project, 'volume_single_generate'), []
        )

    def test_build_volume_single_multiple_volumes(self):
        make_volume(
            self.project, self.outline, version=1, volume_number=2,
            title='第二卷', summary='第二卷摘要', content='第二卷大纲', chapter_count=2,
        )
        candidates = samples.build_candidates(self.project, 'volume_single_generate')
        self.assertEqual(len(candidates), 2)
        self.assertIn('上一卷', candidates[1]['variables']['previous_volume_context'])
        self.assertEqual(candidates[1]['variables']['start_chapter'], 4)


class WorldviewFixedVariablesTest(PromptOptimizationTestCase):
    """世界观「固定段」变量的注入（层3 题材约束层）

    层3 与项目题材绑定、不参与优化，因此既不能要求测试样例手填，
    也不能在评测时留成字面 `{genre_guide}`。
    """

    def test_project_sampling_includes_genre_guide(self):
        candidates = samples.build_candidates(self.project, 'worldview_doc_build')
        self.assertEqual(len(candidates), 1)
        variables = candidates[0]['variables']
        self.assertEqual(
            variables['genre_guide'],
            build_worldview_genre_guide(self.project.genre or 'general'),
        )

    def test_genre_guide_falls_back_to_general(self):
        """未知/空题材回退 general，不抛异常"""
        self.assertEqual(
            build_worldview_genre_guide('not/exist'),
            WORLDVIEW_GENRE_SKELETONS_DICT['general'],
        )

    def test_test_set_candidates_auto_inject_genre_guide(self):
        """测试集样例未提供 genre_guide 时按项目题材自动注入"""
        candidates = samples.build_candidates_from_test_set(
            'worldview.doc_build', project=self.project,
        )
        self.assertTrue(len(candidates) >= 3)
        expected = build_worldview_genre_guide(self.project.genre or 'general')
        for candidate in candidates:
            self.assertEqual(candidate['variables']['genre_guide'], expected)
            # 固定段（层2+层3+层4）同时注入，供生成/评分拼接完整 system
            self.assertIn('{genre_guide}', candidate['variables']['_system_prompt_suffix'])

    def test_test_set_candidates_keep_sample_provided_genre_guide(self):
        """样例显式提供 genre_guide 时以样例为准（可按题材差异化评测）"""
        from apps.prompt.models import PromptTestSample

        PromptTestSample.objects.filter(key='worldview.doc_build').update(
            input_variables={'novel_name': '星际迷途', 'genre_guide': '自定义题材骨架'},
        )
        candidates = samples.build_candidates_from_test_set(
            'worldview.doc_build', project=self.project,
        )
        self.assertEqual(candidates[0]['variables']['genre_guide'], '自定义题材骨架')

    def test_test_set_candidates_without_project(self):
        """未传 project 时不注入（保持旧行为，不报错）"""
        candidates = samples.build_candidates_from_test_set('worldview.doc_build')
        self.assertNotIn('genre_guide', candidates[0]['variables'])


class OutlineFixedVariablesTest(PromptOptimizationTestCase):
    """大纲「固定段」变量的注入（层3 题材约束层）

    与世界观同构：层3 与项目题材绑定、不参与优化，因此既不能要求测试样例手填，
    也不能在评测时留成字面 `{genre_guide}`。
    """

    def test_project_sampling_includes_genre_guide(self):
        candidates = samples.build_candidates(self.project, 'outline_build')
        self.assertEqual(len(candidates), 1)
        self.assertEqual(
            candidates[0]['variables']['genre_guide'],
            build_outline_genre_guide(self.project.genre or 'general'),
        )

    def test_auto_fixed_variables_injects_genre_guide(self):
        """测试集样例未提供 genre_guide 时按项目题材自动注入"""
        self.assertEqual(
            samples._auto_fixed_variables('outline.build', self.project),
            {'genre_guide': build_outline_genre_guide(self.project.genre or 'general')},
        )

    def test_auto_fixed_variables_without_project(self):
        self.assertEqual(samples._auto_fixed_variables('outline.build', None), {})

    def test_genre_guide_falls_back_to_general(self):
        """未知题材回退 general，不抛异常"""
        self.assertEqual(
            build_outline_genre_guide('not/exist'),
            OUTLINE_GENRE_SKELETONS_DICT['general'],
        )


class JsonOutputGuardTest(SimpleTestCase):
    """优化评测的 JSON 输出格式守卫

    背景：优化器的变体生成提示词只要求「输出完整可用的提示词」，不会保护输出协议；
    而评测链路（生成 + LLM 评委打分）本身察觉不到「JSON 被改坏」。
    守卫是唯一能在此环节暴露协议退化的程序化闸门。
    """

    @staticmethod
    def _spec(scene_key):
        return scenes.get_scene_spec(scene_key)

    def test_worldview_scene_declares_required_fields(self):
        """世界观场景必须声明必需字段，否则守卫退化成「只要能解析就算过」"""
        spec = self._spec('worldview_doc_build')
        self.assertEqual(spec.response_format, 'json')
        self.assertEqual(spec.required_json_fields, ('patch_list', 'reply', 'question', 'options'))

    def test_outline_scene_declares_required_fields(self):
        """大纲场景同样是 patch 协议，需声明 patch_list / reply / question / options"""
        spec = self._spec('outline_build')
        self.assertEqual(spec.response_format, 'json')
        self.assertEqual(
            spec.required_json_fields, ('patch_list', 'reply', 'question', 'options'),
        )

    def test_text_scene_always_passes(self):
        passed, reason = _check_json_output(self._spec('chapter_content_generate'), '随便一段正文')
        self.assertTrue(passed)
        self.assertEqual(reason, '')

    def test_valid_json_with_all_required_fields_passes(self):
        content = '{"patch_list": [], "reply": "已更新", "question": "要继续吗", "options": []}'
        passed, reason = _check_json_output(self._spec('worldview_doc_build'), content)
        self.assertTrue(passed)
        self.assertEqual(reason, '')

    def test_json_wrapped_in_code_fence_passes(self):
        """LLM 常见的 ```json 包裹不算协议破坏"""
        content = '```json\n{"patch_list": [], "reply": "r", "question": "q", "options": []}\n```'
        passed, _ = _check_json_output(self._spec('worldview_doc_build'), content)
        self.assertTrue(passed)

    def test_plain_text_output_fails(self):
        """协议被改坏的最典型形态：模型改用自然语言作答"""
        passed, reason = _check_json_output(self._spec('worldview_doc_build'), '好的，我来补充设定。')
        self.assertFalse(passed)
        self.assertEqual(reason, '输出中未找到 JSON')

    def test_empty_output_fails(self):
        passed, reason = _check_json_output(self._spec('worldview_doc_build'), '')
        self.assertFalse(passed)
        self.assertEqual(reason, '输出中未找到 JSON')

    def test_broken_json_fails(self):
        content = '{"patch_list": [{"old_snippet": "a", "new_snippet": "b",}], "question": "q"}'
        passed, reason = _check_json_output(self._spec('worldview_doc_build'), content)
        self.assertFalse(passed)
        self.assertIn('JSON 解析失败', reason)

    def test_missing_required_field_fails(self):
        """字段被优化器改名（如 patch_list → patches）必须判失败"""
        content = '{"patches": [], "reply": "r", "question": "q", "options": []}'
        passed, reason = _check_json_output(self._spec('worldview_doc_build'), content)
        self.assertFalse(passed)
        self.assertIn('patch_list', reason)

    def test_non_object_top_level_fails(self):
        """模型改用顶层数组输出同样属于协议破坏"""
        content = '[{"name": "蜀国", "subs": []}]'
        passed, reason = _check_json_output(self._spec('worldview_doc_build'), content)
        self.assertFalse(passed)
        self.assertEqual(reason, 'JSON 顶层不是对象')

    def test_json_scene_without_required_fields_only_needs_parseable(self):
        """未声明必需字段的 json 场景：能提取并解析出 JSON 即通过（不强制顶层为对象）"""
        spec = scenes.SceneSpec(key='fake_json', name='假 JSON 场景', response_format='json')
        self.assertTrue(_check_json_output(spec, '[{"name": "蜀国"}]')[0])
        self.assertFalse(_check_json_output(spec, '没有 JSON')[0])
