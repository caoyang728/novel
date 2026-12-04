"""生成任务的状态 / 停止 / 列表接口（跨 app 共用）

消费方式定案（plan-chapter.md 12.5 第四轮）：**只走 REST 轮询**，
不建 SSE 订阅通道。轮询接口**不得挂 `ai_gen` scope**（5.9：仅 10/min），
沿用默认 `user` 60/min 即可（5 s 轮询 = 12 次/min）。
"""
from django.http import JsonResponse

from apps.generation.models import GenerationTask
from apps.generation.services import GenerationTaskService
from apps.project.base import BaseAPIView


class BaseGenerationAPIView(BaseAPIView):
    """生成任务接口基础类"""

    def get_task_or_error(self, request, task_id):
        """取任务并校验归属；返回 (task, error_response)"""
        task = GenerationTaskService.get_task(request.user, task_id)
        if task is None:
            return None, JsonResponse(
                {'success': False, 'message': '任务不存在'}, status=404,
            )
        return task, None


class ApiGenerationTaskListView(BaseGenerationAPIView):
    """任务列表（供「进入页面检测进行中任务 / 续跑未完成任务」使用，C3）

    查询参数：`volume_id`（可选）、`task_kind`（可选）、`status`（可选）

    `status` 取值：
    - `unfinished`：未完成口径（running / failed / stopped），前端据此恢复
      「继续补全」入口（失败或被动停止的任务可原地续跑）；
    - 其他具体状态：精确过滤；
    - 不传：默认只回 running（避免列表被历史记录淹没）。
    """

    def get(self, request, project_id):
        project, err = self.get_project(request, project_id)
        if err:
            return err

        queryset = GenerationTask.objects.filter(project=project, user=request.user)
        volume_id = request.GET.get('volume_id')
        if volume_id:
            queryset = queryset.filter(volume_id=volume_id)
        task_kind = request.GET.get('task_kind')
        if task_kind:
            queryset = queryset.filter(task_kind=task_kind)
        status = request.GET.get('status')
        if status == 'unfinished':
            # 未完成口径：运行中 / 失败 / 已停止，均可「继续补全」
            queryset = queryset.filter(status__in=(
                GenerationTask.STATUS_RUNNING,
                GenerationTask.STATUS_FAILED,
                GenerationTask.STATUS_STOPPED,
            ))
        elif status:
            queryset = queryset.filter(status=status)
        else:
            # 默认只回「仍在进行中」的任务，避免列表被历史记录淹没
            queryset = queryset.filter(status=GenerationTask.STATUS_RUNNING)

        tasks = [GenerationTaskService.get_task_status(t) for t in queryset.order_by('-id')[:20]]
        return JsonResponse({'success': True, 'tasks': tasks})


class ApiGenerationTaskStatusView(BaseGenerationAPIView):
    """任务状态快照（前端轮询接口）"""

    def get(self, request, project_id, task_id):
        project, err = self.get_project(request, project_id)
        if err:
            return err
        task, err = self.get_task_or_error(request, task_id)
        if err:
            return err
        return JsonResponse({'success': True, **GenerationTaskService.get_task_status(task)})


class ApiGenerationTaskStopView(BaseGenerationAPIView):
    """停止运行中的任务（E5：只有显式停止才真中断）"""

    def post(self, request, project_id, task_id):
        project, err = self.get_project(request, project_id)
        if err:
            return err
        task, err = self.get_task_or_error(request, task_id)
        if err:
            return err
        if task.status != GenerationTask.STATUS_RUNNING:
            return JsonResponse(
                {'success': False, 'message': '任务未在运行中'}, status=400,
            )

        GenerationTaskService.stop_task(task, reason='用户停止')
        return JsonResponse({'success': True, 'status': GenerationTask.STATUS_STOPPED})


class ApiGenerationTaskRestartView(BaseGenerationAPIView):
    """重新发起任务（R-b：僵死任务自救的最后一道防线）

    前置动作：把仍挂在 Worker 侧的旧 Celery 任务强制撤销，避免新旧任务并行
    写同一卷（`update_or_create` 会互相覆盖）。新任务由前端按缺口检测重新
    提交当前卷的生成接口完成，此处只负责清场。
    """

    def post(self, request, project_id, task_id):
        project, err = self.get_project(request, project_id)
        if err:
            return err
        task, err = self.get_task_or_error(request, task_id)
        if err:
            return err
        if task.status == GenerationTask.STATUS_RUNNING:
            return JsonResponse(
                {'success': False, 'message': '任务仍在运行中，无需重新发起'}, status=400,
            )

        from apps.generation.tasks import revoke_stale_celery_tasks

        revoked = revoke_stale_celery_tasks(task_ids=[task.pk])
        return JsonResponse({'success': True, 'revoked': revoked.get('revoked', [])})