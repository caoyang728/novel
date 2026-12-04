"""生成任务服务层（跨 app 共用）

职责：
- 任务生命周期（创建 / 提交 / 停止 / 终态写入）
- 进度与心跳（`progress` 快照 + 事件表）
- 僵死回收的判死逻辑（供 Celery Beat 任务调用）

取词 / 生成等业务逻辑不在此层，由各 app 的任务体（如 `apps/chapter/tasks.py`）承担。
"""
import os
import threading
from datetime import timedelta

from django.db import IntegrityError, connection, transaction
from django.utils import timezone
from loguru import logger

from apps.generation.models import GenerationTask, GenerationTaskEvent

#: 状态快照里返回的最近事件条数
RECENT_EVENT_LIMIT = 10

#: 长耗时任务体的后台心跳间隔（秒）
#: 须显著小于 `apps/generation/tasks.py` 的 `STALE_TASK_SECONDS`（默认 460），
#: 才能在「正在跑长 LLM 调用」与「Worker 真死了」之间做出区分。
HEARTBEAT_INTERVAL_SECONDS = int(os.getenv('GENERATION_TASK_HEARTBEAT_SECONDS', '60'))


class TaskHeartbeat:
    """任务运行期的后台心跳（守护线程，按固定间隔刷新 `heartbeat_at`）

    僵死回收以「最新事件时间 / 心跳」为判死依据，而事件只在幕 / 章边界写入。
    单章正文生成内含质量闭环（生成 → 审核 → 修复 → 重写 → 复验，串行多次
    LLM 调用），实测单章可超 9 分钟，期间没有任何事件 —— 回收任务会把这种
    「正在干活」误判为「Worker 中断（长时间无进展）」并置为 failed，而章节
    随后仍会正常落库，出现「任务失败但内容已产出」的自相矛盾（见 GenerationTask#13）。

    故任务体运行期间由本类按时心跳：判死只对真正停摆的 Worker 生效。
    Celery 的 `soft_time_limit` / `time_limit` 仍是最终兜底（进程被杀后心跳线程
    一并消失，心跳停更，回收任务照常生效）。
    """

    def __init__(self, task_id, interval=HEARTBEAT_INTERVAL_SECONDS):
        self.task_id = task_id
        self.interval = max(1, int(interval))
        self._stop_event = threading.Event()
        self._thread = None

    def _loop(self):
        try:
            while not self._stop_event.wait(self.interval):
                try:
                    GenerationTask.objects.filter(pk=self.task_id).update(
                        heartbeat_at=timezone.now(),
                    )
                except Exception as e:  # noqa: BLE001
                    logger.warning(f'[apps.generation] 任务 #{self.task_id} 心跳刷新失败: {e}')
        finally:
            # 线程独占的 DB 连接用完即关，避免长任务把连接池占满
            connection.close()

    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._loop, name=f'gen-task-heartbeat-{self.task_id}', daemon=True,
            )
            self._thread.start()
        return self

    def stop(self):
        self._stop_event.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=2)
        return self

    def __enter__(self):
        return self.start()

    def __exit__(self, *_exc):
        self.stop()
        return False


def _iso_datetime(value):
    """统一 ISO 时间格式（与 apps.prompt 的状态接口口径一致）"""
    if not value:
        return None
    return value.isoformat()


def _duration_seconds(task):
    """任务已耗时（秒）：running 用「现在 - 创建时间」，终态用「结束 - 创建」"""
    if not task.created_at:
        return 0
    end = task.completed_at or timezone.now()
    return int((end - task.created_at).total_seconds())


def _serialize_event(event):
    """事件序列化（前端进度日志直接消费）"""
    return {
        'id': event.pk,
        'step': event.step,
        'status': event.status,
        'message': event.message,
        'detail': event.detail or {},
        'created_at': _iso_datetime(event.created_at),
    }


