"""
Reranker 工厂与组件测试

覆盖范围：
- DisabledReranker：占位返回原文顺序
- FallbackReranker：主备切换逻辑
- RerankerFactory：路由逻辑（disabled / unknown / create_optional / 单例）
- DockerReranker / ApiReranker：请求与响应解析（mock）

运行命令:
    python manage.py test apps.knowledge.tests.test_reranker --keepdb -v2
"""
from unittest.mock import MagicMock, PropertyMock, patch

from django.test import TestCase

from apps.knowledge.reranker import (
    ApiReranker,
    BaseReranker,
    DisabledReranker,
    DockerReranker,
    FallbackReranker,
    RerankResult,
    RerankerFactory,
)


# ──────────────────── DisabledReranker ────────────────────

class DisabledRerankerTest(TestCase):
    """占位实现：返回原文顺序"""

    def test_returns_original_order(self):
        """按文档原始顺序返回，分数递减"""
        reranker = DisabledReranker()
        docs = ['doc_a', 'doc_b', 'doc_c']
        results = reranker.rerank('query', docs)

        self.assertEqual(len(results), 3)
        for i, r in enumerate(results):
            self.assertIsInstance(r, RerankResult)
            self.assertEqual(r.index, i)
            self.assertEqual(r.text, docs[i])
            self.assertAlmostEqual(r.relevance_score, 1.0 - i * 0.01)

    def test_top_n_limits_results(self):
        """top_n 参数截断结果"""
        reranker = DisabledReranker()
        docs = ['a', 'b', 'c', 'd', 'e']
        results = reranker.rerank('query', docs, top_n=2)

        self.assertEqual(len(results), 2)
        self.assertEqual(results[0].text, 'a')
        self.assertEqual(results[1].text, 'b')

    def test_top_n_none_returns_all(self):
        """top_n=None 返回全部"""
        reranker = DisabledReranker()
        docs = ['a', 'b']
        results = reranker.rerank('query', docs, top_n=None)
        self.assertEqual(len(results), 2)

    def test_empty_documents(self):
        """空文档列表返回空结果"""
        reranker = DisabledReranker()
        results = reranker.rerank('query', [])
        self.assertEqual(results, [])


# ──────────────────── FallbackReranker ────────────────────

class FallbackRerankerTest(TestCase):
    """主备切换"""

    def test_primary_success(self):
        """主 reranker 成功时直接返回结果"""
        primary = MagicMock(spec=BaseReranker)
        expected = [RerankResult(index=0, relevance_score=0.9, text='doc')]
        primary.rerank.return_value = expected

        fallback = MagicMock(spec=BaseReranker)
        fb = FallbackReranker(primary, fallback, 'primary_name', 'fallback_name')

        result = fb.rerank('query', ['doc'], top_n=1)

        self.assertEqual(result, expected)
        primary.rerank.assert_called_once_with('query', ['doc'], 1)
        fallback.rerank.assert_not_called()

    def test_primary_failure_falls_back(self):
        """主 reranker 抛异常时切换到备"""
        primary = MagicMock(spec=BaseReranker)
        primary.rerank.side_effect = ConnectionError('timeout')

        fallback = MagicMock(spec=BaseReranker)
        expected = [RerankResult(index=0, relevance_score=0.5, text='fallback_doc')]
        fallback.rerank.return_value = expected

        fb = FallbackReranker(primary, fallback, 'primary_name', 'fallback_name')
        result = fb.rerank('query', ['fallback_doc'])

        self.assertEqual(result, expected)
        fallback.rerank.assert_called_once()

    def test_both_fail_raises(self):
        """主备都失败时抛出备的异常"""
        primary = MagicMock(spec=BaseReranker)
        primary.rerank.side_effect = ConnectionError('primary error')

        fallback = MagicMock(spec=BaseReranker)
        fallback.rerank.side_effect = RuntimeError('fallback error')

        fb = FallbackReranker(primary, fallback)
        with self.assertRaises(RuntimeError):
            fb.rerank('query', ['doc'])


