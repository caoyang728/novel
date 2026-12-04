"""提示词统一 API（清单管理 + 优化流水线）

提示词清单管理端点：
    GET    /api/prompt/                              列表（不返回正文）
    GET    /api/prompt/{key}/                        详情（代码版本正文 + 优化结果历史）
    GET    /api/prompt/revisions/{id}/               单版本详情
    DELETE /api/prompt/revisions/{id}/               软删除存档版本（D-23）
    POST   /api/prompt/{key}/render/                 试渲染

提示词优化流水线端点：
    GET  /api/prompt/optimization/scenes/                 可优化场景列表
    GET  /api/prompt/optimization/scenes/{key}/           场景当前提示词与优化历史
    GET  /api/prompt/optimization/runs/                   任务列表
    POST /api/prompt/optimization/start/                  启动优化任务
    GET  /api/prompt/optimization/{run_id}/status/        查询状态
    GET  /api/prompt/optimization/{run_id}/stream/        订阅进度（SSE）
    GET  /api/prompt/optimization/{run_id}/result/        查询结果
    POST /api/prompt/optimization/{run_id}/apply/         把某轮结果存档为优化版本
    POST /api/prompt/optimization/{run_id}/stop/          停止运行中的任务

说明：
- 清单管理只做展示与存档管理。提示词的运行时真源是各 app 的 `prompts.py` 常量，
  采纳优化结果的路径是「人工复制 → 改代码 → 重启」，因此不提供「新建 / 激活生效」接口。
- 优化结果只落库存档，采纳方式是「人工复制 → 改各 app `prompts.py` → 重启」，
  因此不提供「激活 / 回滚」端点。

鉴权：仅要求登录（`IsAuthenticated`）。
"""
import time

from django.utils import timezone
from rest_framework import status as http_status
from rest_framework.response import Response

from apps.project.base import BaseAPIView
from apps.project.models import ProjectList
from apps.prompt.models import PromptRevision, PromptOptimizationRun
from apps.prompt.serializers import RenderPreviewSerializer
from apps.prompt.services import PromptRegistryService, PromptOptimizationService, _iso_datetime
from apps.prompt.tasks import enqueue_run

#: 通用错误文案
NOT_FOUND_KEY = '提示词不存在'
NOT_FOUND_REVISION = '版本不存在'

#: SSE 进度推送间隔（秒）
STREAM_INTERVAL = 2
#: SSE 最长空闲轮次（间隔 × 该值 = 连接上限，约 30 分钟无进展则主动断开）
STREAM_MAX_IDLE = 900
#: SSE 连接超时（秒）
STREAM_TIMEOUT = 3600


def _first_error(errors):
    """把 DRF 校验错误压成一句可直接展示的文案"""
    for field, value in errors.items():
        if isinstance(value, (list, tuple)) and value:
            return f'{field}: {value[0]}'
        return f'{field}: {value}'
    return '参数校验失败'


def _get_run(user, run_id):
    return PromptOptimizationRun.objects.filter(pk=run_id).select_related('project').first()


def _serialize_run(run):
    return {
        'run_id': run.pk,
        'scene': run.scene,
        'project_id': run.project_id,
        'project_title': run.project.title if run.project else '',
        'status': run.status,
        'status_display': run.get_status_display(),
        'current_round': run.current_round,
        'max_rounds': run.config.get('max_rounds', 10),
        'best_score': run.best_score,
        'best_round': run.best_round,
        'stop_reason': run.stop_reason,
        'duration_seconds': PromptOptimizationService._duration_seconds(run),
        'token_usage': {
            'total_input_tokens': run.input_tokens or 0,
            'total_output_tokens': run.output_tokens or 0,
            'total_tokens': (run.input_tokens or 0) + (run.output_tokens or 0),
            'estimated_cost': round(run.estimated_cost or 0, 4),
        },
        'created_at': _iso_datetime(run.created_at),
        'completed_at': _iso_datetime(run.completed_at),
    }


# ─── 提示词清单管理 ──────────────────────────────────────────────────

