import time

from django.http import JsonResponse, StreamingHttpResponse
from django.shortcuts import redirect
from django.conf import settings
from django.contrib.auth.models import User
from loguru import logger
from rest_framework_simplejwt.tokens import AccessToken
from rest_framework_simplejwt.exceptions import InvalidToken
import json

from agent.trace import get_trace_id, new_trace_id, normalize_trace_id, set_trace_id


#: 请求日志**排除**的路径（子串匹配）。集中定义便于日后调整。
#: - `/generation-tasks/`：前端高频轮询任务状态（列表 / 详情 / stop / restart），
#:   全记会自我放大（一个开着的标签页即可产生上万条）
#: - 两个日志 / 聚合接口自身：防「查日志的行为本身又产生日志」的递归放大
API_REQUEST_LOG_EXCLUDE_PATHS = (
    '/generation-tasks/',
    '/api/llm/api-requests/',
    '/api/llm/trace-summary/',
)

#: 请求日志只覆盖 `/api/` 前缀
API_REQUEST_LOG_PREFIX = '/api/'

#: 请求日志错误信息落库长度上限（与 `ApiRequestLog.error` 的 max_length 对齐）
API_REQUEST_LOG_ERROR_MAX = 500


def _normalize_project_id(raw) -> int:
    """把 `X-Project-Id` 头归一为**正整数**，非法/缺失返回 `0`（表示留空）"""
    try:
        value = int(str(raw or '').strip())
    except (TypeError, ValueError):
        return 0
    return value if value > 0 else 0


def _authenticate_jwt(request):
    """
    尝试从请求头解析 JWT token，返回用户或 None
    """
    auth_header = request.headers.get('Authorization', '')
    if not auth_header.startswith('Bearer '):
        return None

    token = auth_header[7:]
    if not token:
        return None

    try:
        access_token = AccessToken(token)
        user_id = access_token['user_id']
        user = User.objects.get(id=user_id)
        return user
    except (InvalidToken, User.DoesNotExist, Exception):
        return None


class TraceIdMiddleware:
    """请求级追踪标识 + 全量 API 请求日志

    - 请求阶段：优先沿用前端经 `X-Trace-Id` 回传的值（合法时），非法 / 缺失则兜底生成；
      写入 `request.trace_id`，并注入 contextvar 供 LLM 调用层（`agent/trace.py`）读取
    - 响应阶段：响应头回传 `X-Trace-Id`（供前端对账），并写一条 `ApiRequestLog`

    **插入位置必须在 `JWTAuthenticationMiddleware` 之前**（`settings.MIDDLEWARE`）：
    1. JWT 中间件对未登录 `/api/` 请求**直接返回 401 且不再向内调用**，但该响应仍会回穿本
       中间件（响应阶段逆序执行），因此 401 也能被记录；
    2. 响应阶段要读 `request.user`，而它由 JWT 中间件在请求阶段写入。
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        trace_id = normalize_trace_id(request.headers.get('X-Trace-Id')) or new_trace_id()
        request.trace_id = trace_id
        set_trace_id(trace_id)

        started = time.monotonic()
        response = self.get_response(request)
        # 流式响应下 `get_response` 返回时 body 尚未产出，此处耗时即**首字节耗时（TTFB）**
        duration_ms = int((time.monotonic() - started) * 1000)

        try:
            response['X-Trace-Id'] = trace_id
        except Exception as e:
            logger.warning(f'[TraceIdMiddleware] 写响应头失败: {e}')

        self._write_log(request, response, trace_id, duration_ms)
        return response

    def process_exception(self, request, exception):
        """暂存异常文本，供响应阶段落库（Django 会把它转成 500 响应再回穿本中间件）"""
        request._trace_error = str(exception or '')[:API_REQUEST_LOG_ERROR_MAX]
        return None

    def _should_log(self, request) -> bool:
        """仅记录 `/api/` 请求，并排除高频轮询与日志查询接口自身"""
        path = request.path or ''
        if not path.startswith(API_REQUEST_LOG_PREFIX):
            return False
        return not any(exclude in path for exclude in API_REQUEST_LOG_EXCLUDE_PATHS)

    def _resolve_project_id(self, request) -> int:
        """项目归属：`X-Project-Id` 头优先，兜底读 URL 捕获的 `project_id`"""
        project_id = _normalize_project_id(request.headers.get('X-Project-Id'))
        if project_id:
            return project_id
        match = getattr(request, 'resolver_match', None)
        if match is not None:
            return _normalize_project_id(match.kwargs.get('project_id'))
        return 0

    def _write_log(self, request, response, trace_id: str, duration_ms: int) -> None:
        """写请求日志；任何失败都只告警，绝不影响响应"""
        if not self._should_log(request):
            return
        try:
            from apps.llm.models import ApiRequestLog
            from apps.project.models import ProjectList

            user = getattr(request, 'user', None)
            if user is not None and not getattr(user, 'is_authenticated', False):
                user = None

            project = None
            project_id = self._resolve_project_id(request)
            if project_id:
                project = ProjectList.objects.filter(id=project_id).first()

            payload = dict(
                trace_id=trace_id,
                user=user,
                method=(request.method or '')[:8],
                path=(request.path or '')[:255],
                status_code=getattr(response, 'status_code', 0) or 0,
                duration_ms=duration_ms,
                is_streaming=isinstance(response, StreamingHttpResponse),
                error=getattr(request, '_trace_error', '')[:API_REQUEST_LOG_ERROR_MAX],
            )
            try:
                ApiRequestLog.objects.create(project=project, **payload)
            except Exception as e:
                # `project` 可能指向不存在 / 跨库的项目 → 降级去掉 project 重试一次
                logger.warning(f'[TraceIdMiddleware] 带 project 写日志失败，降级重试: {e}')
                ApiRequestLog.objects.create(project=None, **payload)
        except Exception as e:
            logger.warning(f'[TraceIdMiddleware] 写请求日志失败: {e}')


class JWTAuthenticationMiddleware:
    """
    JWT 认证中间件
    - API 请求：强制 JWT 认证，无 token 返回 401
    - 页面请求：无 token 重定向登录页，有 token 放行
    """
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path

        # API 认证路径放行（登录、刷新 token、获取公钥等）
        api_auth_paths = [
            '/api/auth/refresh/',
            '/api/auth/public-key/',
        ]
        if any(path.startswith(p) for p in api_auth_paths):
            return self.get_response(request)

        # 尝试 JWT 认证
        user = _authenticate_jwt(request)

        if user:
            request.user = user

        # API 请求必须有有效 token
        if path.startswith('/api/'):
            if not user:
                return JsonResponse({'success': False, 'error': '请先登录'}, status=401)
            return self.get_response(request)

        # 页面请求处理
        public_pages = [
            '/login/',
            '/reset-password/',
            '/admin/',
            '/static/',
            '/',  # 根路径（会重定向到 index.html）
            '/index.html',  # index.html 公开，前端检查认证
            '/project.html',
            '/outline.html',
            '/token.html',
            '/llm_config.html',
            '/volume.html',
            '/content.html',
            '/worldview_builder.html',
            '/character.html',
            '/chapter.html',
            '/register.html',
            '/reset_password.html',
            '/login.html',
        ]

        if any(path.startswith(p) for p in public_pages):
            return self.get_response(request)

        # 无 token 且非公开页面 → 重定向登录
        if not user:
            return redirect(f'{settings.LOGIN_URL}?next={request.path}')

        return self.get_response(request)


class LoginRequiredMiddleware:
    """
    已废弃，功能合并到 JWTAuthenticationMiddleware
    保留此类以避免 settings.py 报错
    """
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)
