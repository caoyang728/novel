"""
user 应用 LLM 配置相关测试

覆盖阶段 0 修复项：
    - P18：测试连接 429 不得误判为"连接成功"
    - P40：API Key 统一加密存储 + 兼容历史 base64 数据
    - LLMConfigService 五个端点（delete / toggle / test_existing / test_params / set_task）

运行命令:
    python manage.py test apps.user.tests.test_llm_config --keepdb -v2
"""
import base64
import json
from unittest.mock import patch, MagicMock

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from apps.user.models import (
    LLMConfig,
    UserEmbeddingConfig,
    UserLLMConfig,
    encrypt_secret,
    decrypt_secret,
)
from apps.user.services import _test_llm_connection, sync_default_task_config
from apps.user.views import (
    ApiEmbeddingConfigView,
    ApiLLMConfigTestParamsView,
    ApiLLMConfigTestView,
    ApiLLMConfigToggleView,
    ApiLLMConfigView,
    ApiLLMTaskConfigView,
)


def _mock_response(status_code, payload):
    """构造 requests.post 的模拟响应"""
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = payload
    return resp


# ========================================================================
# P18 — 测试连接状态码判定
# ========================================================================

class TestConnectionStatusTest(TestCase):
    """_test_llm_connection 状态码判定"""

    @patch('requests.post')
    def test_429_not_treated_as_success(self, mock_post):
        """429 仅代表限流，未完成有效调用，不得判为成功"""
        mock_post.return_value = _mock_response(429, {'error': {'message': 'rate limited'}})
        success, message = _test_llm_connection('sk-test', 'https://api.example.com/v1', 'gpt-4')
        self.assertFalse(success)
        self.assertIn('限流', message)

    @patch('requests.post')
    def test_401_invalid_key(self, mock_post):
        """401 判定为密钥无效"""
        mock_post.return_value = _mock_response(401, {'error': {'message': 'invalid key'}})
        success, message = _test_llm_connection('sk-bad', 'https://api.example.com/v1', 'gpt-4')
        self.assertFalse(success)
        self.assertEqual(message, 'API密钥无效')

    @patch('requests.post')
    def test_404_model_not_found(self, mock_post):
        """404 判定为模型不存在"""
        mock_post.return_value = _mock_response(404, {'error': {'message': 'not found'}})
        success, message = _test_llm_connection('sk-test', 'https://api.example.com/v1', 'no-such-model')
        self.assertFalse(success)
        self.assertEqual(message, '模型不存在')

    @patch('requests.post')
    def test_200_with_content_success(self, mock_post):
        """200 且有正文内容，判定为成功"""
        mock_post.return_value = _mock_response(200, {
            'choices': [{'message': {'content': 'Hi there'}}]
        })
        success, message = _test_llm_connection('sk-test', 'https://api.example.com/v1', 'gpt-4')
        self.assertTrue(success)
        self.assertEqual(message, '连接成功')

    @patch('requests.post')
    def test_200_with_reasoning_only_success(self, mock_post):
        """200 仅返回 reasoning_content（推理模型），同样判定为成功"""
        mock_post.return_value = _mock_response(200, {
            'choices': [{'message': {'content': '', 'reasoning_content': '思考中'}}]
        })
        success, _ = _test_llm_connection('sk-test', 'https://api.example.com/v1', 'mimo')
        self.assertTrue(success)

    @patch('requests.post')
    def test_200_empty_choices_failure(self, mock_post):
        """200 但 choices 为空，判定为响应格式异常"""
        mock_post.return_value = _mock_response(200, {'choices': []})
        success, message = _test_llm_connection('sk-test', 'https://api.example.com/v1', 'gpt-4')
        self.assertFalse(success)
        self.assertEqual(message, '响应格式异常')

    @patch('requests.post')
    def test_timeout(self, mock_post):
        """超时返回连接超时"""
        import requests
        mock_post.side_effect = requests.exceptions.Timeout()
        success, message = _test_llm_connection('sk-test', 'https://api.example.com/v1', 'gpt-4')
        self.assertFalse(success)
        self.assertEqual(message, '连接超时')


