"""`novel_agent/middleware.py::TraceIdMiddleware` 测试

覆盖：trace_id 沿用 / 兜底、响应头回传、请求日志落库、排除路径、流式标记、
项目归属解析、日志写失败不影响响应。

运行命令:
    python manage.py test novel_agent.tests.test_trace_middleware --keepdb
"""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.http import JsonResponse, StreamingHttpResponse
from django.test import RequestFactory, TestCase

from agent.trace import get_trace_id
from apps.llm.models import ApiRequestLog
from apps.project.models import ProjectList
from novel_agent.middleware import (
    _normalize_project_id,
    TraceIdMiddleware,
)

User = get_user_model()

VALID_TRACE = 'trace1234567890'


def _passthrough(response):
    """构造一个直接返回给定响应的 `get_response`"""
    def get_response(request):
        return response
    return get_response


class NormalizeProjectIdTest(TestCase):
    """`X-Project-Id` 头归一：只认正整数，其余返回 0（留空）"""

    def test_accepts_positive_integer(self):
        self.assertEqual(_normalize_project_id('12'), 12)
        self.assertEqual(_normalize_project_id(12), 12)
        self.assertEqual(_normalize_project_id(' 7 '), 7)

    def test_rejects_blank_and_illegal(self):
        self.assertEqual(_normalize_project_id(None), 0)
        self.assertEqual(_normalize_project_id(''), 0)
        self.assertEqual(_normalize_project_id('abc'), 0)
        self.assertEqual(_normalize_project_id('0'), 0)
        self.assertEqual(_normalize_project_id('-3'), 0)


