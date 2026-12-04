"""配置层单测：模型上限裁剪、配置合并优先级、计费配置透传"""
from django.contrib.auth import get_user_model
from django.test import TestCase

from agent.config import (
    BATCH_SCENES,
    ConfigurationError,
    clip_config_params,
    forget_model_caps,
    get_learned_model_cap,
    model_max_output_tokens,
    parse_output_limit_from_error,
    remember_model_cap,
    resolve_config,
)
from apps.user.models import LLMConfig as UserLLMBaseConfig
from apps.user.models import UserLLMConfig

User = get_user_model()


def _make_llm_config(user, model_name='deepseek-chat', provider='openai', **kwargs):
    config = UserLLMBaseConfig(
        user=user,
        name=f'cfg-{model_name}',
        provider=provider,
        model_name=model_name,
        base_url=kwargs.pop('base_url', ''),
        input_price=kwargs.pop('input_price', 1.0),
        output_price=kwargs.pop('output_price', 2.0),
        cache_hit_price=kwargs.pop('cache_hit_price', 0.5),
        **kwargs,
    )
    config.set_api_key('sk-test')
    config.save()
    return config


class ModelMaxOutputTokensTest(TestCase):
    def test_exact_match(self):
        self.assertEqual(model_max_output_tokens('gpt-4o'), 16384)

    def test_prefix_match_prefers_longest(self):
        self.assertEqual(model_max_output_tokens('claude-3-5-sonnet-20241022'), 8192)

    def test_unknown_model_returns_none(self):
        self.assertIsNone(model_max_output_tokens('my-local-model'))
        self.assertIsNone(model_max_output_tokens(None))


class ParseOutputLimitFromErrorTest(TestCase):
    """厂商报错 → 真实输出上限（被动学习，非猜测）"""

    def test_parses_supports_at_most(self):
        msg = ("Error code: 400 - {'error': {'code': '400', 'message': 'Param Incorrect', "
               "'param': 'max_completion_tokens is too large: 200000. This model supports "
               "at most 131072 completion tokens, whereas you provided 200000.'}}")
        self.assertEqual(parse_output_limit_from_error(msg), 131072)

    def test_parses_too_large_only(self):
        self.assertEqual(
            parse_output_limit_from_error('max_completion_tokens is too large: 32000'), 32000)

    def test_parses_plain_max_tokens_variant(self):
        self.assertEqual(parse_output_limit_from_error('max_tokens is too large: 8192'), 8192)

    def test_unrelated_message_returns_none(self):
        self.assertIsNone(parse_output_limit_from_error('Param Incorrect'))
        self.assertIsNone(parse_output_limit_from_error(''))
        self.assertIsNone(parse_output_limit_from_error(None))


class LearnedModelCapTest(TestCase):
    """进程内学到的模型上限：优先级最高、可清空"""

    def setUp(self):
        forget_model_caps()
        self.addCleanup(forget_model_caps)

    def test_learned_cap_takes_priority_over_constants(self):
        self.assertEqual(model_max_output_tokens('deepseek-chat'), 8192)
        remember_model_cap('deepseek-chat', 131072)
        self.assertEqual(get_learned_model_cap('deepseek-chat'), 131072)
        self.assertEqual(model_max_output_tokens('deepseek-chat'), 131072)

    def test_learned_cap_enables_clipping_for_unknown_model(self):
        # 未知模型默认不裁剪（test_unknown_model_not_clipped 的约定）
        self.assertEqual(
            clip_config_params({'max_tokens': 200000}, model='deepseek-v4-flash')['max_tokens'],
            200000)
        # 学到厂商告知的上限后，同一模型即可被主动裁剪
        remember_model_cap('deepseek-v4-flash', 131072)
        self.assertEqual(
            clip_config_params({'max_tokens': 200000}, model='deepseek-v4-flash')['max_tokens'],
            131072)

    def test_remember_ignores_invalid_values(self):
        remember_model_cap('m', 0)
        remember_model_cap('', 8192)
        remember_model_cap(None, 8192)
        remember_model_cap('m', None)
        self.assertIsNone(get_learned_model_cap('m'))
        self.assertIsNone(get_learned_model_cap(None))

    def test_model_name_matched_case_insensitively(self):
        remember_model_cap('DeepSeek-V4-Flash', 131072)
        self.assertEqual(get_learned_model_cap('deepseek-v4-flash'), 131072)


class ChapterSceneTokenDefaultsTest(TestCase):
    """章节相关场景的输出上限（按 600 万字 / 3000 字每章标定，且不超常见模型上限）"""

    def test_outline_generate_covers_largest_volume(self):
        from agent.llm_scenes import get_scene_config
        self.assertEqual(
            get_scene_config('chapter_outline_generate')['default_max_tokens'], 32768)

    def test_content_generate_fits_single_chapter(self):
        from agent.llm_scenes import get_scene_config
        self.assertEqual(
            get_scene_config('chapter_content_generate')['default_max_tokens'], 8192)

    def test_all_chapter_scenes_within_common_model_cap(self):
        from agent.llm_scenes import LLM_SCENES
        for key, cfg in LLM_SCENES.items():
            if key.startswith('chapter_') or key == 'character_state_extract':
                self.assertLessEqual(
                    cfg['default_max_tokens'], 32768,
                    f'{key} 的输出上限应不超过 32768，避免未知模型直接 400')