# ========================================================================
# P40 — 敏感字段加密存储
# ========================================================================

class SecretEncryptionTest(TestCase):
    """encrypt_secret / decrypt_secret 工具函数"""

    def test_round_trip(self):
        """加密后可解密还原，且密文不含明文"""
        token = encrypt_secret('sk-abc123')
        self.assertTrue(token.startswith('enc:v1:'))
        self.assertNotIn('sk-abc123', token)
        self.assertEqual(decrypt_secret(token), 'sk-abc123')

    def test_empty_value(self):
        """空值加密/解密均返回空字符串"""
        self.assertEqual(encrypt_secret(''), '')
        self.assertEqual(decrypt_secret(''), '')

    def test_legacy_base64_compatible(self):
        """兼容读取历史 base64 存储"""
        legacy = base64.b64encode('sk-legacy'.encode()).decode()
        self.assertEqual(decrypt_secret(legacy), 'sk-legacy')

    def test_invalid_cipher_returns_empty(self):
        """密文非法时返回空字符串，不抛异常"""
        self.assertEqual(decrypt_secret('enc:v1:not-a-valid-token'), '')


class LlmConfigApiKeyTest(TestCase):
    """LLMConfig 密钥读写"""

    def test_set_get_api_key_encrypted(self):
        """写入后为密文，读取还原明文"""
        config = LLMConfig(name='测试配置', model_name='gpt-4')
        config.set_api_key('sk-xyz')
        self.assertTrue(config.api_key.startswith('enc:v1:'))
        self.assertNotEqual(config.api_key, 'sk-xyz')
        self.assertEqual(config.get_api_key(), 'sk-xyz')

    def test_get_api_key_legacy_base64(self):
        """历史 base64 数据仍可正确读取"""
        config = LLMConfig(name='测试配置', model_name='gpt-4')
        config.api_key = base64.b64encode('sk-old'.encode()).decode()
        self.assertEqual(config.get_api_key(), 'sk-old')

    def test_get_api_key_empty(self):
        """未配置密钥返回空字符串"""
        config = LLMConfig(name='测试配置', model_name='gpt-4')
        self.assertEqual(config.get_api_key(), '')


class EmbeddingConfigKeyTest(TestCase):
    """UserEmbeddingConfig 密钥读写"""

    def test_embedding_and_rerank_round_trip(self):
        """Embedding / Rerank 密钥均加密存储并可还原"""
        config = UserEmbeddingConfig()
        config.set_embedding_api_key('emb-key')
        config.set_rerank_api_key('rr-key')
        self.assertTrue(config.embedding_api_key.startswith('enc:v1:'))
        self.assertTrue(config.rerank_api_key.startswith('enc:v1:'))
        self.assertEqual(config.get_embedding_api_key(), 'emb-key')
        self.assertEqual(config.get_rerank_api_key(), 'rr-key')

    def test_legacy_base64_compatible(self):
        """历史 base64 的 Embedding / Rerank 密钥可兼容读取"""
        config = UserEmbeddingConfig()
        config.embedding_api_key = base64.b64encode('emb-old'.encode()).decode()
        config.rerank_api_key = base64.b64encode('rr-old'.encode()).decode()
        self.assertEqual(config.get_embedding_api_key(), 'emb-old')
        self.assertEqual(config.get_rerank_api_key(), 'rr-old')


# ========================================================================
# P9 / P10 / P41 / D6 / D21 — provider 预设（API 单一来源）
# ========================================================================

