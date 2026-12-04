"""思考档位（`thinking`）单测

覆盖三层：

1. **翻译层** `agent.thinking.thinking_kwargs`：四档 → 各 provider 请求参数（含能力缺口降级）
2. **注入层** `LLMClient._apply_thinking` / `_constraint_kwargs`：六入口统一收口（含 repair/regen 子调用）
3. **配置层** `resolve_config` → `ResolvedConfig.thinking` → `get_llm_client`

设计要点（详见 `agent/thinking.py` 模块 docstring）：
- 开关轴（`thinking.type`，mimo + deepseek）与强度轴（扁平 `reasoning_effort`）分离
- 与 `output_capability` 有意不对称：思考参数对未知 provider **一律不传**
"""
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase

from agent.config import ResolvedConfig, resolve_config
from agent.llm_client import LLMClient, ResponseFormat, get_llm_client
from agent.tests.helpers import FakeAdapter, make_chunk, make_response, make_usage
from agent.thinking import (
    THINKING_CAP_EFFORT,
    THINKING_CAP_NONE,
    THINKING_CAP_SWITCH,
    is_always_reasoning,
    thinking_capability,
    thinking_kwargs,
)
from apps.user.models import LLMConfig as UserLLMBaseConfig

User = get_user_model()

MESSAGES = [('user', 'hi')]


def _disable_body() -> dict:
    return {'extra_body': {'thinking': {'type': 'disabled'}}}


def _enable_body(effort: str = '') -> dict:
    body = {'thinking': {'type': 'enabled'}}
    if effort:
        body['reasoning_effort'] = effort
    return {'extra_body': body}


def _client(provider: str = 'xiaomi', model: str = 'mimo-v2.5', thinking=None,
            response_format: str = ResponseFormat.TEXT, **kwargs):
    """构造基于假适配器的 LLMClient（关 token 记录）"""
    adapter = FakeAdapter(
        invoke_results=[make_response(content='{"a": 1}')],
        stream_results=[[make_chunk('{"a": 1}', usage=make_usage(), finish_reason='stop')]],
    )
    config = ResolvedConfig(provider=provider, model=model,
                            params={'api_key': 'k', 'model': model},
                            thinking=thinking)
    client = LLMClient(adapter=adapter, config=config, log_usage=False,
                       response_format=response_format, **kwargs)
    return client, adapter


