"""
Embedder 工厂与组件测试

覆盖范围：
- BaseEmbedder：默认 embed_batch 实现
- DisabledEmbedder：embed/embed_batch 抛 RuntimeError
- FallbackEmbedder：主备切换（embed + embed_batch）
- EmbedderFactory：路由逻辑（disabled / unknown / _load_user_config / 单例 / _create_legacy）

运行命令:
    python manage.py test apps.knowledge.tests.test_embedder --keepdb -v2
"""
import math
from unittest.mock import MagicMock, PropertyMock, patch

from django.test import TestCase, override_settings

from apps.knowledge.embedder import (
    ApiEmbedder,
    BaseEmbedder,
    DisabledEmbedder,
    DockerEmbedder,
    EmbedderFactory,
    FallbackEmbedder,
    align_dimension,
)


# ──────────────────── align_dimension ────────────────────

class AlignDimensionTest(TestCase):
    """向量维度对齐：超长按 MRL 截断 + 重新归一化"""

    def test_same_dim_returns_as_is(self):
        """维度已一致时原样返回（不改变数值）"""
        vec = [0.1] * 1024
        self.assertIs(align_dimension(vec), vec)

    def test_longer_vector_truncated_and_normalized(self):
        """超长向量截断到 EMBEDDING_DIM 并重新归一化为单位长度"""
        vec = [1.0] * 4096
        result = align_dimension(vec)
        self.assertEqual(len(result), 1024)
        norm = math.sqrt(sum(v * v for v in result))
        self.assertAlmostEqual(norm, 1.0, places=6)

    def test_zero_vector_returns_head(self):
        """全零向量截断后无法归一化，直接返回截断结果"""
        vec = [0.0] * 4096
        result = align_dimension(vec)
        self.assertEqual(len(result), 1024)
        self.assertEqual(result, [0.0] * 1024)

    def test_shorter_vector_unchanged(self):
        """短于列宽时不补齐（无法补足语义），原样返回"""
        vec = [0.1, 0.2, 0.3]
        self.assertIs(align_dimension(vec), vec)

    def test_empty_vector_unchanged(self):
        """空向量原样返回"""
        self.assertEqual(align_dimension([]), [])

    @override_settings(EMBEDDING_DIM=0)
    def test_target_dim_comes_from_column(self):
        """目标维度取 DB 列宽，不受 settings.EMBEDDING_DIM 影响"""
        from apps.knowledge.models import KnowledgeVector

        dim = KnowledgeVector._meta.get_field('embedding').dimensions
        result = align_dimension([1.0] * 4096)
        self.assertEqual(len(result), dim)


# ──────────────────── BaseEmbedder ────────────────────

class BaseEmbedderTest(TestCase):
    """基类默认实现"""

    def test_embed_raises_not_implemented(self):
        """embed 未实现时应抛 NotImplementedError"""
        embedder = BaseEmbedder()
        with self.assertRaises(NotImplementedError):
            embedder.embed('test')

    def test_default_embed_batch_calls_embed(self):
        """默认 embed_batch 逐条调用 embed"""

        class DummyEmbedder(BaseEmbedder):
            def embed(self, text):
                return [len(text)]  # 简单 mock

        embedder = DummyEmbedder()
        results = embedder.embed_batch(['hello', 'world', 'hi'])
        self.assertEqual(results, [[5], [5], [2]])

    def test_default_embed_batch_empty(self):
        """空列表调用 embed_batch"""

        class DummyEmbedder(BaseEmbedder):
            def embed(self, text):
                return [1.0]

        embedder = DummyEmbedder()
        results = embedder.embed_batch([])
        self.assertEqual(results, [])


# ──────────────────── DisabledEmbedder ────────────────────

class DisabledEmbedderTest(TestCase):
    """占位实现：所有方法抛 RuntimeError"""

    def test_embed_raises(self):
        """embed 抛 RuntimeError"""
        embedder = DisabledEmbedder()
        with self.assertRaises(RuntimeError) as ctx:
            embedder.embed('test')
        self.assertIn('已关闭', str(ctx.exception))

    def test_embed_batch_raises(self):
        """embed_batch 抛 RuntimeError"""
        embedder = DisabledEmbedder()
        with self.assertRaises(RuntimeError) as ctx:
            embedder.embed_batch(['a', 'b'])
        self.assertIn('已关闭', str(ctx.exception))