class ApiPromptWorkspaceView(BaseAPIView):
    """GET 工作台聚合数据（列表 + 优化统计）"""

    def get(self, request):
        prompts = PromptRegistryService.list_prompts({
            'app': request.query_params.get('app'),
            'group': request.query_params.get('group'),
            'keyword': request.query_params.get('keyword'),
            'editable': request.query_params.get('editable'),
        })
        # 补充优化统计（查询失败不应阻断列表展示）
        try:
            opt_service = PromptOptimizationService()
            opt_stats = opt_service.get_optimization_stats()
        except Exception:
            from loguru import logger
            logger.exception('[prompt] 获取优化统计失败，降级为空统计')
            opt_stats = {}

        # 合并数据
        for p in prompts:
            key = p['key']
            stats = opt_stats.get(key, {})
            p['optimization_count'] = stats.get('optimization_count', 0)
            p['best_score'] = stats.get('best_score')
            p['last_optimization'] = stats.get('last_optimization')

        return Response({'success': True, 'prompts': prompts})


class ApiPromptListView(BaseAPIView):
    """GET 提示词列表（支持 app / group / keyword / editable 过滤）"""

    def get(self, request):
        prompts = PromptRegistryService.list_prompts({
            'app': request.query_params.get('app'),
            'group': request.query_params.get('group'),
            'keyword': request.query_params.get('keyword'),
            'editable': request.query_params.get('editable'),
        })
        return Response({'success': True, 'prompts': prompts})


class ApiPromptDetailView(BaseAPIView):
    """GET 提示词详情"""

    def get(self, request, key):
        try:
            detail = PromptRegistryService.get_prompt_detail(key)
        except KeyError:
            return Response(
                {'success': False, 'message': f'{NOT_FOUND_KEY}：{key}'},
                status=http_status.HTTP_404_NOT_FOUND,
            )
        return Response({'success': True, **detail})


class ApiPromptRevisionDetailView(BaseAPIView):
    """单版本详情与软删除（同一路径，按方法区分）"""

    def get(self, request, revision_id):
        try:
            data = PromptRegistryService.resolve_revision(revision_id)
        except PromptRevision.DoesNotExist:
            return Response(
                {'success': False, 'message': f'{NOT_FOUND_REVISION}：{revision_id}'},
                status=http_status.HTTP_404_NOT_FOUND,
            )
        return Response({'success': True, 'revision': data})

    def delete(self, request, revision_id):
        try:
            revision = PromptRegistryService.delete_revision(revision_id)
        except PromptRevision.DoesNotExist:
            return Response(
                {'success': False, 'message': f'{NOT_FOUND_REVISION}：{revision_id}'},
                status=http_status.HTTP_404_NOT_FOUND,
            )
        return Response({
            'success': True,
            'revision': PromptRegistryService._serialize_revision(revision),
        })


class ApiPromptRenderView(BaseAPIView):
    """POST 试渲染"""

    def post(self, request, key):
        serializer = RenderPreviewSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                {'success': False, 'message': _first_error(serializer.errors), 'errors': serializer.errors},
                status=http_status.HTTP_400_BAD_REQUEST,
            )

        try:
            result = PromptRegistryService.render_preview(key, **serializer.validated_data)
        except KeyError:
            return Response(
                {'success': False, 'message': f'{NOT_FOUND_KEY}：{key}'},
                status=http_status.HTTP_404_NOT_FOUND,
            )
        return Response({'success': True, **result})


# ─── 提示词优化流水线 ─────────────────────────────────────────────────

class ApiPromptSceneListView(BaseAPIView):
    """GET 可优化场景列表"""

    def get(self, request):
        scenes = PromptOptimizationService.get_scene_list(request.user)
        return Response({'success': True, 'scenes': scenes})


class ApiPromptSceneDetailView(BaseAPIView):
    """GET 场景当前提示词与历史版本"""

    def get(self, request, scene_key):
        detail = PromptOptimizationService.get_scene_detail(scene_key, request.user)
        return Response({'success': True, **detail})


class ApiPromptRunListView(BaseAPIView):
    """GET 优化任务列表"""

    def get(self, request):
        # 按创建时间倒序，保证新建（尤其运行中）的任务排在最前，不会被 [:100] 截断
        runs = PromptOptimizationRun.objects.all().select_related('project').order_by('-created_at')
        scene = request.query_params.get('scene')
        if scene:
            runs = runs.filter(scene=scene)
        return Response({
            'success': True,
            'runs': [_serialize_run(run) for run in runs[:100]],
        })