class ProviderPresetsApiTest(TestCase):
    """ApiLLMConfigView 下发 provider 预设，前端不再读取静态 json"""

    def setUp(self):
        from django.contrib.auth import get_user_model
        self.user = get_user_model().objects.create_user(
            username='preset_user', password='pass12345'
        )

    def _get(self):
        """以已认证用户请求 GET /api/llm-config/"""
        import json
        from rest_framework.test import APIRequestFactory, force_authenticate
        from apps.user.views import ApiLLMConfigView

        factory = APIRequestFactory()
        request = factory.get('/api/llm-config/')
        force_authenticate(request, user=self.user)
        response = ApiLLMConfigView.as_view()(request)
        return response, json.loads(response.content)

    def test_get_returns_provider_presets(self):
        """下发 provider_presets，含 requires_proxy / proxy_note / base_url / models"""
        response, data = self._get()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(data['success'])

        presets = data['provider_presets']
        # 与静态 json 对齐的 6 个服务商
        self.assertEqual(
            set(presets.keys()),
            {'deepseek', 'openai', 'anthropic', 'qwen', 'gemini', 'xiaomi', 'doubao', 'hunyuan'},
        )
        for preset in presets.values():
            self.assertIn('requires_proxy', preset)
            self.assertIn('proxy_note', preset)
            self.assertIn('base_url', preset)
            self.assertIn('models', preset)

        # 需要代理的服务商必须带提示文案
        for provider in ('openai', 'anthropic', 'gemini'):
            self.assertTrue(presets[provider]['requires_proxy'])
            self.assertTrue(presets[provider]['proxy_note'])
        # 国内服务商无需代理
        for provider in ('deepseek', 'qwen', 'xiaomi'):
            self.assertFalse(presets[provider]['requires_proxy'])

    def test_provider_choices_has_no_duplicate_claude(self):
        """P10 / D6：移除重复的 claude provider，保留 anthropic"""
        _response, data = self._get()
        providers = [value for value, _label in data['provider_choices']]
        self.assertIn('anthropic', providers)
        self.assertNotIn('claude', providers)


# ========================================================================
# 回归：LLMConfigService 五个端点
# 曾因 delete / toggle / test_existing / test_params / set_task 被误归入
# AuthService，实际报错 `AttributeError: type object 'LLMConfigService' has no
# attribute 'test_existing'`。本类逐个端点覆盖，防止方法再次错位。
# ========================================================================