# ──────────────────── FallbackEmbedder ────────────────────

class FallbackEmbedderTest(TestCase):
    """主备切换"""

    def test_primary_success_embed(self):
        """embed 主成功时直接返回"""
        primary = MagicMock(spec=BaseEmbedder)
        primary.embed.return_value = [0.1, 0.2]
        fallback = MagicMock(spec=BaseEmbedder)

        fb = FallbackEmbedder(primary, fallback, 'API', 'Docker')
        result = fb.embed('hello')

        self.assertEqual(result, [0.1, 0.2])
        primary.embed.assert_called_once_with('hello')
        fallback.embed.assert_not_called()

    def test_primary_failure_falls_back_embed(self):
        """embed 主失败时切换到备"""
        primary = MagicMock(spec=BaseEmbedder)
        primary.embed.side_effect = ConnectionError('timeout')
        fallback = MagicMock(spec=BaseEmbedder)
        fallback.embed.return_value = [0.3, 0.4]

        fb = FallbackEmbedder(primary, fallback, 'API', 'Docker')
        result = fb.embed('hello')

        self.assertEqual(result, [0.3, 0.4])
        fallback.embed.assert_called_once_with('hello')

    def test_primary_success_embed_batch(self):
        """embed_batch 主成功时直接返回"""
        primary = MagicMock(spec=BaseEmbedder)
        primary.embed_batch.return_value = [[0.1], [0.2]]
        fallback = MagicMock(spec=BaseEmbedder)

        fb = FallbackEmbedder(primary, fallback)
        result = fb.embed_batch(['a', 'b'])

        self.assertEqual(result, [[0.1], [0.2]])
        fallback.embed_batch.assert_not_called()

    def test_primary_failure_falls_back_embed_batch(self):
        """embed_batch 主失败时切换到备"""
        primary = MagicMock(spec=BaseEmbedder)
        primary.embed_batch.side_effect = RuntimeError('service down')
        fallback = MagicMock(spec=BaseEmbedder)
        fallback.embed_batch.return_value = [[0.5]]

        fb = FallbackEmbedder(primary, fallback)
        result = fb.embed_batch(['x'])

        self.assertEqual(result, [[0.5]])
        fallback.embed_batch.assert_called_once()

    def test_both_fail_raises(self):
        """主备都失败时抛出备的异常"""
        primary = MagicMock(spec=BaseEmbedder)
        primary.embed.side_effect = ConnectionError('primary error')
        fallback = MagicMock(spec=BaseEmbedder)
        fallback.embed.side_effect = RuntimeError('fallback error')

        fb = FallbackEmbedder(primary, fallback)
        with self.assertRaises(RuntimeError):
            fb.embed('test')


# ──────────────────── EmbedderFactory ────────────────────