class ClipConfigParamsTest(TestCase):
    def test_clips_to_model_cap(self):
        result = clip_config_params({'max_tokens': 200000}, model='deepseek-chat', scene='default')
        self.assertEqual(result['max_tokens'], 8192)

    def test_batch_scene_uses_model_cap_not_8192(self):
        result = clip_config_params({'max_tokens': 128000}, model='claude-sonnet-4-20250514',
                                    scene='volume_detail_expand')
        self.assertEqual(result['max_tokens'], 64000)
        self.assertIn('volume_detail_expand', BATCH_SCENES)

    def test_unknown_model_not_clipped(self):
        result = clip_config_params({'max_tokens': 999999}, model='unknown-model', scene='default')
        self.assertEqual(result['max_tokens'], 999999)

    def test_o_series_temperature_forced_to_1(self):
        result = clip_config_params({'temperature': 0.3}, model='o3-mini', scene='default')
        self.assertEqual(result['temperature'], 1)

    def test_no_max_tokens_untouched(self):
        result = clip_config_params({'temperature': 0.5}, model='gpt-4o', scene='default')
        self.assertEqual(result, {'temperature': 0.5})


class ResolveConfigTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='cfg_user', password='pwd')

    def test_missing_api_key_raises(self):
        with self.assertRaises(ConfigurationError):
            resolve_config(user=self.user, scene='default')

    def test_no_model_raises(self):
        config = UserLLMBaseConfig(user=self.user, name='x', provider='openai', model_name='',
                                   api_key='', base_url='')
        config.set_api_key('sk-test')
        with self.assertRaises(ConfigurationError):
            resolve_config(llm_config=config, scene='default')

    def test_explicit_llm_config_is_billing_config(self):
        config = _make_llm_config(self.user)
        resolved = resolve_config(llm_config=config, scene='outline_build')
        self.assertIs(resolved.llm_config, config)
        self.assertEqual(resolved.provider, 'openai')
        self.assertEqual(resolved.model, 'deepseek-chat')
        self.assertEqual(resolved.params['api_key'], 'sk-test')
        self.assertEqual(resolved.response_format, 'json')

    def test_scene_defaults_and_kwargs_override(self):
        config = _make_llm_config(self.user)
        resolved = resolve_config(llm_config=config, scene='default', temperature=0.1,
                                  max_tokens=100)
        self.assertEqual(resolved.params['temperature'], 0.1)
        self.assertEqual(resolved.params['max_tokens'], 100)
        self.assertEqual(resolved.response_format, 'text')

    def test_kwargs_model_override(self):
        config = _make_llm_config(self.user)
        resolved = resolve_config(llm_config=config, scene='default', model='gpt-4o')
        self.assertEqual(resolved.model, 'gpt-4o')

    def test_user_default_config_used_when_no_explicit(self):
        config = _make_llm_config(self.user, is_default=True, is_active=True, test_passed=True)
        resolved = resolve_config(user=self.user, scene='default')
        self.assertEqual(resolved.llm_config.pk, config.pk)
        self.assertEqual(resolved.model, 'deepseek-chat')

    def test_inactive_default_config_ignored(self):
        _make_llm_config(self.user, is_default=True, is_active=False, test_passed=True)
        with self.assertRaises(ConfigurationError):
            resolve_config(user=self.user, scene='default')

    def test_inactive_default_config_raises_clear_message(self):
        # D16 / P36：保留门槛，但错误提示要明确指向"已停用"
        _make_llm_config(self.user, is_default=True, is_active=False, test_passed=True)
        with self.assertRaises(ConfigurationError) as ctx:
            resolve_config(user=self.user, scene='default')
        self.assertIn('已停用', str(ctx.exception))

    def test_untested_default_config_raises_clear_message(self):
        # D16 / P36：保留门槛，但错误提示要明确指向"未通过连接测试"
        _make_llm_config(self.user, is_default=True, is_active=True, test_passed=False)
        with self.assertRaises(ConfigurationError) as ctx:
            resolve_config(user=self.user, scene='default')
        self.assertIn('连接测试', str(ctx.exception))

    def test_blocked_config_message_not_raised_when_scene_provides_key(self):
        # 场景配置已提供 api_key 时，不应因默认配置未过测试而误报
        _make_llm_config(self.user, is_default=True, is_active=True, test_passed=False)
        resolved = resolve_config(user=self.user, scene='default', api_key='sk-override',
                                  model='gpt-4o')
        self.assertEqual(resolved.params['api_key'], 'sk-override')
        self.assertEqual(resolved.model, 'gpt-4o')

    def test_user_scene_config_overrides_temperature(self):
        base_config = _make_llm_config(self.user, is_default=True, is_active=True, test_passed=True)
        UserLLMConfig.objects.create(user=self.user, llm_config=base_config,
                                     task_type='outline_build', temperature=0.33)
        resolved = resolve_config(user=self.user, scene='outline_build')
        self.assertEqual(resolved.params['temperature'], 0.33)

    def test_timeout_override_not_leaked_into_params(self):
        config = _make_llm_config(self.user)
        resolved = resolve_config(llm_config=config, scene='default', timeout=42)
        self.assertEqual(resolved.timeout, 42)
        self.assertNotIn('timeout', resolved.params)
        self.assertNotIn('provider', resolved.params)
