"""重试策略单测：可重试判定、退避重试、错误反馈回调（同步 / 异步）"""
import asyncio
from unittest.mock import patch

from django.test import SimpleTestCase

from agent.adapters.base import NonRetryableAdapterError, RetryableAdapterError
from agent.parsers.base import ParseError
from agent.retry import (
    build_async_retry,
    build_retry,
    call_with_retry,
    call_with_retry_async,
    is_retryable,
)


class _StatusError(Exception):
    def __init__(self, status_code):
        super().__init__(f'status {status_code}')
        self.status_code = status_code


class _NamedError(Exception):
    pass


class _AuthError(Exception):
    pass


_AuthError.__name__ = 'AuthenticationError'


class IsRetryableTest(SimpleTestCase):
    def test_adapter_errors(self):
        self.assertFalse(is_retryable(NonRetryableAdapterError('401')))
        self.assertTrue(is_retryable(RetryableAdapterError('429')))

    def test_parse_error_retryable(self):
        self.assertTrue(is_retryable(ParseError('bad json')))

    def test_builtin_network_errors(self):
        self.assertTrue(is_retryable(TimeoutError()))
        self.assertTrue(is_retryable(ConnectionError()))

    def test_status_code_branches(self):
        self.assertFalse(is_retryable(_StatusError(401)))
        self.assertFalse(is_retryable(_StatusError(422)))
        self.assertTrue(is_retryable(_StatusError(429)))
        self.assertTrue(is_retryable(_StatusError(503)))
        self.assertFalse(is_retryable(_StatusError(302)))

    def test_exception_name_fallback(self):
        self.assertFalse(is_retryable(_AuthError('denied')))

    def test_unknown_error_defaults_retryable(self):
        self.assertTrue(is_retryable(_NamedError('mystery')))


class BuildRetryTest(SimpleTestCase):
    @patch('time.sleep')
    def test_retries_then_succeeds(self, _sleep):
        calls = {'n': 0}
        retry_handler = build_retry(max_retries=3, base_wait=1)

        def flaky():
            calls['n'] += 1
            if calls['n'] < 3:
                raise _StatusError(503)
            return 'ok'

        self.assertEqual(retry_handler(flaky), 'ok')
        self.assertEqual(calls['n'], 3)

    @patch('time.sleep')
    def test_exhausts_and_reraises(self, _sleep):
        def always_fail():
            raise _StatusError(500)

        with self.assertRaises(_StatusError):
            call_with_retry(always_fail, max_retries=2, base_wait=1)

    @patch('time.sleep')
    def test_non_retryable_stops_immediately(self, _sleep):
        calls = {'n': 0}

        def fail_auth():
            calls['n'] += 1
            raise _StatusError(401)

        with self.assertRaises(_StatusError):
            call_with_retry(fail_auth, max_retries=3, base_wait=1)
        self.assertEqual(calls['n'], 1)

    @patch('time.sleep')
    def test_on_retry_callback_receives_attempts(self, _sleep):
        attempts = []
        retry_handler = build_retry(max_retries=3, base_wait=1,
                                    on_retry=lambda n, exc: attempts.append((n, str(exc))))

        def flaky():
            raise _StatusError(503)

        with self.assertRaises(_StatusError):
            retry_handler(flaky)
        self.assertEqual([n for n, _ in attempts], [1, 2])

    def test_max_retries_minimum_one(self):
        calls = {'n': 0}

        def fail():
            calls['n'] += 1
            raise _StatusError(400)

        with self.assertRaises(_StatusError):
            call_with_retry(fail, max_retries=0, base_wait=1)
        self.assertEqual(calls['n'], 1)


class BuildAsyncRetryTest(SimpleTestCase):
    """plan 12.4：异步重试器，语义与同步版完全一致

    `base_wait=0 / max_wait=0` 让 tenacity 的退避等待为 0，测试无需 patch sleep。
    """

    def test_async_retries_then_succeeds(self):
        calls = {'n': 0}

        async def flaky():
            calls['n'] += 1
            if calls['n'] < 3:
                raise _StatusError(503)
            return 'ok'

        result = asyncio.run(call_with_retry_async(flaky, max_retries=3, base_wait=0, max_wait=0))
        self.assertEqual(result, 'ok')
        self.assertEqual(calls['n'], 3)

    def test_async_exhausts_and_reraises_original(self):
        async def always_fail():
            raise _StatusError(500)

        with self.assertRaises(_StatusError):
            asyncio.run(call_with_retry_async(always_fail, max_retries=2, base_wait=0, max_wait=0))

    def test_async_non_retryable_stops_immediately(self):
        calls = {'n': 0}

        async def fail_auth():
            calls['n'] += 1
            raise _StatusError(401)

        with self.assertRaises(_StatusError):
            asyncio.run(call_with_retry_async(fail_auth, max_retries=3, base_wait=0, max_wait=0))
        self.assertEqual(calls['n'], 1)

    def test_async_on_retry_callback_receives_attempts(self):
        attempts = []

        async def flaky():
            raise _StatusError(503)

        retrying = build_async_retry(
            max_retries=3, base_wait=0, max_wait=0,
            on_retry=lambda n, exc: attempts.append((n, str(exc))),
        )
        with self.assertRaises(_StatusError):
            asyncio.run(retrying(flaky))
        self.assertEqual([n for n, _ in attempts], [1, 2])