class LLMConfigServiceEndpointsTest(TestCase):
    """ApiLLMConfig* 视图调用的服务方法全部可用且行为正确"""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='cfg_user', password='pass12345'
        )
        self.config = LLMConfig.objects.create(
            user=self.user, name='测试配置', provider='deepseek',
            model_name='deepseek-chat', base_url='https://api.example.com/v1',
            is_default=True,
        )
        self.config.set_api_key('sk-test')
        self.config.save()

    def _call(self, view_cls, url, payload, method='post'):
        """以已认证用户请求视图，返回 (response, body)"""
        factory = APIRequestFactory()
        request = getattr(factory, method)(url, payload, format='json')
        force_authenticate(request, user=self.user)
        response = view_cls.as_view()(request)
        return response, json.loads(response.content)

    # ---------- 启停 ----------

    def test_toggle_deactivate_clears_default_task_config(self):
        """停用默认配置后，'default' 场景绑定同时清除"""
        sync_default_task_config(self.user, self.config)

        _response, data = self._call(
            ApiLLMConfigToggleView, '/api/llm-config/toggle/',
            {'config_id': self.config.id, 'is_active': False},
        )

        self.assertTrue(data['success'])
        self.config.refresh_from_db()
        self.assertFalse(self.config.is_active)
        self.assertFalse(UserLLMConfig.objects.filter(user=self.user, task_type='default').exists())

    def test_toggle_activate_keeps_default_task_config(self):
        """启用（而非停用）不应清除场景绑定"""
        sync_default_task_config(self.user, self.config)

        _response, data = self._call(
            ApiLLMConfigToggleView, '/api/llm-config/toggle/',
            {'config_id': self.config.id, 'is_active': True},
        )

        self.assertTrue(data['success'])
        self.assertTrue(UserLLMConfig.objects.filter(user=self.user, task_type='default').exists())

    # ---------- 删除 ----------

    def test_delete_removes_config_and_clears_default(self):
        """删除默认配置：记录消失且场景绑定被清除"""
        sync_default_task_config(self.user, self.config)

        _response, data = self._call(
            ApiLLMConfigView, '/api/llm-config/', {'config_id': self.config.id}, method='delete',
        )

        self.assertTrue(data['success'])
        self.assertFalse(LLMConfig.objects.filter(pk=self.config.id).exists())
        self.assertFalse(UserLLMConfig.objects.filter(user=self.user, task_type='default').exists())

    # ---------- 测试已保存配置 ----------

    @patch('requests.post')
    def test_test_existing_success_marks_test_passed(self, mock_post):
        """连通成功后回写 test_passed"""
        mock_post.return_value = _mock_response(200, {'choices': [{'message': {'content': 'Hi'}}]})

        _response, data = self._call(
            ApiLLMConfigTestView, '/api/llm-config/test/', {'config_id': self.config.id},
        )

        self.assertTrue(data['success'])
        self.assertEqual(data['message'], '连接成功')
        self.config.refresh_from_db()
        self.assertTrue(self.config.test_passed)

    def test_test_existing_without_api_key(self):
        """未配置密钥时直接返回失败，不发请求"""
        self.config.api_key = ''
        self.config.save()

        _response, data = self._call(
            ApiLLMConfigTestView, '/api/llm-config/test/', {'config_id': self.config.id},
        )

        self.assertFalse(data['success'])
        self.assertEqual(data['message'], '未配置API密钥')

    def test_test_existing_config_not_found(self):
        """config_id 不属于当前用户 → 配置不存在"""
        _response, data = self._call(
            ApiLLMConfigTestView, '/api/llm-config/test/', {'config_id': 999999},
        )

        self.assertFalse(data['success'])
        self.assertEqual(data['message'], '配置不存在')

    # ---------- 测试表单参数（未保存） ----------

    @patch('apps.user.services._decrypt_api_key', return_value='sk-test')
    @patch('requests.post')
    def test_test_params_success(self, mock_post, _mock_decrypt):
        """表单参数连通成功"""
        mock_post.return_value = _mock_response(200, {'choices': [{'message': {'content': 'Hi'}}]})

        _response, data = self._call(
            ApiLLMConfigTestParamsView, '/api/llm-config/test-params/',
            {'api_key_encrypted': 'cipher', 'base_url': 'https://api.example.com/v1',
             'model_name': 'deepseek-chat'},
        )

        self.assertTrue(data['success'])

    @patch('apps.user.services._decrypt_api_key', return_value='sk-test')
    def test_test_params_missing_model_name_rejected(self, _mock_decrypt):
        """未带 config_id 且缺模型名 → 服务层拦截（字段本身已允许为空）"""
        _response, data = self._call(
            ApiLLMConfigTestParamsView, '/api/llm-config/test-params/',
            {'api_key_encrypted': 'cipher'},
        )

        self.assertFalse(data['success'])
        self.assertEqual(data['message'], '请先填写模型名称')

    def test_test_params_without_key_and_without_config(self):
        """未带 config_id 且没有密钥 → 提示需要密钥"""
        _response, data = self._call(
            ApiLLMConfigTestParamsView, '/api/llm-config/test-params/',
            {'model_name': 'deepseek-chat'},
        )

        self.assertFalse(data['success'])
        self.assertIn('API密钥', data['message'])

    @patch('apps.user.services._test_llm_connection', return_value=(True, '连接成功'))
    def test_test_params_uses_form_params_with_saved_key(self, mock_test):
        """回归：弹窗里改了模型名但没重输密钥 → 应拿「表单的模型名 + 已保存的密钥」去测"""
        config = LLMConfig.objects.create(
            user=self.user, name='被编辑的配置', provider='xiaomi',
            model_name='mimo 2.5', base_url='https://api.xiaomimimo.com/v1',
        )
        config.set_api_key('sk-saved')
        config.save()

        _response, data = self._call(
            ApiLLMConfigTestParamsView, '/api/llm-config/test-params/',
            {'config_id': config.id, 'model_name': 'mimo-v2.6-flash'},
        )

        self.assertTrue(data['success'])
        mock_test.assert_called_once_with(
            'sk-saved', 'https://api.xiaomimimo.com/v1', 'mimo-v2.6-flash',
        )

    @patch('apps.user.services._test_llm_connection', return_value=(True, '连接成功'))
    def test_test_params_falls_back_to_saved_model_and_url(self, mock_test):
        """带 config_id 且表单没填地址/模型 → 回退已保存值"""
        config = LLMConfig.objects.create(
            user=self.user, name='被编辑的配置', provider='deepseek',
            model_name='deepseek-chat', base_url='https://api.deepseek.com',
        )
        config.set_api_key('sk-saved')
        config.save()

        _response, data = self._call(
            ApiLLMConfigTestParamsView, '/api/llm-config/test-params/',
            {'config_id': config.id},
        )

        self.assertTrue(data['success'])
        mock_test.assert_called_once_with('sk-saved', 'https://api.deepseek.com', 'deepseek-chat')

    def test_test_params_unknown_config_id_falls_back_to_form(self):
        """config_id 不属于当前用户 → 忽略回退，按表单参数校验"""
        _response, data = self._call(
            ApiLLMConfigTestParamsView, '/api/llm-config/test-params/',
            {'config_id': 999999, 'model_name': 'deepseek-chat'},
        )

        self.assertFalse(data['success'])
        self.assertIn('API密钥', data['message'])

    # ---------- 场景绑定 ----------

    def test_set_task_creates_scene_config(self):
        """设置非 default 场景：写入 UserLLMConfig"""
        _response, data = self._call(
            ApiLLMTaskConfigView, '/api/llm-config/task/',
            {'task_type': 'chapter_content_generate', 'config_id': self.config.id,
             'temperature': 0.5, 'max_tokens': 4096},
        )

        self.assertTrue(data['success'])
        task_config = UserLLMConfig.objects.get(user=self.user, task_type='chapter_content_generate')
        self.assertEqual(task_config.llm_config_id, self.config.id)
        self.assertEqual(task_config.max_tokens, 4096)

    def test_set_task_without_config_id_rejected(self):
        """未选择模型配置 → 400 友好提示，不落库（历史 500 NOT NULL 违约）"""
        response, data = self._call(
            ApiLLMTaskConfigView, '/api/llm-config/task/',
            {'task_type': 'worldview_build', 'temperature': 0.9},
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(data['success'])
        self.assertEqual(data['message'], '请先选择该场景使用的模型配置')
        self.assertFalse(UserLLMConfig.objects.filter(task_type='worldview_build').exists())

    def test_set_task_with_inactive_config_rejected(self):
        """所选配置已停用 → 400 友好提示，不落库"""
        self.config.is_active = False
        self.config.save(update_fields=['is_active'])

        response, data = self._call(
            ApiLLMTaskConfigView, '/api/llm-config/task/',
            {'task_type': 'worldview_build', 'config_id': self.config.id},
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(data['message'], '所选模型配置不存在或已停用')

    def test_set_task_default_syncs_is_default_flag(self):
        """设置 default 场景：该配置置为默认，其余取消默认"""
        other = LLMConfig.objects.create(
            user=self.user, name='另一个配置', provider='openai', model_name='gpt-4o',
        )

        _response, data = self._call(
            ApiLLMTaskConfigView, '/api/llm-config/task/',
            {'task_type': 'default', 'config_id': self.config.id},
        )

        self.assertTrue(data['success'])
        self.config.refresh_from_db()
        other.refresh_from_db()
        self.assertTrue(self.config.is_default)
        self.assertFalse(other.is_default)
        self.assertTrue(UserLLMConfig.objects.filter(user=self.user, task_type='default').exists())


# ========================================================================
# LLM 配置 创建 / 更新 端点（回归：更新误走 create、create 传 config_id 崩溃）
# ========================================================================

class LLMConfigCreateUpdateTest(TestCase):
    """PUT 修改不应误走 create()；POST 创建不应把 config_id 传给模型"""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='cfg_crud_user', password='pass12345'
        )
        self.config = LLMConfig.objects.create(
            user=self.user, name='原名称', provider='deepseek',
            model_name='deepseek-chat', base_url='https://api.example.com/v1',
            is_default=True,
        )
        self.config.set_api_key('sk-original')
        self.config.save()

    def _call(self, method, payload):
        factory = APIRequestFactory()
        request = getattr(factory, method)('/api/llm-config/', payload, format='json')
        force_authenticate(request, user=self.user)
        response = ApiLLMConfigView.as_view()(request)
        return response, json.loads(response.content)

    def _base_payload(self):
        return {
            'name': '新名称', 'provider': 'deepseek', 'model_name': 'deepseek-chat',
            'base_url': 'https://api.example.com/v2', 'temperature': 0.5,
            'max_tokens': 2048, 'input_price': 0, 'output_price': 0,
            'cache_hit_price': 0, 'is_default': True,
        }

    # ---------- 更新 ----------

    def test_update_without_api_key_keeps_saved_key(self):
        """回归：修改配置时不重输密钥，不得报「创建时必须提供 API 密钥」"""
        _response, data = self._call('put', {'config_id': self.config.id, **self._base_payload()})

        self.assertTrue(data['success'], f'更新失败: {data}')
        self.config.refresh_from_db()
        self.assertEqual(self.config.name, '新名称')
        self.assertEqual(self.config.base_url, 'https://api.example.com/v2')
        self.assertEqual(self.config.get_api_key(), 'sk-original')

    def test_update_with_new_api_key_replaces_key(self):
        """带新密钥更新：密钥被替换且 test_passed 复位"""
        self.config.test_passed = True
        self.config.save(update_fields=['test_passed'])

        with patch('apps.user.services._decrypt_api_key', return_value='sk-new'):
            _response, data = self._call(
                'put',
                {'config_id': self.config.id, **self._base_payload(), 'api_key_encrypted': 'CIPHER'},
            )

        self.assertTrue(data['success'], f'更新失败: {data}')
        self.config.refresh_from_db()
        self.assertEqual(self.config.get_api_key(), 'sk-new')
        self.assertFalse(self.config.test_passed)

    def test_update_unknown_config_id(self):
        """更新不存在的配置 → 抛出 DoesNotExist 由外层统一处理为 500，不静默成功"""
        with self.assertRaises(LLMConfig.DoesNotExist):
            self._call('put', {'config_id': 999999, **self._base_payload()})

    # ---------- 创建 ----------

    @patch('apps.user.services._decrypt_api_key', return_value='sk-created')
    def test_create_with_api_key_succeeds(self, _mock_decrypt):
        """回归：创建配置不得因 config_id 字段泄漏到模型而 500"""
        _response, data = self._call(
            'post', {**self._base_payload(), 'name': '新增配置', 'api_key_encrypted': 'CIPHER'},
        )

        self.assertTrue(data['success'], f'创建失败: {data}')
        created = LLMConfig.objects.get(pk=data['config_id'], user=self.user)
        self.assertEqual(created.name, '新增配置')
        self.assertEqual(created.get_api_key(), 'sk-created')

    def test_create_without_api_key_rejected(self):
        """创建不提供密钥 → 友好提示，不落库"""
        _response, data = self._call('post', {**self._base_payload(), 'name': '新增配置'})

        self.assertFalse(data['success'])
        self.assertEqual(data['message'], '创建时必须提供 API 密钥')
        self.assertFalse(LLMConfig.objects.filter(name='新增配置').exists())

    @patch('apps.user.services._decrypt_api_key')
    def test_create_decrypt_failure_leaves_no_orphan(self, mock_decrypt):
        """密钥解密失败 → 不落库（回归：原先会先建出没有密钥的脏配置）"""
        mock_decrypt.side_effect = ValueError('API密钥解密失败')

        _response, data = self._call(
            'post', {**self._base_payload(), 'name': '脏配置', 'api_key_encrypted': 'BROKEN'},
        )

        self.assertFalse(data['success'])
        self.assertFalse(LLMConfig.objects.filter(name='脏配置').exists())


# ========================================================================
# 向量 & Rerank「测试连接」—— 密钥留空时回退已保存配置
# ========================================================================

class EmbeddingTestConnectionFallbackTest(TestCase):
    """密钥输入框留空（仅传 mode）时，应复用已保存的密钥与地址"""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='embed_user', password='pass12345'
        )
        self.config = UserEmbeddingConfig.get_or_default(self.user)
        self.config.embedding_mode = 'api_only'
        self.config.embedding_api_base_url = 'https://api.siliconflow.cn/v1/'
        self.config.embedding_api_model = 'Qwen/Qwen3-Embedding-8B'
        self.config.set_embedding_api_key('sk-saved-embed')
        self.config.rerank_mode = 'api_only'
        self.config.rerank_api_base_url = 'https://api.siliconflow.cn/v1'
        self.config.rerank_api_model = 'BAAI/bge-reranker-v2-m3'
        self.config.set_rerank_api_key('sk-saved-rerank')
        self.config.save()

    def _call(self, payload):
        factory = APIRequestFactory()
        request = factory.post('/api/embedding-config/', payload, format='json')
        force_authenticate(request, user=self.user)
        response = ApiEmbeddingConfigView.as_view()(request)
        return response, json.loads(response.content)

    @patch('apps.user.views._test_embedding_api')
    def test_embedding_reuses_saved_key_when_blank(self, mock_test):
        """请求只有 embedding_mode，密钥/地址/模型均回退已保存值"""
        mock_test.return_value = (True, '连接成功')

        _response, data = self._call({'action': 'test', 'test_type': 'embedding', 'embedding_mode': 'api_only'})

        self.assertTrue(data['success'])
        mock_test.assert_called_once_with(
            'sk-saved-embed', 'https://api.siliconflow.cn/v1/', 'Qwen/Qwen3-Embedding-8B',
        )

    @patch('apps.user.views._test_embedding_api')
    def test_embedding_request_params_win_over_saved(self, mock_test):
        """请求显式带上的地址/模型优先于已保存配置"""
        mock_test.return_value = (True, '连接成功')

        _response, data = self._call({
            'action': 'test', 'test_type': 'embedding', 'embedding_mode': 'api_only',
            'embedding_api_base_url': 'https://custom.example.com/v1',
            'embedding_api_model': 'custom-embed',
        })

        self.assertTrue(data['success'])
        mock_test.assert_called_once_with(
            'sk-saved-embed', 'https://custom.example.com/v1', 'custom-embed',
        )

    @patch('apps.user.views._test_embedding_api')
    def test_embedding_no_config_at_all(self, mock_test):
        """请求与已保存配置都没有密钥 → 失败且提示缺少密钥（不发起请求）"""
        self.config.embedding_api_key = ''
        self.config.embedding_api_base_url = ''
        self.config.embedding_api_model = ''
        self.config.save()

        _response, data = self._call({'action': 'test', 'test_type': 'embedding', 'embedding_mode': 'api_only'})

        self.assertFalse(data['success'])
        self.assertIn('密钥', data['message'])
        mock_test.assert_not_called()

    def test_embedding_disabled_short_circuits(self):
        """Embedding 关闭时不发起任何连接测试"""
        _response, data = self._call({'action': 'test', 'test_type': 'embedding', 'embedding_mode': 'disabled'})
        self.assertTrue(data['success'])
        self.assertEqual(data['message'], 'Embedding 已关闭')

    def test_rerank_disabled_short_circuits(self):
        """Rerank 关闭时不发起任何连接测试"""
        _response, data = self._call({'action': 'test', 'test_type': 'rerank', 'rerank_mode': 'disabled'})
        self.assertTrue(data['success'])
        self.assertEqual(data['message'], 'Rerank 已关闭')

    @patch('apps.user.views._test_rerank_api')
    def test_rerank_reuses_saved_key_when_blank(self, mock_test):
        """请求只有 rerank_mode，密钥/地址/模型均回退已保存值"""
        mock_test.return_value = (True, '连接成功')

        _response, data = self._call({'action': 'test', 'test_type': 'rerank', 'rerank_mode': 'api_only'})

        self.assertTrue(data['success'])
        mock_test.assert_called_once_with(
            'sk-saved-rerank', 'https://api.siliconflow.cn/v1', 'BAAI/bge-reranker-v2-m3',
        )

    @patch('apps.user.views._test_embedding_docker')
    def test_embedding_docker_mode_reuses_saved_url(self, mock_test):
        """仅 Docker 模式：地址留空时回退已保存的 docker 地址"""
        mock_test.return_value = (True, '连接成功')
        self.config.embedding_docker_url = 'http://embedding:8000/embed'
        self.config.embedding_docker_timeout = 15
        self.config.save()

        _response, data = self._call({'action': 'test', 'test_type': 'embedding', 'embedding_mode': 'docker_only'})

        self.assertTrue(data['success'])
        mock_test.assert_called_once_with('http://embedding:8000/embed', 15)

    def test_invalid_test_type_rejected(self):
        """未知测试类型 → 友好失败"""
        _response, data = self._call({'action': 'test', 'test_type': 'unknown'})
        self.assertFalse(data['success'])
        self.assertEqual(data['message'], '无效的测试类型')

    def test_invalid_action_rejected(self):
        """未知 action → 友好失败"""
        _response, data = self._call({'action': 'nope'})
        self.assertFalse(data['success'])
        self.assertEqual(data['message'], '无效的操作')

    @patch('apps.user.views._test_embedding_api')
    @patch('apps.user.views.decrypt_password')
    def test_embedding_encrypted_key_used(self, mock_decrypt, mock_test):
        """前端传 RSA 加密密钥时，解密后直接使用，不走已保存配置"""
        mock_decrypt.return_value = 'sk-from-form'
        mock_test.return_value = (True, '连接成功')

        _response, data = self._call({
            'action': 'test', 'test_type': 'embedding', 'embedding_mode': 'api_only',
            'embedding_api_key_encrypted': 'ENCRYPTED',
        })

        self.assertTrue(data['success'])
        mock_decrypt.assert_called_once_with('ENCRYPTED')
        mock_test.assert_called_once_with(
            'sk-from-form', 'https://api.siliconflow.cn/v1/', 'Qwen/Qwen3-Embedding-8B',
        )

    @patch('apps.user.views.decrypt_password')
    def test_embedding_decrypt_failure_reported(self, mock_decrypt):
        """密钥解密失败 → 明确报错，不发起连接测试"""
        mock_decrypt.side_effect = ValueError('bad cipher')

        _response, data = self._call({
            'action': 'test', 'test_type': 'embedding', 'embedding_mode': 'api_only',
            'embedding_api_key_encrypted': 'BROKEN',
        })

        self.assertFalse(data['success'])
        self.assertEqual(data['message'], 'API密钥解密失败')

    @patch('apps.user.views._test_embedding_api')
    @patch('apps.user.views._test_embedding_docker')
    def test_embedding_api_first_returns_both_results(self, mock_docker, mock_api):
        """API优先模式：同时返回 api 与 docker 两项结果"""
        mock_api.return_value = (True, '连接成功')
        mock_docker.return_value = (False, '连接失败')
        self.config.embedding_docker_url = 'http://embedding:8000/embed'
        self.config.save()

        _response, data = self._call({'action': 'test', 'test_type': 'embedding', 'embedding_mode': 'api_first'})

        self.assertTrue(data['success'])
        self.assertTrue(data['results']['api']['success'])
        self.assertFalse(data['results']['docker']['success'])

    def test_embedding_docker_only_without_url(self):
        """仅 Docker 模式但地址缺失 → 提示缺少 Docker 地址"""
        _response, data = self._call({'action': 'test', 'test_type': 'embedding', 'embedding_mode': 'docker_only'})
        self.assertFalse(data['success'])
        self.assertEqual(data['message'], '缺少 Docker 地址')

    @patch('apps.user.views.decrypt_password')
    def test_rerank_decrypt_failure_reported(self, mock_decrypt):
        """Rerank 密钥解密失败 → 明确报错"""
        mock_decrypt.side_effect = ValueError('bad cipher')

        _response, data = self._call({
            'action': 'test', 'test_type': 'rerank', 'rerank_mode': 'api_only',
            'rerank_api_key_encrypted': 'BROKEN',
        })

        self.assertFalse(data['success'])
        self.assertEqual(data['message'], 'API密钥解密失败')
