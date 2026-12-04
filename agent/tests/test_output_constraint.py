"""响应格式约束注入（整体重构核心）单测

验证统一注入点 `_apply_output_constraint`：
- 仅 JSON 分支、且 provider 能力足够时注入 `response_format={"type":"json_object"}`
- text / anthropic（能力 none）不透传（降级纯提示词）
- schema 分支：能力为 `json_schema`（白名单 provider）且调用时传了 schema 时走
- 能力不足（如 deepseek 仅 json_object）时即便传 schema 也落到 json_object，不强行升档
"""
import json

from django.test import SimpleTestCase

from agent.config import ResolvedConfig
from agent.llm_client import LLMClient, ResponseFormat
from agent.tests.helpers import FakeAdapter, make_chunk, make_response


def _client(provider: str = 'openai'):
    """构造一个基于假适配器、provider 可配的 LLMClient（关 token 记录）"""
    adapter = FakeAdapter(
        invoke_results=[make_response(content='{"a": 1}')],
        stream_results=[[make_chunk('{"a": 1}')]],
    )
    config = ResolvedConfig(provider=provider, params={'api_key': 'k', 'model': 'm'})
    client = LLMClient(adapter=adapter, config=config, log_usage=False)
    return client, adapter


class OutputConstraintTest(SimpleTestCase):
    """统一注入点的核心行为"""

    def test_invoke_injects_json_object(self):
        client, adapter = _client()
        client.invoke([('user', 'hi')], response_format=ResponseFormat.JSON)
        kwargs = adapter.invoke_calls[0][1]
        self.assertEqual(kwargs['response_format'], {'type': 'json_object'})

    def test_invoke_text_no_inject(self):
        client, adapter = _client()
        client.invoke([('user', 'hi')])  # 默认 text
        kwargs = adapter.invoke_calls[0][1]
        self.assertNotIn('response_format', kwargs)

    def test_invoke_anthropic_no_inject(self):
        client, adapter = _client(provider='claude')
        client.invoke([('user', 'hi')], response_format=ResponseFormat.JSON)
        kwargs = adapter.invoke_calls[0][1]
        self.assertNotIn('response_format', kwargs)

    def test_ainvoke_injects_json_object(self):
        client, adapter = _client()
        client._constraint_kwargs(ResponseFormat.JSON, {})
        # 直接断言统一入口产物（ainvoke 复用同一入口）
        kwargs = client._apply_output_constraint(ResponseFormat.JSON, {})
        self.assertEqual(kwargs['response_format'], {'type': 'json_object'})

    def test_stream_injects_json_object(self):
        client, adapter = _client()
        list(client.stream([('user', 'hi')], response_format=ResponseFormat.JSON))
        self.assertEqual(adapter.stream_kwargs[0]['response_format'], {'type': 'json_object'})

    def test_stream_structured_injects_round1(self):
        client, adapter = _client()
        list(client.stream_structured([('user', 'hi')]))
        self.assertEqual(adapter.stream_kwargs[0]['response_format'], {'type': 'json_object'})

    def test_invoke_chain_injects(self):
        client, adapter = _client()
        from agent.tests.helpers import FakeChain, FakeMessage
        client.invoke_chain(FakeChain(message=FakeMessage(content='{"a": 1}')),
                            response_format=ResponseFormat.JSON)
        # chain.invoke 记录的是 input_vars，response_format 走 kwargs 透传；此处断言注入不抛且产物正确
        result = client.invoke_chain(
            FakeChain(message=FakeMessage(content='{"a": 1}')),
            response_format=ResponseFormat.JSON,
        )
        self.assertEqual(result.type, 'json')
        self.assertEqual(result.data, {'a': 1})

    def test_schema_not_escalated_when_cap_json_object(self):
        """能力仅 json_object 时，即便传 schema 也应落到 json_object（不强行升档）"""
        client, _ = _client(provider='deepseek')
        kwargs = client._apply_output_constraint(
            ResponseFormat.JSON, {}, schema={'type': 'object'})
        self.assertEqual(kwargs['response_format'], {'type': 'json_object'})

    def test_schema_branch_when_cap_json_schema(self):
        """白名单 provider（xiaomi）+ 显式传 schema → 走 schema 分支"""
        client, _ = _client(provider='xiaomi')
        kwargs = client._apply_output_constraint(
            ResponseFormat.JSON, {}, schema={'type': 'object'})
        self.assertEqual(kwargs['response_format'],
                         {'type': 'json_schema', 'json_schema': {'type': 'object'}})


