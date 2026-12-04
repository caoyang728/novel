"""LLM 域的 Celery 任务（仅请求日志清理）"""
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.utils import timezone
from loguru import logger

from apps.llm.models import ApiRequestLog


@shared_task(name='llm.cleanup_request_logs')
def cleanup_request_logs(retention_days=None):
    """清理过期的 API 请求日志（Celery Beat 每日调用）

    保留天数取 `settings.API_REQUEST_LOG_RETENTION_DAYS`（默认 30）。

    Returns:
        dict: {'deleted': 删除条数, 'retention_days': 实际保留天数}
    """
    days = int(retention_days if retention_days is not None else getattr(settings, 'API_REQUEST_LOG_RETENTION_DAYS', 30))
    cutoff = timezone.now() - timedelta(days=days)
    deleted, _ = ApiRequestLog.objects.filter(created_at__lt=cutoff).delete()
    logger.info(f'[apps.llm] 清理过期请求日志: deleted={deleted}, retention_days={days}')
    return {'deleted': deleted, 'retention_days': days}
