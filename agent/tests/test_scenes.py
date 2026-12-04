"""场景配置单测：元数据派生、缺失场景补齐、场景名校验"""
from django.test import SimpleTestCase

from agent.llm_scenes import (
    JSON_SCENES,
    LLM_SCENES,
    get_grouped_scenes,
    get_scene_choices,
    get_scene_config,
    validate_scene_names,
)


class SceneMetaTest(SimpleTestCase):
    def test_json_scene_derives_response_format(self):
        self.assertEqual(get_scene_config('outline_build')['response_format'], 'json')

    def test_text_scene_response_format(self):
        self.assertEqual(get_scene_config('note_polish')['response_format'], 'text')

    def test_unknown_scene_falls_back_to_default(self):
        config = get_scene_config('does_not_exist')
        self.assertEqual(config['name'], LLM_SCENES['default']['name'])
        self.assertEqual(config['response_format'], 'text')

    def test_default_timeout_key_present(self):
        config = get_scene_config('default')
        self.assertIn('default_timeout', config)
        self.assertIsNone(config['default_timeout'])

    def test_original_scene_dict_not_polluted(self):
        get_scene_config('outline_build')
        self.assertNotIn('response_format', LLM_SCENES['outline_build'])


class MissingSceneTest(SimpleTestCase):
    """P32：补齐代码中在用但缺失的场景"""

    def test_outline_build_registered(self):
        self.assertIn('outline_build', LLM_SCENES)

    def test_worldview_chat_registered(self):
        self.assertIn('worldview_chat', LLM_SCENES)

    def test_all_json_scenes_registered(self):
        self.assertEqual([s for s in JSON_SCENES if s not in LLM_SCENES], [])


class ValidateSceneNamesTest(SimpleTestCase):
    def test_returns_missing_names(self):
        self.assertEqual(validate_scene_names(['outline_build', 'nope', 'also_nope']),
                         ['nope', 'also_nope'])

    def test_all_present(self):
        self.assertEqual(validate_scene_names(['default', 'outline_build']), [])


class SceneListingTest(SimpleTestCase):
    def test_choices_contains_new_scenes(self):
        keys = [key for key, _ in get_scene_choices()]
        self.assertIn('outline_build', keys)
        self.assertIn('worldview_chat', keys)

    def test_grouped_scenes_contains_new_scenes(self):
        grouped = get_grouped_scenes()
        outline_keys = [s['key'] for s in grouped['outline']['scenes']]
        worldview_keys = [s['key'] for s in grouped['worldview']['scenes']]
        self.assertIn('outline_build', outline_keys)
        self.assertIn('worldview_chat', worldview_keys)


class TaskChoicesSyncTest(SimpleTestCase):
    """D12 / P31：UserLLMConfig.TASK_CHOICES 引用 LLM_SCENES 唯一真源"""

    def test_task_choices_match_scene_choices(self):
        from apps.user.models import UserLLMConfig
        self.assertEqual(list(UserLLMConfig.TASK_CHOICES), get_scene_choices())

    def test_task_choices_cover_all_scenes(self):
        from apps.user.models import UserLLMConfig
        self.assertEqual([key for key, _ in UserLLMConfig.TASK_CHOICES], list(LLM_SCENES.keys()))

