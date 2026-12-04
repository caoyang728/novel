"""章节生成 Celery 任务

章节概述 / 多章正文生成耗时较长（按幕 / 按章串行多次 LLM 调用），改为异步执行：
- 提交：视图层建 `GenerationTask` 后调用 `GenerationTaskService.enqueue`（本模块的两个任务）
- 观察：前端 REST 轮询 `/generation-tasks/<id>/`（章节侧不建 SSE 订阅通道）
- 停止：用户显式停止时置位终态，任务体在幕 / 章边界检查后自行退出

任务体实现放在 `apps/chapter/services.py`（`ChapterSummaryTaskService` /
`ChapterContentTaskService`），本模块只做 Celery 包装，避免服务层依赖 Celery。

两个任务体都在运行期挂后台心跳：幕 / 章边界之外还有长时间无事件的阻塞段
（单章正文的质量闭环实测可超 9 分钟），否则会被僵死回收误判为「Worker 中断」。
"""
from celery import shared_task
from loguru import logger


@shared_task(
    bind=True,
    max_retries=0,
    soft_time_limit=3500,
    time_limit=3600,
    name='chapter.run_summary_task',
)
def run_chapter_summary_task(self, task_id: int):
    """章节概述生成任务（粒度 = 卷，任务内按幕串行循环）"""
    from apps.chapter.services import ChapterSummaryTaskService
    from apps.generation.services import GenerationTaskService

    logger.info(f'[apps.chapter] 开始章节概述任务 task_id={task_id}')
    with GenerationTaskService.heartbeat(task_id):
        ChapterSummaryTaskService.run(task_id)
    return {'task_id': task_id}


@shared_task(
    bind=True,
    max_retries=0,
    soft_time_limit=3500,
    time_limit=3600,
    name='chapter.run_content_task',
)
def run_chapter_content_task(self, task_id: int):
    """章节正文生成任务（粒度 = 卷 + 起止区间，任务内按章串行循环）"""
    from apps.chapter.services import ChapterContentTaskService
    from apps.generation.services import GenerationTaskService

    logger.info(f'[apps.chapter] 开始章节正文任务 task_id={task_id}')
    with GenerationTaskService.heartbeat(task_id):
        ChapterContentTaskService.run(task_id)
    return {'task_id': task_id}