class ApiPromptStartView(BaseAPIView):
    """POST 启动优化任务"""

    throttle_scope = 'ai_gen'

    def post(self, request):
        scene_key = self._get_param(request, 'scene')
        if not scene_key:
            return Response({'success': False, 'message': '缺少 scene 参数'}, status=http_status.HTTP_400_BAD_REQUEST)

        project = None
        project_id = self._get_param(request, 'project_id')
        if project_id:
            project = ProjectList.objects.filter(pk=project_id, user=request.user).first()
            if project is None:
                return Response({'success': False, 'message': '项目不存在'}, status=http_status.HTTP_404_NOT_FOUND)

        # project_id 现在是可选的（测试集机制已改为独立样例，不再从项目抽取）

        try:
            run = PromptOptimizationService.create_run(request.user, scene_key, project, request.data)
        except ValueError as e:
            return Response({'success': False, 'message': str(e)}, status=http_status.HTTP_400_BAD_REQUEST)

        enqueue_run(run.pk)
        return Response({'success': True, 'run_id': run.pk})


class ApiPromptStatusView(BaseAPIView):
    """GET 优化状态"""

    def get(self, request, run_id):
        run = _get_run(request.user, run_id)
        if run is None:
            return Response({'success': False, 'message': '任务不存在'},
                            status=http_status.HTTP_404_NOT_FOUND)
        return Response({'success': True, **PromptOptimizationService.get_run_status(run)})


class ApiPromptStreamView(BaseAPIView):
    """GET 优化进度（SSE 订阅，plan 8.1）

    事件类型（帧格式 `data: {json}`，字段平铺）：
        status   —— 进度快照（含 current_round / best_score / token_usage，
                    以及轮内步骤 current_step 与最近事件 events）
        complete —— 任务已结束（含最终快照）
        error    —— 任务不存在 / 长时间无进展导致连接超时
    """

    def get(self, request, run_id):
        user = request.user
        if _get_run(user, run_id) is None:
            def _not_found():
                yield self.sse_event('error', {'message': '任务不存在'})

            return self.sse_response(_not_found, timeout=STREAM_TIMEOUT)

        def generate():
            last_signature = None
            idle_rounds = 0
            elapsed = 0

            while True:
                run = _get_run(user, run_id)
                if run is None:
                    yield self.sse_event('error', {'message': '任务不存在'})
                    return

                payload = PromptOptimizationService.get_run_status(run)
                yield self.sse_event('status', payload)

                if run.status != PromptOptimizationRun.STATUS_RUNNING:
                    yield self.sse_event('complete', payload)
                    return

                # 轮次 / Token / 最新步骤事件均无变化即视为停滞，累计到上限主动断开
                current_step = payload.get('current_step') or {}
                signature = (
                    run.current_round, run.input_tokens or 0, run.output_tokens or 0,
                    current_step.get('id'),
                )
                idle_rounds = idle_rounds + 1 if signature == last_signature else 0
                last_signature = signature
                if idle_rounds >= STREAM_MAX_IDLE:
                    yield self.sse_event('error', {'message': '连接超时，请稍后重新打开进度'})
                    return

                elapsed += STREAM_INTERVAL
                if elapsed >= STREAM_TIMEOUT:
                    yield self.sse_event('error', {'message': '连接超时，请稍后重新打开进度'})
                    return

                time.sleep(STREAM_INTERVAL)

        return self.sse_response(generate, timeout=STREAM_TIMEOUT)


class ApiPromptResultView(BaseAPIView):
    """GET 优化结果"""

    def get(self, request, run_id):
        run = _get_run(request.user, run_id)
        if run is None:
            return Response({'success': False, 'message': '任务不存在'},
                            status=http_status.HTTP_404_NOT_FOUND)
        return Response({'success': True, **PromptOptimizationService.get_run_result(run)})


class ApiPromptApplyView(BaseAPIView):
    """POST 把某轮结果存档为优化版本（供人工复制采纳）"""

    def post(self, request, run_id):
        run = _get_run(request.user, run_id)
        if run is None:
            return Response({'success': False, 'message': '任务不存在'},
                            status=http_status.HTTP_404_NOT_FOUND)

        round_number = self._get_param(request, 'round_number') or run.best_round
        try:
            round_number = int(round_number)
        except (TypeError, ValueError):
            return Response({'success': False, 'message': 'round_number 非法'},
                            status=http_status.HTTP_400_BAD_REQUEST)

        try:
            template = PromptOptimizationService.apply_round(request.user, run, round_number)
        except ValueError as e:
            return Response({'success': False, 'message': str(e)},
                            status=http_status.HTTP_400_BAD_REQUEST)

        return Response({
            'success': True,
            'template': PromptOptimizationService._serialize_template(template),
        })