class EmbedderFactoryTest(TestCase):
    """工厂路由逻辑"""

    def setUp(self):
        EmbedderFactory.reset()

    def tearDown(self):
        EmbedderFactory.reset()

    def test_disabled_mode(self):
        """disabled 模式返回 DisabledEmbedder"""
        with patch.object(EmbedderFactory, '_load_user_config', return_value=('disabled', {}, {})):
            embedder = EmbedderFactory.create()
        self.assertIsInstance(embedder, DisabledEmbedder)

    def test_unknown_mode_returns_legacy(self):
        """未知模式走 _create_legacy 兜底"""
        with patch.object(EmbedderFactory, '_load_user_config', return_value=('bogus', {}, {})):
            with patch.object(EmbedderFactory, '_create_legacy') as mock_legacy:
                mock_legacy.return_value = MagicMock(spec=BaseEmbedder)
                embedder = EmbedderFactory.create()
        mock_legacy.assert_called_once()

    def test_singleton(self):
        """create 应缓存单例"""
        with patch.object(EmbedderFactory, '_load_user_config', return_value=('disabled', {}, {})):
            e1 = EmbedderFactory.create()
            e2 = EmbedderFactory.create()
        self.assertIs(e1, e2)

    def test_reset_clears_singleton(self):
        """reset 清除缓存"""
        with patch.object(EmbedderFactory, '_load_user_config', return_value=('disabled', {}, {})):
            e1 = EmbedderFactory.create()
            EmbedderFactory.reset()
            e2 = EmbedderFactory.create()
        self.assertIsNot(e1, e2)

    def test_load_user_config_db_exception(self):
        """DB 不可用时返回默认 docker_first"""
        mock_cfg = MagicMock()
        type(mock_cfg).objects = PropertyMock(side_effect=Exception('DB error'))
        with patch('apps.user.models.UserEmbeddingConfig', mock_cfg):
            mode, api_cfg, docker_cfg = EmbedderFactory._load_user_config()
        self.assertEqual(mode, 'docker_first')

    def test_load_user_config_no_config(self):
        """DB 无配置记录时返回默认 docker_first"""
        mock_qs = MagicMock()
        mock_qs.first.return_value = None
        with patch('apps.user.models.UserEmbeddingConfig') as MockCfg:
            MockCfg.objects.order_by.return_value = mock_qs
            mode, api_cfg, docker_cfg = EmbedderFactory._load_user_config()
        self.assertEqual(mode, 'docker_first')

    def test_load_user_config_with_config(self):
        """DB 有配置记录时正确解析"""
        mock_config = MagicMock()
        mock_config.embedding_mode = 'api_only'
        mock_config.embedding_api_key = 'encrypted_key'
        mock_config.get_embedding_api_key.return_value = 'decrypted_key'
        mock_config.embedding_api_base_url = 'http://api'
        mock_config.embedding_api_model = 'model-1'
        mock_config.embedding_docker_url = 'http://docker'
        mock_config.embedding_docker_timeout = '10'

        mock_qs = MagicMock()
        mock_qs.first.return_value = mock_config

        with patch('apps.user.models.UserEmbeddingConfig') as MockCfg:
            MockCfg.objects.order_by.return_value = mock_qs
            mode, api_cfg, docker_cfg = EmbedderFactory._load_user_config()

        self.assertEqual(mode, 'api_only')
        self.assertEqual(api_cfg['api_key'], 'decrypted_key')
        self.assertEqual(api_cfg['base_url'], 'http://api')
        self.assertEqual(docker_cfg['url'], 'http://docker')

    def test_api_first_mode(self):
        """api_first 返回 FallbackEmbedder(API, Docker)"""
        api_cfg = {'api_key': 'k', 'base_url': 'http://api', 'model': 'm'}
        docker_cfg = {'url': 'http://docker', 'timeout': '10'}
        with patch.object(EmbedderFactory, '_load_user_config', return_value=('api_first', api_cfg, docker_cfg)):
            with patch.object(EmbedderFactory, '_create_api_embedder') as mock_api:
                with patch.object(EmbedderFactory, '_create_docker_embedder') as mock_docker:
                    mock_api.return_value = MagicMock(spec=BaseEmbedder)
                    mock_docker.return_value = MagicMock(spec=BaseEmbedder)
                    embedder = EmbedderFactory.create()
        self.assertIsInstance(embedder, FallbackEmbedder)

    def test_docker_first_mode(self):
        """docker_first 返回 FallbackEmbedder(Docker, API)"""
        api_cfg = {'api_key': 'k', 'base_url': 'http://api', 'model': 'm'}
        docker_cfg = {'url': 'http://docker', 'timeout': '10'}
        with patch.object(EmbedderFactory, '_load_user_config', return_value=('docker_first', api_cfg, docker_cfg)):
            with patch.object(EmbedderFactory, '_create_api_embedder') as mock_api:
                with patch.object(EmbedderFactory, '_create_docker_embedder') as mock_docker:
                    mock_api.return_value = MagicMock(spec=BaseEmbedder)
                    mock_docker.return_value = MagicMock(spec=BaseEmbedder)
                    embedder = EmbedderFactory.create()
        self.assertIsInstance(embedder, FallbackEmbedder)


# ──────────────────── DockerEmbedder ────────────────────

