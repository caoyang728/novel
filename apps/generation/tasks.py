"""生成任务的 Celery 支撑任务

只含「回收僵死任务」这一件与具体业务无关的事；业务任务体在各自 app 下
（章节侧见 `apps/chapter/tasks.py`）。
"""
import os

from celery import shared_task
from loguru import logger

from apps.generation.models import GenerationTask
from apps.generation.services import GenerationTaskService

#: 任务僵死判定阈值（秒）
#: 标定基准（plan-chapter.md 5.2）：须 > 单批最长耗时（实测最大幕 ≈230 s）的 2 倍，
#: 故取 460 s；实施前需按目标卷实测复标。
STALE_TASK_SECONDS = int(os.getenv('CHAPTER_TASK_STALE_SECONDS', '460'))


@shared_task(name='generation.reap_stale_tasks')
def reap_stale_generation_tasks(stale_seconds=None, task_kinds=None):
    """回收僵死的生成任务（Celery Beat 周期调用）

    Worker 被 kill / OOM 时任务会永远停在 `running`：前端一直显示「生成中」、
    该卷被永久只读、用户也无法重新发起（plan-chapter.md R1 最致命风险）。
    本任务以「最新事件时间」（无事件则退回心跳 / 创建时间）为判死依据。

    Returns:
        dict: {'reaped': 判死条数, 'task_ids': 对应任务 id 列表}
    """
    threshold = STALE_TASK_SECONDS if stale_seconds is None else int(stale_seconds)
    result = GenerationTaskService.reap_stale_tasks(threshold, task_kinds=task_kinds)
    if result['reaped']:
        logger.warning(f'[apps.generation] 本次回收僵死任务: {result}')
    return result


@shared_task(name='generation.revoke_stale_celery')
def revoke_stale_celery_tasks(task_ids=None):
    """强制撤销仍未结束的 Celery 任务（用户「重新发起」前的清场动作）

    任务已被判死（DB 终态 = failed），但 Worker 侧的 Celery 任务可能还在跑；
    不撤销它会与新任务并行写同一卷的章节（R-b「按缺口检测重提交」）。
    """
    from celery.result import AsyncResult

    revoked = []
    task_ids = list(task_ids or [])
    for task in GenerationTask.objects.filter(pk__in=task_ids):
        if not task.celery_task_id:
            continue
        try:
            AsyncResult(task.celery_task_id).revoke(terminate=True)
            revoked.append(task.celery_task_id)
        except Exception as e:
            logger.warning(f'[apps.generation] 撤销 Celery 任务失败 {task.celery_task_id}: {e}')
    return {'revoked': revoked}