# ──────────────────── RerankerFactory ────────────────────

class RerankerFactoryTest(TestCase):
    """工厂路由逻辑"""

    def setUp(self):
        """每个测试前清除单例缓存"""
        RerankerFactory.reset()

    def tearDown(self):
        RerankerFactory.reset()

    def test_disabled_mode(self):
        """配置 disabled 时返回 DisabledReranker"""
        with patch.object(RerankerFactory, '_load_user_config', return_value=('disabled', {}, {})):
            reranker = RerankerFactory.create()
        self.assertIsInstance(reranker, DisabledReranker)

    def test_unknown_mode_returns_disabled(self):
        """未知模式兜底 DisabledReranker"""
        with patch.object(RerankerFactory, '_load_user_config', return_value=('bogus_mode', {}, {})):
            reranker = RerankerFactory.create()
        self.assertIsInstance(reranker, DisabledReranker)

    def test_create_optional_returns_none_for_disabled(self):
        """disabled 模式下 create_optional 返回 None"""
        with patch.object(RerankerFactory, '_load_user_config', return_value=('disabled', {}, {})):
            result = RerankerFactory.create_optional()
        self.assertIsNone(result)

    def test_create_optional_returns_reranker_for_active(self):
        """非 disabled 模式下 create_optional 返回 Reranker 实例"""
        api_cfg = {'api_key': 'key', 'base_url': 'http://api', 'model': 'm'}
        with patch.object(RerankerFactory, '_load_user_config', return_value=('api_only', api_cfg, {})):
            with patch.object(RerankerFactory, '_create_api_reranker') as mock_create:
                mock_create.return_value = MagicMock(spec=BaseReranker)
                result = RerankerFactory.create_optional()
        self.assertIsNotNone(result)

    def test_singleton(self):
        """create 应缓存单例"""
        with patch.object(RerankerFactory, '_load_user_config', return_value=('disabled', {}, {})):
            r1 = RerankerFactory.create()
            r2 = RerankerFactory.create()
        self.assertIs(r1, r2)

    def test_reset_clears_singleton(self):
        """reset 应清除缓存的单例"""
        with patch.object(RerankerFactory, '_load_user_config', return_value=('disabled', {}, {})):
            r1 = RerankerFactory.create()
            RerankerFactory.reset()
            r2 = RerankerFactory.create()
        # 重新 create 后应得到新实例
        self.assertIsNot(r1, r2)

    def test_load_user_config_db_exception_returns_disabled(self):
        """数据库不可用时应兜底 disabled"""
        mock_cfg = MagicMock()
        type(mock_cfg).objects = PropertyMock(side_effect=Exception('DB error'))
        with patch('apps.user.models.UserEmbeddingConfig', mock_cfg):
            mode, api_cfg, docker_cfg = RerankerFactory._load_user_config()
        self.assertEqual(mode, 'disabled')

    def test_api_first_mode(self):
        """api_first 模式返回 FallbackReranker(API, Docker)"""
        api_cfg = {'api_key': 'k', 'base_url': 'http://api', 'model': 'm'}
        docker_cfg = {'url': 'http://docker', 'timeout': '10'}
        with patch.object(RerankerFactory, '_load_user_config', return_value=('api_first', api_cfg, docker_cfg)):
            with patch.object(RerankerFactory, '_create_api_reranker') as mock_api:
                with patch.object(RerankerFactory, '_create_docker_reranker') as mock_docker:
                    mock_api.return_value = MagicMock(spec=BaseReranker)
                    mock_docker.return_value = MagicMock(spec=BaseReranker)
                    reranker = RerankerFactory.create()

        self.assertIsInstance(reranker, FallbackReranker)

    def test_docker_first_mode(self):
        """docker_first 模式返回 FallbackReranker(Docker, API)"""
        api_cfg = {'api_key': 'k', 'base_url': 'http://api', 'model': 'm'}
        docker_cfg = {'url': 'http://docker', 'timeout': '10'}
        with patch.object(RerankerFactory, '_load_user_config', return_value=('docker_first', api_cfg, docker_cfg)):
            with patch.object(RerankerFactory, '_create_api_reranker') as mock_api:
                with patch.object(RerankerFactory, '_create_docker_reranker') as mock_docker:
                    mock_api.return_value = MagicMock(spec=BaseReranker)
                    mock_docker.return_value = MagicMock(spec=BaseReranker)
                    reranker = RerankerFactory.create()

        self.assertIsInstance(reranker, FallbackReranker)


