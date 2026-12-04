"""提示词优化 Celery 任务

优化任务耗时较长（每轮含多次 LLM 调用），通过 Celery 异步执行，
前端轮询状态接口获取进度；停止操作由服务在每轮边界检查 run.status 实现。

另含一个 Beat 周期任务：回收因 Worker 中断而僵死的运行（见 `reap_stale_runs_task`）。
"""
import os
from datetime import timedelta

from celery import shared_task
from loguru import logger

#: 运行僵死判定阈值（秒）：超过该时长既无步骤事件也未推进，视为 Worker 已中断。
#: 需大于「单个步骤」的最长耗时（基准轮含 5 条长文本并发生成），故默认留 30 分钟余量。
STALE_RUN_SECONDS = int(os.getenv('PROMPT_RUN_STALE_SECONDS', '1800'))


@shared_task(
    bind=True,
    max_retries=0,
    soft_time_limit=7200,
    time_limit=7300,
    name='prompt_optimization.run',
)
def run_prompt_optimization_task(self, run_id: int):
    from apps.prompt.services import PromptOptimizationService

    logger.info(f'[apps.prompt] 开始优化任务 run_id={run_id}')
    PromptOptimizationService.run(run_id)
    return {'run_id': run_id}


def enqueue_run(run_id):
    """提交 Celery 任务；提交失败时把运行标记为失败，避免前端一直等待"""
    try:
        return run_prompt_optimization_task.delay(run_id)
    except Exception as e:
        from django.utils import timezone

        from apps.prompt.models import PromptOptimizationRun

        logger.error(f'[apps.prompt] 提交任务失败: {e}')
        PromptOptimizationRun.objects.filter(pk=run_id).update(
            status=PromptOptimizationRun.STATUS_FAILED,
            stop_reason='任务队列不可用',
            completed_at=timezone.now(),
        )
        return None


@shared_task(name='prompt_optimization.reap_stale_runs')
def reap_stale_runs_task(stale_seconds=None):
    """回收僵死的优化运行（Celery Beat 周期调用）

    Worker 被 kill / 任务丢失时，优化任务不会自己写终态，Run 会永远停在
    `running`：前端一直显示「运行中」，用户也无法重新发起。本任务以
    「最新步骤事件时间」为心跳（无事件则退回 `created_at`），超过阈值即判死。

    Args:
        stale_seconds: 覆盖默认阈值，便于测试。

    Returns:
        dict: {'reaped': 判死条数, 'run_ids': 对应 run id 列表}
    """
    from django.db.models import Max
    from django.utils import timezone

    from apps.prompt.models import PromptOptimizationEvent, PromptOptimizationRun
    from apps.prompt.services import PromptOptimizationService

    threshold = STALE_RUN_SECONDS if stale_seconds is None else int(stale_seconds)
    deadline = timezone.now() - timedelta(seconds=threshold)

    running = PromptOptimizationRun.objects.filter(
        status=PromptOptimizationRun.STATUS_RUNNING,
    ).annotate(last_event_at=Max('events__created_at'))

    stale_ids = [
        run.pk for run in running
        if (run.last_event_at or run.created_at) < deadline
    ]

    if not stale_ids:
        return {'reaped': 0, 'run_ids': []}

    # 带 status 条件再收窄一次：判死期间任务可能刚好自己跑完，避免覆盖真实终态
    reaped = PromptOptimizationRun.objects.filter(
        pk__in=stale_ids, status=PromptOptimizationRun.STATUS_RUNNING,
    ).update(
        status=PromptOptimizationRun.STATUS_FAILED,
        stop_reason='Worker 中断（长时间无进展）',
        completed_at=timezone.now(),
    )

    for run_id in stale_ids:
        PromptOptimizationService._record_event(
            run_id, PromptOptimizationEvent.STEP_FINISH,
            PromptOptimizationEvent.STATUS_FAILED, 0, 'Worker 中断（长时间无进展）',
        )

    logger.warning(f'[apps.prompt] 回收僵死优化运行 {reaped} 个: {stale_ids}')
    return {'reaped': reaped, 'run_ids': stale_ids}