class ThinkingKwargsTest(SimpleTestCase):
    """翻译层：档位 × provider 全表"""

    # ---- 开关轴：mimo（只有开关，无强度档） ----

    def test_xiaomi_none_disables(self):
        self.assertEqual(thinking_kwargs('xiaomi', 'mimo-v2.5', 'none'), _disable_body())

    def test_xiaomi_levels_only_switch(self):
        """Chat 端无强度档：low / medium / high 全部等价于「开」"""
        for level in ('low', 'medium', 'high'):
            with self.subTest(level=level):
                self.assertEqual(thinking_kwargs('xiaomi', 'mimo-v2.5', level),
                                 _enable_body())

    # ---- 开关轴 + 强度轴：deepseek ----

    def test_deepseek_none_disables(self):
        self.assertEqual(thinking_kwargs('deepseek', 'deepseek-v4-pro', 'none'),
                         _disable_body())

    def test_deepseek_levels_map_to_native(self):
        # 原生 low / high / max，无 medium → medium 降级到 high
        self.assertEqual(thinking_kwargs('deepseek', 'deepseek-v4-pro', 'low'),
                         _enable_body('low'))
        self.assertEqual(thinking_kwargs('deepseek', 'deepseek-v4-pro', 'medium'),
                         _enable_body('high'))
        self.assertEqual(thinking_kwargs('deepseek', 'deepseek-v4-pro', 'high'),
                         _enable_body('max'))

    # ---- 仅强度轴：openai（无 none 档，不认 thinking.type） ----

    def test_openai_none_skipped(self):
        """`reasoning_effort` 无 none 档 → 无法关闭，跳过注入"""
        self.assertEqual(thinking_kwargs('openai', 'gpt-4o', 'none'), {})

    def test_openai_levels_use_effort_without_thinking_field(self):
        for level in ('low', 'medium', 'high'):
            with self.subTest(level=level):
                result = thinking_kwargs('openai', 'gpt-4o', level)
                self.assertEqual(result, {'extra_body': {'reasoning_effort': level}})
                self.assertNotIn('thinking', result['extra_body'])

    # ---- 纯推理模型：思考不可关 ----

    def test_always_reasoning_models_cannot_disable(self):
        self.assertTrue(is_always_reasoning('o3-mini'))
        self.assertTrue(is_always_reasoning('o4-mini'))
        self.assertTrue(is_always_reasoning('deepseek-reasoner'))
        self.assertFalse(is_always_reasoning('gpt-4o'))
        self.assertFalse(is_always_reasoning(None))

    def test_always_reasoning_none_skipped(self):
        self.assertEqual(thinking_kwargs('openai', 'o3-mini', 'none'), {})
        self.assertEqual(thinking_kwargs('deepseek', 'deepseek-reasoner', 'none'), {})

    def test_always_reasoning_still_accepts_levels(self):
        self.assertEqual(thinking_kwargs('deepseek', 'deepseek-reasoner', 'high'),
                         _enable_body('max'))

    # ---- 不支持 / 非法输入 ----

    def test_anthropic_never_injects(self):
        for level in ('none', 'low', 'medium', 'high'):
            with self.subTest(level=level):
                self.assertEqual(thinking_kwargs('anthropic', 'claude-sonnet-4', level), {})
                self.assertEqual(thinking_kwargs('claude', 'claude-sonnet-4', level), {})

    def test_unknown_provider_never_injects(self):
        """与格式约束有意不对称：未知 provider 一律不传（避免 400）"""
        for level in ('none', 'low', 'medium', 'high'):
            with self.subTest(level=level):
                self.assertEqual(thinking_kwargs('qwen', 'qwen-max', level), {})
                self.assertEqual(thinking_kwargs('', 'x', level), {})

    def test_invalid_level_returns_empty(self):
        for level in ('', None, 'x', 'HIGHEST', '2'):
            with self.subTest(level=level):
                self.assertEqual(thinking_kwargs('xiaomi', 'mimo-v2.5', level), {})

    def test_case_insensitive(self):
        self.assertEqual(thinking_kwargs('XiaoMi', 'mimo-v2.5', 'NONE'), _disable_body())
        self.assertEqual(thinking_kwargs('DeepSeek', 'deepseek-v4-pro', 'LOW'),
                         _enable_body('low'))

    # ---- 能力判定 ----

    def test_capability_table(self):
        self.assertEqual(thinking_capability('xiaomi'), THINKING_CAP_SWITCH)
        self.assertEqual(thinking_capability('deepseek'), THINKING_CAP_EFFORT)
        self.assertEqual(thinking_capability('openai'), THINKING_CAP_EFFORT)
        self.assertEqual(thinking_capability('anthropic'), THINKING_CAP_NONE)
        self.assertEqual(thinking_capability('claude'), THINKING_CAP_NONE)
        self.assertEqual(thinking_capability('unknown'), THINKING_CAP_NONE)
        self.assertEqual(thinking_capability(''), THINKING_CAP_NONE)
        self.assertEqual(thinking_capability('XiaoMi'), THINKING_CAP_SWITCH)