class ApiPromptStopView(BaseAPIView):
    """POST 停止运行中的任务"""

    def post(self, request, run_id):
        run = _get_run(request.user, run_id)
        if run is None:
            return Response({'success': False, 'message': '任务不存在'},
                            status=http_status.HTTP_404_NOT_FOUND)
        if run.status != PromptOptimizationRun.STATUS_RUNNING:
            return Response({'success': False, 'message': '任务未在运行中'},
                            status=http_status.HTTP_400_BAD_REQUEST)

        run.status = PromptOptimizationRun.STATUS_STOPPED
        run.stop_reason = '用户停止'
        run.completed_at = timezone.now()
        run.save(update_fields=['status', 'stop_reason', 'completed_at'])
        return Response({'success': True})


# ─── 测试集管理 ─────────────────────────────────────────────────


NOT_FOUND_SAMPLE = '测试样例不存在'


class ApiPromptTestSampleListView(BaseAPIView):
    """GET/POST /api/prompt/{key}/test-samples/"""

    def get(self, request, key):
        from apps.prompt.models import PromptTestSample
        from apps.prompt.serializers import PromptTestSampleSerializer

        # 校验 key 存在
        try:
            PromptRegistryService.get_prompt_detail(key)
        except KeyError:
            return Response({'success': False, 'message': NOT_FOUND_KEY},
                            status=http_status.HTTP_404_NOT_FOUND)

        samples = PromptTestSample.objects.filter(key=key)
        return Response({
            'success': True,
            'samples': PromptTestSampleSerializer(samples, many=True).data,
        })

    def post(self, request, key):
        from apps.prompt.models import PromptTestSample
        from apps.prompt.serializers import PromptTestSampleCreateSerializer

        # 校验 key 存在
        try:
            PromptRegistryService.get_prompt_detail(key)
        except KeyError:
            return Response({'success': False, 'message': NOT_FOUND_KEY},
                            status=http_status.HTTP_404_NOT_FOUND)

        serializer = PromptTestSampleCreateSerializer(data=request.data)
        if not serializer.is_valid():
            return Response({'success': False, 'message': _first_error(serializer.errors)},
                            status=http_status.HTTP_400_BAD_REQUEST)

        sample = PromptTestSample.objects.create(
            key=key,
            label=serializer.validated_data['label'],
            input_variables=serializer.validated_data['input_variables'],
        )
        return Response({
            'success': True,
            'sample': {
                'id': sample.pk,
                'key': sample.key,
                'label': sample.label,
                'input_variables': sample.input_variables,
                'is_active': sample.is_active,
            },
        }, status=http_status.HTTP_201_CREATED)


class ApiPromptTestSampleDetailView(BaseAPIView):
    """PUT/DELETE/PATCH /api/prompt/test-samples/{id}/"""

    def _get_sample(self, sample_id):
        from apps.prompt.models import PromptTestSample
        return PromptTestSample.objects.filter(pk=sample_id).first()

    def put(self, request, sample_id):
        from apps.prompt.serializers import PromptTestSampleSerializer

        sample = self._get_sample(sample_id)
        if sample is None:
            return Response({'success': False, 'message': NOT_FOUND_SAMPLE},
                            status=http_status.HTTP_404_NOT_FOUND)

        serializer = PromptTestSampleSerializer(sample, data=request.data, partial=True)
        if not serializer.is_valid():
            return Response({'success': False, 'message': _first_error(serializer.errors)},
                            status=http_status.HTTP_400_BAD_REQUEST)

        serializer.save()
        return Response({'success': True, 'sample': serializer.data})

    def delete(self, request, sample_id):
        sample = self._get_sample(sample_id)
        if sample is None:
            return Response({'success': False, 'message': NOT_FOUND_SAMPLE},
                            status=http_status.HTTP_404_NOT_FOUND)

        sample.delete()
        return Response({'success': True})

    def patch(self, request, sample_id):
        """启用/禁用测试样例"""
        sample = self._get_sample(sample_id)
        if sample is None:
            return Response({'success': False, 'message': NOT_FOUND_SAMPLE},
                            status=http_status.HTTP_404_NOT_FOUND)

        is_active = request.data.get('is_active')
        if is_active is None:
            return Response({'success': False, 'message': '缺少 is_active 参数'},
                            status=http_status.HTTP_400_BAD_REQUEST)

        sample.is_active = bool(is_active)
        sample.save(update_fields=['is_active', 'updated_at'])
        return Response({'success': True, 'is_active': sample.is_active})