class GenerationTaskService:
    """生成任务的创建 / 查询 / 状态 / 停止 / 进度写入"""

    # ---------- 创建与提交 ----------

    @staticmethod
    def heartbeat(task_id, interval=HEARTBEAT_INTERVAL_SECONDS):
        """长耗时任务体的后台心跳（用法：`with GenerationTaskService.heartbeat(task_id):`）

        只在「任务体内有长时间无事件的阻塞段」时才需要（如单章正文的质量闭环）。
        """
        return TaskHeartbeat(task_id, interval=interval)

    @staticmethod
    def find_running_task(volume, task_kind):
        """查该卷该类型是否有运行中的任务（只读判断，供门禁使用）"""
        if volume is None:
            return None
        return GenerationTask.objects.filter(
            volume=volume, task_kind=task_kind, status=GenerationTask.STATUS_RUNNING,
        ).order_by('-id').first()

    @staticmethod
    def has_running_task(volume):
        """该卷是否有运行中的生成任务（C4：写接口只读拦截 + 前端只读态）

        只读由任务表派生，不落到 `ChapterList` 字段上（5.5 定案）。
        """
        if volume is None:
            return False
        return GenerationTask.objects.filter(
            volume=volume, status=GenerationTask.STATUS_RUNNING,
        ).exists()

    @staticmethod
    def create_task(user, project, task_kind, volume=None, scope=None,
                    created_by=GenerationTask.CREATED_BY_HUMAN, depends_on=None,
                    trace_id=''):
        """创建任务（DB 层唯一约束「同卷 + 同类型只允许一个 running」）

        `trace_id` 由发起请求的中间件生成（`novel_agent/middleware.py::TraceIdMiddleware`）：
        任务内每次 LLM 调用都归到同一个 trace，实现「一次前端请求 = 一行」的统计口径。
        Celery worker 侧无 HTTP 上下文，故必须**落库**才能带到任务体。

        Returns:
            GenerationTask

        Raises:
            ValueError: 该卷已有同类型任务在运行中（含并发提交撞唯一约束的情形）
        """
        scope = dict(scope or {})
        if volume is not None:
            scope.setdefault('volume_id', volume.pk)
        existing = GenerationTaskService.find_running_task(volume, task_kind)
        if existing is not None:
            raise ValueError(f'该卷已有任务在运行中（任务 #{existing.pk}），请等待完成或先停止')

        try:
            with transaction.atomic():
                return GenerationTask.objects.create(
                    project=project, user=user, task_kind=task_kind, volume=volume,
                    scope=scope, status=GenerationTask.STATUS_RUNNING,
                    progress={}, depends_on=list(depends_on or []),
                    created_by=created_by,
                    trace_id=(trace_id or '')[:36],
                )
        except IntegrityError:
            # 并发提交：两个请求同时通过上面的查询，由 DB 唯一约束兜住
            raise ValueError('该卷已有任务在运行中，请等待完成或先停止')

    @staticmethod
    def enqueue(task):
        """提交 Celery 任务；提交失败时把任务标记为失败，避免前端一直等待

        提交兜底照搬 `apps/prompt/tasks.py:enqueue_run` 的做法：队列不可用时
        不能把任务留在 running，否则前端只能等回收任务判死。
        """
        from apps.chapter.tasks import (
            run_chapter_content_task, run_chapter_summary_task,
        )

        task_map = {
            GenerationTask.KIND_CHAPTER_SUMMARY: run_chapter_summary_task,
            GenerationTask.KIND_CHAPTER_CONTENT: run_chapter_content_task,
        }
        celery_task = task_map.get(task.task_kind)
        if celery_task is None:
            GenerationTaskService.mark_failed(task, f'未实现的任务类型: {task.task_kind}')
            return None

        try:
            async_result = celery_task.delay(task.pk)
        except Exception as e:
            logger.error(f'[apps.generation] 提交任务失败 task_id={task.pk}: {e}')
            GenerationTaskService.mark_failed(task, '任务队列不可用')
            return None

        GenerationTask.objects.filter(pk=task.pk).update(celery_task_id=str(async_result.id))
        return async_result

    # ---------- 查询与状态 ----------

    @staticmethod
    def get_task(user, task_id):
        """按用户取任务；不存在返回 None"""
        return GenerationTask.objects.filter(pk=task_id, user=user).first()

    @staticmethod
    def is_running(task):
        """任务是否仍在运行（任务体在幕 / 章边界用它判断是否被停止）"""
        if task is None:
            return False
        task.refresh_from_db(fields=['status'])
        return task.status == GenerationTask.STATUS_RUNNING

    @staticmethod
    def get_task_status(task):
        """状态快照（轮询接口直接返回）"""
        recent = list(task.events.order_by('-id')[:RECENT_EVENT_LIMIT])
        recent.reverse()
        events = [_serialize_event(e) for e in recent]

        return {
            'task_id': task.pk,
            'task_kind': task.task_kind,
            'status': task.status,
            'scope': task.scope or {},
            'progress': task.progress or {},
            'stop_reason': task.stop_reason,
            'error': task.error,
            'result': task.result or {},
            'current_step': events[-1] if events else None,
            'events': events,
            'duration_seconds': _duration_seconds(task),
            'created_at': _iso_datetime(task.created_at),
            'completed_at': _iso_datetime(task.completed_at),
        }

    # ---------- 进度与事件 ----------

    @staticmethod
    def record_event(task_id, step, status, message='', detail=None):
        """追加一条步骤事件，并刷新任务心跳"""
        event = GenerationTaskEvent.objects.create(
            task_id=task_id, step=step, status=status,
            message=message[:200], detail=dict(detail or {}),
        )
        GenerationTask.objects.filter(pk=task_id).update(heartbeat_at=timezone.now())
        return event

    @staticmethod
    def update_progress(task, **fields):
        """合并进度快照并刷新心跳（事件表之外的第二重心跳来源）"""
        progress = dict(task.progress or {})
        progress.update(fields)
        GenerationTask.objects.filter(pk=task.pk).update(
            progress=progress, heartbeat_at=timezone.now(),
        )
        task.progress = progress
        return progress

    # ---------- 终态 ----------

    @staticmethod
    def mark_completed(task, result=None, message=''):
        """写入成功终态（带 status 条件收窄，避免覆盖用户已停止的终态）"""
        updated = GenerationTask.objects.filter(
            pk=task.pk, status=GenerationTask.STATUS_RUNNING,
        ).update(
            status=GenerationTask.STATUS_COMPLETED,
            result=dict(result or {}),
            completed_at=timezone.now(),
            heartbeat_at=timezone.now(),
        )
        if updated and message:
            GenerationTaskService.record_event(
                task.pk, GenerationTaskEvent.STEP_FINISH,
                GenerationTaskEvent.STATUS_DONE, message,
            )
        return updated

    @staticmethod
    def mark_failed(task, error, stop_reason=''):
        """写入失败终态（同上，只在 running 时收窄）"""
        updated = GenerationTask.objects.filter(
            pk=task.pk, status=GenerationTask.STATUS_RUNNING,
        ).update(
            status=GenerationTask.STATUS_FAILED,
            error=error,
            stop_reason=stop_reason or '',
            completed_at=timezone.now(),
            heartbeat_at=timezone.now(),
        )
        if updated:
            GenerationTaskService.record_event(
                task.pk, GenerationTaskEvent.STEP_FINISH,
                GenerationTaskEvent.STATUS_FAILED, error,
            )
        return updated

    @staticmethod
    def stop_task(task, reason='用户停止'):
        """用户显式停止：置位终态，任务体在幕 / 章边界检查后自行退出"""
        if task.status != GenerationTask.STATUS_RUNNING:
            return False
        GenerationTask.objects.filter(pk=task.pk).update(
            status=GenerationTask.STATUS_STOPPED,
            stop_reason=reason,
            completed_at=timezone.now(),
            heartbeat_at=timezone.now(),
        )
        GenerationTaskService.record_event(
            task.pk, GenerationTaskEvent.STEP_FINISH,
            GenerationTaskEvent.STATUS_DONE, reason,
        )
        return True

    # ---------- 僵死回收 ----------

    @staticmethod
    def reap_stale_tasks(stale_seconds, task_kinds=None):
        """回收僵死任务（Worker 被 kill / 任务丢失时任务不会自己写终态）

        以「最新事件时间 / 心跳 / 创建时间」三者取最新为判活依据，超阈值即判死。
        带 status 条件再收窄一次：判死期间任务可能刚好自己跑完，避免覆盖真实终态。

        Returns:
            dict: {'reaped': 判死条数, 'task_ids': 对应任务 id 列表}
        """
        from django.db.models import Max

        threshold = int(stale_seconds)
        deadline = timezone.now() - timedelta(seconds=threshold)

        running = GenerationTask.objects.filter(
            status=GenerationTask.STATUS_RUNNING,
        )
        if task_kinds:
            running = running.filter(task_kind__in=list(task_kinds))
        running = running.annotate(last_event_at=Max('events__created_at'))

        # 注意：不能取 `last_event_at or heartbeat_at or created_at`（OR 链优先命中
        # 启动事件，恒非 None，使心跳永远不被读取，长 LLM 阻塞段会被误判为僵死）；
        # 必须三者取最新。`created_at` 恒非 None，max 不会为空。
        stale_ids = [
            task.pk for task in running
            if max(
                t for t in (task.last_event_at, task.heartbeat_at, task.created_at)
                if t is not None
            ) < deadline
        ]
        if not stale_ids:
            return {'reaped': 0, 'task_ids': []}

        reaped = GenerationTask.objects.filter(
            pk__in=stale_ids, status=GenerationTask.STATUS_RUNNING,
        ).update(
            status=GenerationTask.STATUS_FAILED,
            stop_reason='Worker 中断（长时间无进展）',
            completed_at=timezone.now(),
            heartbeat_at=timezone.now(),
        )
        for task_id in stale_ids:
            GenerationTaskService.record_event(
                task_id, GenerationTaskEvent.STEP_FINISH,
                GenerationTaskEvent.STATUS_FAILED, 'Worker 中断（长时间无进展）',
            )
        logger.warning(f'[apps.generation] 回收僵死任务 {reaped} 个: {stale_ids}')
        return {'reaped': reaped, 'task_ids': stale_ids}