class ThinkingInjectionTest(SimpleTestCase):
    """注入层：六条入口统一收口"""

    def test_stream_injects_extra_body(self):
        client, adapter = _client(thinking='none')
        list(client.stream(MESSAGES))
        self.assertEqual(adapter.stream_kwargs[0]['extra_body'],
                         {'thinking': {'type': 'disabled'}})

    def test_invoke_injects_extra_body(self):
        client, adapter = _client(thinking='high')
        client.invoke(MESSAGES)
        self.assertEqual(adapter.invoke_calls[0][1]['extra_body'],
                         {'thinking': {'type': 'enabled'}})

    def test_text_format_also_injects(self):
        """思考档位与响应格式正交：text 场景同样注入"""
        client, adapter = _client(thinking='none', response_format=ResponseFormat.TEXT)
        list(client.stream(MESSAGES))
        kwargs = adapter.stream_kwargs[0]
        self.assertIn('extra_body', kwargs)
        self.assertNotIn('response_format', kwargs)

    def test_json_and_thinking_coexist(self):
        client, adapter = _client(thinking='none', response_format=ResponseFormat.JSON)
        list(client.stream(MESSAGES))
        kwargs = adapter.stream_kwargs[0]
        self.assertEqual(kwargs['response_format'], {'type': 'json_object'})
        self.assertEqual(kwargs['extra_body'], {'thinking': {'type': 'disabled'}})

    def test_no_thinking_leaves_kwargs_untouched(self):
        client, adapter = _client(thinking=None)
        list(client.stream(MESSAGES))
        self.assertNotIn('extra_body', adapter.stream_kwargs[0])

    def test_unsupported_provider_leaves_kwargs_untouched(self):
        client, adapter = _client(provider='anthropic', model='claude-sonnet-4',
                                  thinking='high')
        list(client.stream(MESSAGES))
        self.assertNotIn('extra_body', adapter.stream_kwargs[0])

    def test_merges_caller_extra_body_with_caller_priority(self):
        """调用方已传 extra_body → 按键合并，调用方优先"""
        client, _ = _client(thinking='none')
        merged = client._apply_thinking({'extra_body': {'foo': 1}})
        self.assertEqual(merged['extra_body'], {'thinking': {'type': 'disabled'}, 'foo': 1})

    def test_explicit_param_overrides_client_level(self):
        client, _ = _client(thinking='none')
        kwargs = client._apply_thinking({}, thinking='high')
        self.assertEqual(kwargs['extra_body'], {'thinking': {'type': 'enabled'}})

    def test_config_thinking_used_when_constructor_omits(self):
        """`ResolvedConfig.thinking` 是默认档位（工厂链路）"""
        client, adapter = _client(thinking='none')
        list(client.stream(MESSAGES))
        self.assertEqual(adapter.stream_kwargs[0]['extra_body'],
                         {'thinking': {'type': 'disabled'}})

    @patch('agent.llm_client.get_adapter')
    @patch('time.sleep')
    def test_stream_structured_repair_subcall_carries_thinking(self, _sleep, mock_get_adapter):
        """repair 子调用也必须带思考参数（否则修复轮会「偷偷开思考」）"""
        repair_adapter = FakeAdapter(stream_results=[[
            make_chunk('{"a"', usage=make_usage()),
            make_chunk(': 1}', finish_reason='stop'),
        ]])
        mock_get_adapter.return_value = repair_adapter
        client, adapter = _client(thinking='none', response_format=ResponseFormat.JSON)
        # 第 1 轮输出多余逗号 → 语法错（非截断）→ 触发 repair
        adapter.stream_results = [[make_chunk('{"a": 1,}')]]

        items = list(client.stream_structured(MESSAGES))

        self.assertEqual(items[-1].type, 'json')
        self.assertEqual(adapter.stream_kwargs[0]['extra_body'],
                         {'thinking': {'type': 'disabled'}})
        self.assertEqual(repair_adapter.stream_kwargs[0]['extra_body'],
                         {'thinking': {'type': 'disabled'}})