class TraceIdMiddlewareTest(TestCase):
    """中间件请求 / 响应阶段行为"""

    def setUp(self):
        self.factory = RequestFactory()
        self.user = User.objects.create_user(username='trace_user', password='pwd12345')
        self.project = ProjectList.objects.create(user=self.user, title='追踪项目')

    def tearDown(self):
        from agent.trace import set_trace_id
        set_trace_id('')

    # ---------- 请求阶段 ----------

    def test_reuses_valid_header_trace_id(self):
        request = self.factory.get('/api/llm/failures/', HTTP_X_TRACE_ID=VALID_TRACE)
        request.user = self.user

        response = TraceIdMiddleware(_passthrough(JsonResponse({'ok': True})))(request)

        self.assertEqual(request.trace_id, VALID_TRACE)
        self.assertEqual(get_trace_id(), VALID_TRACE)
        self.assertEqual(response['X-Trace-Id'], VALID_TRACE)
        self.assertEqual(ApiRequestLog.objects.get().trace_id, VALID_TRACE)

    def test_generates_trace_id_when_header_missing_or_illegal(self):
        for raw in (None, 'bad value!', 'x' * 60):
            ApiRequestLog.objects.all().delete()
            extra = {'HTTP_X_TRACE_ID': raw} if raw is not None else {}
            request = self.factory.get('/api/llm/failures/', **extra)
            request.user = self.user

            response = TraceIdMiddleware(_passthrough(JsonResponse({})))(request)

            self.assertEqual(len(request.trace_id), 32)
            self.assertNotEqual(request.trace_id, raw)
            self.assertEqual(response['X-Trace-Id'], request.trace_id)

    # ---------- 写入范围 ----------

    def test_non_api_path_is_not_logged(self):
        request = self.factory.get('/login/')
        request.user = self.user

        TraceIdMiddleware(_passthrough(JsonResponse({})))(request)

        self.assertEqual(ApiRequestLog.objects.count(), 0)

    def test_excluded_paths_are_not_logged(self):
        for path in ('/api/generation-tasks/',
                     '/api/generation-tasks/12/',
                     '/api/llm/api-requests/',
                     '/api/llm/trace-summary/'):
            ApiRequestLog.objects.all().delete()
            request = self.factory.get(path)
            request.user = self.user

            TraceIdMiddleware(_passthrough(JsonResponse({})))(request)

            self.assertEqual(ApiRequestLog.objects.count(), 0, path)

    # ---------- 响应阶段落库 ----------

    def test_writes_streaming_flag_and_duration(self):
        request = self.factory.get('/api/llm/failures/')
        request.user = self.user

        response = StreamingHttpResponse(iter([b'data']))
        TraceIdMiddleware(_passthrough(response))(request)

        log = ApiRequestLog.objects.get()
        self.assertTrue(log.is_streaming)
        self.assertGreaterEqual(log.duration_ms, 0)
        self.assertEqual(log.method, 'GET')
        self.assertEqual(log.status_code, 200)

    def test_non_streaming_response_flag_is_false(self):
        request = self.factory.get('/api/llm/failures/')
        request.user = self.user

        TraceIdMiddleware(_passthrough(JsonResponse({}, status=500)))(request)

        log = ApiRequestLog.objects.get()
        self.assertFalse(log.is_streaming)
        self.assertEqual(log.status_code, 500)

    def test_anonymous_request_logs_without_user(self):
        request = self.factory.get('/api/llm/failures/')

        TraceIdMiddleware(_passthrough(JsonResponse({}, status=401)))(request)

        log = ApiRequestLog.objects.get()
        self.assertIsNone(log.user)
        self.assertEqual(log.status_code, 401)

    def test_project_from_header(self):
        request = self.factory.get('/api/llm/failures/',
                                   HTTP_X_PROJECT_ID=str(self.project.id))
        request.user = self.user

        TraceIdMiddleware(_passthrough(JsonResponse({})))(request)

        self.assertEqual(ApiRequestLog.objects.get().project_id, self.project.id)

    def test_project_falls_back_to_url_kwargs(self):
        request = self.factory.get('/api/llm/failures/')
        request.user = self.user
        request.resolver_match = SimpleNamespace(kwargs={'project_id': str(self.project.id)})

        TraceIdMiddleware(_passthrough(JsonResponse({})))(request)

        self.assertEqual(ApiRequestLog.objects.get().project_id, self.project.id)

    def test_illegal_project_header_and_no_resolver_leaves_blank(self):
        request = self.factory.get('/api/llm/failures/', HTTP_X_PROJECT_ID='abc')
        request.user = self.user

        TraceIdMiddleware(_passthrough(JsonResponse({})))(request)

        self.assertIsNone(ApiRequestLog.objects.get().project_id)

    def test_project_retry_without_project_on_create_failure(self):
        """带 `project` 落库失败（如外键不存在）→ 降级去掉 `project` 重试一次"""
        request = self.factory.get('/api/llm/failures/',
                                   HTTP_X_PROJECT_ID=str(self.project.id))
        request.user = self.user

        with patch('apps.llm.models.ApiRequestLog.objects.create',
                   side_effect=[RuntimeError('fk broken'), MagicMock()]) as create_mock:
            TraceIdMiddleware(_passthrough(JsonResponse({})))(request)

        self.assertEqual(create_mock.call_count, 2)
        self.assertEqual(create_mock.call_args_list[0].kwargs['project'], self.project)
        self.assertIsNone(create_mock.call_args_list[1].kwargs['project'])

    def test_log_failure_does_not_break_response(self):
        request = self.factory.get('/api/llm/failures/')
        request.user = self.user
        response = JsonResponse({'ok': True})

        with patch('apps.llm.models.ApiRequestLog.objects.create',
                   side_effect=RuntimeError('db down')) as create_mock:
            result = TraceIdMiddleware(_passthrough(response))(request)

        self.assertIs(result, response)
        self.assertGreaterEqual(create_mock.call_count, 1)

    def test_header_write_failure_does_not_break_response(self):
        """响应头写失败（如响应对象不可变）只告警，不影响响应本身"""
        request = self.factory.get('/api/llm/failures/')
        request.user = self.user
        response = MagicMock()
        response.status_code = 200
        response.__setitem__.side_effect = RuntimeError('immutable')

        result = TraceIdMiddleware(_passthrough(response))(request)

        self.assertIs(result, response)
        self.assertEqual(ApiRequestLog.objects.count(), 1)

    # ---------- 异常暂存 ----------

    def test_process_exception_stores_truncated_message(self):
        request = self.factory.get('/api/llm/failures/')
        middleware = TraceIdMiddleware(_passthrough(JsonResponse({})))

        middleware.process_exception(request, ValueError('x' * 1000))

        self.assertEqual(len(request._trace_error), 500)

    def test_process_exception_returns_none(self):
        request = self.factory.get('/api/llm/failures/')
        middleware = TraceIdMiddleware(_passthrough(JsonResponse({})))

        self.assertIsNone(middleware.process_exception(request, ValueError('boom')))


class TraceIdMiddlewareIntegrationTest(TestCase):
    """走完整中间件栈：未登录的 `/api/` 请求 401 也要留下痕迹"""

    def test_unauthenticated_api_request_is_logged(self):
        response = self.client.get('/api/llm/failures/')

        self.assertEqual(response.status_code, 401)
        self.assertTrue(response['X-Trace-Id'])

        log = ApiRequestLog.objects.get()
        self.assertEqual(log.status_code, 401)
        self.assertIsNone(log.user)
        self.assertEqual(log.trace_id, response['X-Trace-Id'])

    def test_trace_id_header_is_echoed_through_full_stack(self):
        response = self.client.get('/api/llm/failures/', HTTP_X_TRACE_ID=VALID_TRACE)

        self.assertEqual(response['X-Trace-Id'], VALID_TRACE)
        self.assertEqual(ApiRequestLog.objects.get().trace_id, VALID_TRACE)