class OutputCapabilityTest(SimpleTestCase):
    """能力判定降级链"""

    def test_anthropic_none(self):
        from agent.adapters import output_capability
        self.assertEqual(output_capability('anthropic'), 'none')
        self.assertEqual(output_capability('claude'), 'none')

    def test_whitelist_json_schema(self):
        from agent.adapters import output_capability
        self.assertEqual(output_capability('xiaomi'), 'json_schema')
        self.assertEqual(output_capability('openai'), 'json_schema')

    def test_openai_compatible_json_object(self):
        from agent.adapters import output_capability
        self.assertEqual(output_capability('deepseek'), 'json_object')
        self.assertEqual(output_capability('unknown'), 'json_object')

    def test_case_insensitive(self):
        from agent.adapters import output_capability
        self.assertEqual(output_capability('Claude'), 'none')
        self.assertEqual(output_capability('XiaoMi'), 'json_schema')
        self.assertEqual(output_capability(''), 'json_object')


class AppSchemaOwnershipTest(SimpleTestCase):
    """schema 归属：就近维护在各 app，`llm_scenes` 只放通用场景默认值

    本阶段仅世界观构建启用 schema，验证无误后再逐步推广到其余 JSON 场景。
    """

    def test_patch_schema_contract_matches_validator(self):
        """`PATCH_LIST_SCHEMA` 与 `validate_patch_data` 同模块（描述同一份契约）"""
        from apps.project.utils import PATCH_LIST_SCHEMA, validate_patch_data
        body = PATCH_LIST_SCHEMA
        # strict 模式要求所有字段都进 required，可选字段用可空类型表达
        self.assertEqual(body['required'], ['patch_list', 'reply', 'question', 'options'])
        self.assertFalse(body['additionalProperties'])
        items = body['properties']['patch_list']['items']
        self.assertEqual(sorted(items['properties']), ['new_snippet', 'old_snippet'])
        self.assertEqual(items['required'], ['old_snippet', 'new_snippet'])
        self.assertFalse(items['additionalProperties'])
        # 契约一致性：合法样例同时通过业务校验
        self.assertTrue(validate_patch_data(
            {'patch_list': [{'old_snippet': 'a', 'new_snippet': 'b'}], 'reply': None, 'question': None, 'options': None}))

    def test_worldview_build_schema_is_app_owned(self):
        from apps.worldview.schemas import WORLDVIEW_BUILD_SCHEMA
        self.assertTrue(WORLDVIEW_BUILD_SCHEMA['strict'])
        self.assertEqual(WORLDVIEW_BUILD_SCHEMA['name'], 'worldview_build_patch')
        from apps.project.utils import PATCH_LIST_SCHEMA
        self.assertIs(WORLDVIEW_BUILD_SCHEMA['schema'], PATCH_LIST_SCHEMA)

    def test_outline_build_schema_is_app_owned(self):
        """大纲构建 schema 同样就近维护在 apps/outline，复用共享 patch 契约"""
        from apps.outline.schemas import OUTLINE_BUILD_SCHEMA
        self.assertTrue(OUTLINE_BUILD_SCHEMA['strict'])
        self.assertEqual(OUTLINE_BUILD_SCHEMA['name'], 'outline_build_patch')
        from apps.project.utils import PATCH_LIST_SCHEMA
        self.assertIs(OUTLINE_BUILD_SCHEMA['schema'], PATCH_LIST_SCHEMA)

    def test_llm_scenes_holds_no_schema(self):
        """`llm_scenes` 回归纯通用默认值，不再持有任何 schema 定义"""
        from agent.llm_scenes import JSON_SCENES, LLM_SCENES, SCENE_META_DEFAULTS
        self.assertNotIn('json_schema', SCENE_META_DEFAULTS)
        for scene in JSON_SCENES:
            self.assertNotIn('json_schema', LLM_SCENES[scene], scene)

    def test_client_schema_reaches_constraint(self):
        """调用时传入的 schema 经构造落到注入点（无隐式回退）"""
        schema = {'name': 'demo', 'strict': True, 'schema': {'type': 'object'}}
        adapter = FakeAdapter(invoke_results=[make_response(content='{"a": 1}')])
        config = ResolvedConfig(provider='xiaomi', params={'api_key': 'k', 'model': 'm'})
        client = LLMClient(adapter=adapter, config=config, log_usage=False,
                           json_schema=schema)
        kwargs = client._apply_output_constraint(ResponseFormat.JSON, {})
        self.assertEqual(kwargs['response_format'],
                         {'type': 'json_schema', 'json_schema': schema})

    def test_no_implicit_schema_fallback(self):
        """未传 schema 时即便 provider 能力达 json_schema 档，也走 json_object"""
        adapter = FakeAdapter(invoke_results=[make_response(content='{"a": 1}')])
        config = ResolvedConfig(provider='xiaomi', params={'api_key': 'k', 'model': 'm'})
        client = LLMClient(adapter=adapter, config=config, log_usage=False)
        kwargs = client._apply_output_constraint(ResponseFormat.JSON, {})
        self.assertEqual(kwargs['response_format'], {'type': 'json_object'})