class ThinkingConfigTest(TestCase):
    """配置层：场景默认 + 覆盖链路

    注意：全局开关 `llm_scenes.GLOBAL_THINKING_OVERRIDE` 临时置为 `none`，会压过本类所验证的
    「逐场景 / 逐调用点」配置。故 setUp 中先把它按回 `None`，让原设计断言保持有效；
    开关本身的行为由 `test_global_override_forces_thinking_none` 单独覆盖。
    """

    def setUp(self):
        self.user = User.objects.create_user(username='thinking_user', password='pwd')
        self.llm_config = UserLLMBaseConfig(
            user=self.user, name='cfg', provider='xiaomi', model_name='mimo-v2.5')
        self.llm_config.set_api_key('sk-test')
        self.llm_config.save()
        patcher = patch('agent.config.GLOBAL_THINKING_OVERRIDE', None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_worldview_build_scene_default_is_none(self):
        """世界观构建默认关思考"""
        resolved = resolve_config(llm_config=self.llm_config, scene='worldview_build')
        self.assertEqual(resolved.thinking, 'none')
        # 不是 SDK 构造参数，不能混进 params（否则适配器构造会报错）
        self.assertNotIn('thinking', resolved.params)

    def test_outline_build_scene_default_is_none(self):
        """大纲构建默认关思考

        mimo 思考期不推 reasoning 增量：真实大纲提示词（19.8k 字符）实测关思考首帧
        2.6s，开思考首帧 46.5s，另有两轮 >315s / >5min 零字节（前端只看到 ping）。
        """
        resolved = resolve_config(llm_config=self.llm_config, scene='outline_build')
        self.assertEqual(resolved.thinking, 'none')
        self.assertNotIn('thinking', resolved.params)

    def test_character_check_scene_default_is_none(self):
        """角色校验默认关思考（mimo 默认思考模式吞满 max_tokens 导致截断失败 → 423s 后 500）"""
        resolved = resolve_config(llm_config=self.llm_config, scene='character_check')
        self.assertEqual(resolved.thinking, 'none')
        self.assertNotIn('thinking', resolved.params)

    def test_character_design_scene_default_is_none(self):
        """角色设计默认关思考（mimo 默认思考吞满 64000 预算 → text=0 → 单角色生成挂起 330s+）"""
        resolved = resolve_config(llm_config=self.llm_config, scene='character_design')
        self.assertEqual(resolved.thinking, 'none')
        self.assertNotIn('thinking', resolved.params)

    def test_character_polish_scene_default_is_none(self):
        """角色润色 / 批量优化默认关思考（同源：思考吞满预算 → text=0 → 234s 后 500）"""
        resolved = resolve_config(llm_config=self.llm_config, scene='character_polish')
        self.assertEqual(resolved.thinking, 'none')
        self.assertNotIn('thinking', resolved.params)

    def test_character_design_override_low_for_volume_extract(self):
        """卷提取两处调用点显式传 `thinking='low'`，必须压过场景默认的 none"""
        resolved = resolve_config(llm_config=self.llm_config, scene='character_design',
                                  thinking='low')
        self.assertEqual(resolved.thinking, 'low')

    def test_timeline_check_scene_default_is_none(self):
        """时间线检查默认关思考（mimo 默认思考吞满 16000 → 截断，前端「AI 检查中」卡死）"""
        resolved = resolve_config(llm_config=self.llm_config, scene='timeline_check')
        self.assertEqual(resolved.thinking, 'none')
        self.assertNotIn('thinking', resolved.params)

    def test_timeline_merge_scene_default_is_none(self):
        """时间线合并默认关思考（同源：思考吞满 16000 预算 → 截断）"""
        resolved = resolve_config(llm_config=self.llm_config, scene='timeline_merge')
        self.assertEqual(resolved.thinking, 'none')
        self.assertNotIn('thinking', resolved.params)

    def test_scene_without_default_thinking_is_none(self):
        """未声明 default_thinking 的场景不注入思考参数（保持供应商默认）"""
        resolved = resolve_config(llm_config=self.llm_config, scene='chapter_outline_generate')
        self.assertIsNone(resolved.thinking)

    def test_override_wins_over_scene_default(self):
        resolved = resolve_config(llm_config=self.llm_config, scene='worldview_build',
                                  thinking='high')
        self.assertEqual(resolved.thinking, 'high')
        self.assertNotIn('thinking', resolved.params)

    def test_override_applies_without_scene(self):
        resolved = resolve_config(llm_config=self.llm_config, scene='default',
                                  thinking='low')
        self.assertEqual(resolved.thinking, 'low')

    @patch('agent.llm_client.get_adapter')
    def test_factory_passes_resolved_thinking(self, mock_get_adapter):
        """工厂链路：`resolve_config` → `LLMClient.thinking`"""
        mock_get_adapter.return_value = FakeAdapter()
        client = get_llm_client(user=self.user, scene='worldview_build',
                                llm_config=self.llm_config)
        self.assertEqual(client.thinking, 'none')

    def test_global_override_forces_thinking_none(self):
        """全局关思考开关：压过「开了思考的场景默认」与「显式传 high 的调用点入参」"""
        with patch('agent.config.GLOBAL_THINKING_OVERRIDE', 'none'):
            # 场景默认是 low（volume_structure_analyze），调用点又显式传 high
            resolved = resolve_config(llm_config=self.llm_config,
                                      scene='volume_structure_analyze', thinking='high')
        self.assertEqual(resolved.thinking, 'none')

    def test_global_override_off_keeps_scene_default(self):
        """开关为 None 时恢复逐场景默认（卷结构分析仍为 low）"""
        with patch('agent.config.GLOBAL_THINKING_OVERRIDE', None):
            resolved = resolve_config(llm_config=self.llm_config,
                                      scene='volume_structure_analyze')
        self.assertEqual(resolved.thinking, 'low')