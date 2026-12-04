"""LLM 域视图（失败分析 + 服务商预设 CRUD）

路由前缀：`/api/llm/`
"""
import re

from loguru import logger
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from novel_agent.authentication import JWTAuthentication

from .services import (
    DEFAULT_PAGE_SIZE,
    ORDER_CHOICES,
    ORDER_WASTED_COST,
    aggregate_by_trace,
    aggregate_failure_trends,
    aggregate_failures,
    can_edit_provider_presets,
    delete_provider_preset,
    get_provider_presets,
    list_api_request_logs,
    provider_preset_exists,
    upsert_provider_preset,
)

#: 服务商 `code` 允许的字符（与 `ProviderPreset.code` 的 max_length 等宽）
_CODE_PATTERN = re.compile(r'^[a-z0-9][a-z0-9_-]{0,31}$')


def _is_truthy(value) -> bool:
    """查询串布尔开关（`1` / `true` / `yes` / `on`）"""
    return str(value or '').strip().lower() in ('1', 'true', 'yes', 'on')


def _positive_int(value, default: int) -> int:
    """查询串整数（空 / 非法 → default；分页参数越界由服务层再夹一次）"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class ApiLLMTrendsView(APIView):
    """LLM 失败趋势 + 排行（折线图 + 柱状图）

    GET /api/llm/trends/?start=&end=&project_id=&exclude_legacy=
    """

    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        try:
            data = aggregate_failure_trends(
                user=request.user,
                start=request.GET.get('start'),
                end=request.GET.get('end'),
                project_id=request.GET.get('project_id'),
                exclude_legacy=_is_truthy(request.GET.get('exclude_legacy')),
            )
        except Exception as e:
            logger.error(f'趋势聚合报错: {e}')
            return Response({'success': False, 'message': 'internal server error'},
                            status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        return Response({'success': True, **data})


class ApiLLMFailuresView(APIView):
    """LLM 失败分析（模块 · 提示词 · 失败原因 三元组 + 分面筛选 + 分页）

    GET /api/llm/failures/?start=&end=&project_id=&module=&scene=&error_type=
        &order_by=&exclude_legacy=&page=&page_size=
    """

    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        order_by = request.GET.get('order_by') or ORDER_WASTED_COST
        if order_by not in ORDER_CHOICES:
            order_by = ORDER_WASTED_COST
        try:
            data = aggregate_failures(
                user=request.user,
                start=request.GET.get('start'),
                end=request.GET.get('end'),
                project_id=request.GET.get('project_id'),
                module=request.GET.get('module') or None,
                scene=request.GET.get('scene') or None,
                error_type=request.GET.get('error_type') or None,
                order_by=order_by,
                exclude_legacy=_is_truthy(request.GET.get('exclude_legacy')),
                page=_positive_int(request.GET.get('page'), 1),
                page_size=_positive_int(request.GET.get('page_size'), DEFAULT_PAGE_SIZE),
            )
        except Exception as e:
            logger.error(f'失败分析聚合报错: {e}')
            return Response({'success': False, 'message': 'internal server error'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        return Response({'success': True, **data})


class ApiLLMTraceSummaryView(APIView):
    """按任务（`trace_id`）聚合的 Token 用量

    GET /api/llm/trace-summary/?start=&end=&project_id=&page=&page_size=
    「一次前端请求 = 一行」，回答「这次操作总共花了多少」。
    """

    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        try:
            data = aggregate_by_trace(
                user=request.user,
                start=request.GET.get('start'),
                end=request.GET.get('end'),
                project_id=request.GET.get('project_id'),
                page=_positive_int(request.GET.get('page'), 1),
                page_size=_positive_int(request.GET.get('page_size'), DEFAULT_PAGE_SIZE),
            )
        except Exception as e:
            logger.error(f'按任务聚合报错: {e}')
            return Response({'success': False, 'message': 'internal server error'},
                            status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        return Response({'success': True, **data})


class ApiLLMApiRequestsView(APIView):
    """全量 API 请求日志

    GET /api/llm/api-requests/?start=&end=&project_id=&path=&status_code=&page=&page_size=
    """

    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        try:
            data = list_api_request_logs(
                user=request.user,
                start=request.GET.get('start'),
                end=request.GET.get('end'),
                project_id=request.GET.get('project_id'),
                path=request.GET.get('path'),
                status_code=request.GET.get('status_code'),
                page=_positive_int(request.GET.get('page'), 1),
                page_size=_positive_int(request.GET.get('page_size'), DEFAULT_PAGE_SIZE),
            )
        except Exception as e:
            logger.error(f'请求日志查询报错: {e}')
            return Response({'success': False, 'message': 'internal server error'},
                            status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        return Response({'success': True, **data})


class ApiProviderPresetsView(APIView):
    """服务商预设列表 / 新增

    GET  /api/llm/provider-presets/
    POST /api/llm/provider-presets/   body: {'code': 'xxx', 'name': ..., 'models': [...]}
    """

    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        try:
            presets = get_provider_presets()
        except Exception as e:
            logger.error(f'读取服务商预设报错: {e}')
            return Response({'success': False, 'message': 'internal server error'},
                            status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        return Response({
            'success': True,
            'provider_presets': presets,
            'can_edit': can_edit_provider_presets(request.user),
        })

    def post(self, request):
        if not can_edit_provider_presets(request.user):
            return Response({'success': False, 'message': '无权限编辑服务商预设'},
                            status=status.HTTP_403_FORBIDDEN)
        code = str(request.data.get('code') or '').strip().lower()
        if not _CODE_PATTERN.match(code):
            return Response(
                {'success': False,
                 'message': 'code 只能由小写字母 / 数字 / 下划线 / 连字符组成，长度 1~32'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if provider_preset_exists(code):
            return Response({'success': False, 'message': f'服务商 {code} 已存在'},
                            status=status.HTTP_409_CONFLICT)
        payload = _validated_preset_payload(request.data)
        if payload is None:
            return Response({'success': False, 'message': 'models 必须是对象数组，且每项含 name'},
                            status=status.HTTP_400_BAD_REQUEST)
        try:
            upsert_provider_preset(code, payload)
        except Exception as e:
            logger.error(f'新增服务商预设报错: {e}')
            return Response({'success': False, 'message': 'internal server error'},
                            status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        return Response({'success': True, 'provider_presets': get_provider_presets()},
                        status=status.HTTP_201_CREATED)


class ApiProviderPresetDetailView(APIView):
    """服务商预设更新 / 删除（models 数组整体替换）

    PUT    /api/llm/provider-presets/<code>/
    DELETE /api/llm/provider-presets/<code>/
    """

    authentication_classes = [JWTAuthentication]
    permission_classes = [IsAuthenticated]

    def put(self, request, code):
        if not can_edit_provider_presets(request.user):
            return Response({'success': False, 'message': '无权限编辑服务商预设'},
                            status=status.HTTP_403_FORBIDDEN)
        if not provider_preset_exists(code):
            return Response({'success': False, 'message': f'服务商 {code} 不存在'},
                            status=status.HTTP_404_NOT_FOUND)
        payload = _validated_preset_payload(request.data)
        if payload is None:
            return Response({'success': False, 'message': 'models 必须是对象数组，且每项含 name'},
                            status=status.HTTP_400_BAD_REQUEST)
        try:
            upsert_provider_preset(code, payload)
        except Exception as e:
            logger.error(f'更新服务商预设报错: {e}')
            return Response({'success': False, 'message': 'internal server error'},
                            status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        return Response({'success': True, 'provider_presets': get_provider_presets()})

    def delete(self, request, code):
        if not can_edit_provider_presets(request.user):
            return Response({'success': False, 'message': '无权限编辑服务商预设'},
                            status=status.HTTP_403_FORBIDDEN)
        try:
            deleted = delete_provider_preset(code)
        except Exception as e:
            logger.error(f'删除服务商预设报错: {e}')
            return Response({'success': False, 'message': 'internal server error'},
                            status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        if not deleted:
            return Response({'success': False, 'message': f'服务商 {code} 不存在'},
                            status=status.HTTP_404_NOT_FOUND)
        return Response({'success': True, 'provider_presets': get_provider_presets()})


def _validated_preset_payload(data) -> dict:
    """校验预设请求体；`models` 非法返回 None（`name` 为空的模型项由服务层跳过）"""
    payload = dict(data)
    payload.pop('code', None)
    models = payload.get('models')
    if models is None:
        payload['models'] = []
        return payload
    if not isinstance(models, list):
        return None
    if not all(isinstance(item, dict) for item in models):
        return None
    return payload