# ──────────────────── DockerReranker ────────────────────

class DockerRerankerTest(TestCase):
    """Docker Rerank 服务（mock requests）"""

    @patch('requests.get')
    @patch('requests.post')
    def test_rerank_success(self, mock_post, mock_get):
        """正常返回 rerank 结果"""
        mock_get.return_value = MagicMock(
            status_code=200, json=MagicMock(return_value={'model': 'test'})
        )
        mock_post.return_value = MagicMock(
            status_code=200,
            json=MagicMock(return_value={
                'results': [
                    {'index': 1, 'relevance_score': 0.9},
                    {'index': 0, 'relevance_score': 0.5},
                ]
            }),
        )

        reranker = DockerReranker(url='http://rerank:8000/rerank', timeout=5)
        docs = ['doc_a', 'doc_b']
        results = reranker.rerank('query', docs, top_n=2)

        self.assertEqual(len(results), 2)
        self.assertEqual(results[0].text, 'doc_b')  # index=1
        self.assertAlmostEqual(results[0].relevance_score, 0.9)

    @patch('requests.get')
    @patch('requests.post')
    def test_rerank_out_of_range_index(self, mock_post, mock_get):
        """index 超出文档列表范围时 text 应为空字符串"""
        mock_get.return_value = MagicMock(
            status_code=200, json=MagicMock(return_value={'model': 'test'})
        )
        mock_post.return_value = MagicMock(
            status_code=200,
            json=MagicMock(return_value={
                'results': [{'index': 999, 'relevance_score': 0.1}]
            }),
        )

        reranker = DockerReranker(url='http://rerank:8000/rerank')
        results = reranker.rerank('query', ['doc_a'])
        self.assertEqual(results[0].text, '')


# ──────────────────── ApiReranker ────────────────────

class ApiRerankerTest(TestCase):
    """云 Rerank API（mock requests）"""

    @patch('requests.post')
    def test_rerank_success(self, mock_post):
        """正常返回 rerank 结果"""
        mock_post.return_value = MagicMock(
            status_code=200,
            json=MagicMock(return_value={
                'results': [
                    {'index': 0, 'relevance_score': 0.95},
                ]
            }),
        )

        reranker = ApiReranker(api_key='test_key', base_url='http://api', model='test_model')
        results = reranker.rerank('query', ['doc_a'])

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].text, 'doc_a')
        self.assertAlmostEqual(results[0].relevance_score, 0.95)

        # 验证请求参数
        call_kwargs = mock_post.call_args
        self.assertIn('/rerank', call_kwargs[0][0])
        payload = call_kwargs[1]['json']
        self.assertEqual(payload['model'], 'test_model')
        self.assertEqual(payload['query'], 'query')
        self.assertIn('Authorization', call_kwargs[1]['headers'])

    @patch('requests.post')
    def test_rerank_with_top_n(self, mock_post):
        """top_n 参数应传递到请求"""
        mock_post.return_value = MagicMock(
            status_code=200,
            json=MagicMock(return_value={'results': []}),
        )

        reranker = ApiReranker(api_key='k', base_url='http://api', model='m')
        reranker.rerank('query', ['a', 'b', 'c'], top_n=2)

        payload = mock_post.call_args[1]['json']
        self.assertEqual(payload['top_n'], 2)