class DockerEmbedderTest(TestCase):
    """Docker Embedding 服务（mock requests）"""

    @patch('requests.get')
    @patch('requests.post')
    def test_embed_success(self, mock_post, mock_get):
        """正常返回 embedding"""
        mock_get.return_value = MagicMock(
            status_code=200, json=MagicMock(return_value={'model': 'test'})
        )
        mock_post.return_value = MagicMock(
            status_code=200,
            json=MagicMock(return_value={'embeddings': [[0.1, 0.2, 0.3]]}),
        )

        embedder = DockerEmbedder(url='http://embedding:8000/embed', timeout=5)
        result = embedder.embed('hello')

        self.assertEqual(result, [0.1, 0.2, 0.3])

    @patch('requests.get')
    @patch('requests.post')
    def test_embed_batch_success(self, mock_post, mock_get):
        """批量返回 embeddings"""
        mock_get.return_value = MagicMock(
            status_code=200, json=MagicMock(return_value={'model': 'test'})
        )
        mock_post.return_value = MagicMock(
            status_code=200,
            json=MagicMock(return_value={'embeddings': [[0.1], [0.2], [0.3]]}),
        )

        embedder = DockerEmbedder(url='http://embedding:8000/embed')
        results = embedder.embed_batch(['a', 'b', 'c'])

        self.assertEqual(len(results), 3)
        self.assertEqual(results[0], [0.1])
        self.assertEqual(results[2], [0.3])

    @patch('requests.get')
    def test_embed_batch_empty(self, mock_get):
        """空列表直接返回空"""
        mock_get.return_value = MagicMock(
            status_code=200, json=MagicMock(return_value={'model': 'test'})
        )

        embedder = DockerEmbedder(url='http://embedding:8000/embed')
        results = embedder.embed_batch([])
        self.assertEqual(results, [])


# ──────────────────── ApiEmbedder ────────────────────

class ApiEmbedderTest(TestCase):
    """API Embedding（mock OpenAI client）"""

    @patch('openai.OpenAI')
    def test_embed_success(self, MockOpenAI):
        """正常返回 embedding"""
        mock_client = MagicMock()
        MockOpenAI.return_value = mock_client

        mock_response = MagicMock()
        mock_response.data = [MagicMock(embedding=[0.1, 0.2])]
        mock_client.embeddings.create.return_value = mock_response

        embedder = ApiEmbedder(api_key='key', base_url='http://api', model='m')
        result = embedder.embed('hello')

        self.assertEqual(result, [0.1, 0.2])
        mock_client.embeddings.create.assert_called_once_with(input='hello', model='m')

    @patch('openai.OpenAI')
    def test_embed_batch_success(self, MockOpenAI):
        """批量返回 embeddings"""
        mock_client = MagicMock()
        MockOpenAI.return_value = mock_client

        mock_response = MagicMock()
        mock_response.data = [
            MagicMock(embedding=[0.1]),
            MagicMock(embedding=[0.2]),
        ]
        mock_client.embeddings.create.return_value = mock_response

        embedder = ApiEmbedder(api_key='key', base_url='http://api', model='m')
        results = embedder.embed_batch(['a', 'b'])

        self.assertEqual(results, [[0.1], [0.2]])
        mock_client.embeddings.create.assert_called_once_with(input=['a', 'b'], model='m')

    @patch('openai.OpenAI')
    def test_embed_batch_empty(self, MockOpenAI):
        """空列表直接返回空"""
        mock_client = MagicMock()
        MockOpenAI.return_value = mock_client

        embedder = ApiEmbedder(api_key='key', base_url='http://api', model='m')
        results = embedder.embed_batch([])

        self.assertEqual(results, [])
        mock_client.embeddings.create.assert_not_called()


# ──────────────────── _create_legacy ────────────────────

class CreateLegacyTest(TestCase):
    """_create_legacy Docker 优先、API 兜底"""

    def setUp(self):
        EmbedderFactory.reset()

    def tearDown(self):
        EmbedderFactory.reset()

    @patch('apps.knowledge.embedder.DockerEmbedder')
    def test_docker_success(self, MockDocker):
        """Docker 可用时返回 DockerEmbedder"""
        MockDocker.return_value = MagicMock(spec=BaseEmbedder)
        result = EmbedderFactory._create_legacy()
        MockDocker.assert_called_once()

    @patch('apps.knowledge.embedder.DockerEmbedder', side_effect=Exception('unavailable'))
    @patch('apps.knowledge.embedder.ApiEmbedder')
    def test_docker_fails_fallback_to_api(self, MockApi, MockDocker):
        """Docker 不可用时 fallback 到 API"""
        MockApi.return_value = MagicMock(spec=BaseEmbedder)
        result = EmbedderFactory._create_legacy()
        MockApi.assert_called_once()
