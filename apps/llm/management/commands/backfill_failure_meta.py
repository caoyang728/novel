"""回填历史 `TokenUsageLog` 的失败归因字段（`error_type` / `is_final_failure`）

为什么需要：老表（`user_tokenusagelog`）没有这两列，`migrate_token_usage` 只能写默认值
（`error_type=''` / `is_final_failure=false`）。后果是失败聚合页面失真：

- 失败原因全落进 `unknown`，看不出「哪一类失败最多」；
- 「失败请求」按 `is_final_failure` 去重，历史失败请求数恒为 0。

两条回填规则（与写入路径语义一致）：

1. **`is_final_failure`**：同一 `request_id` 若无任何成功记录，则其**最后一条失败调用**
   记为最终失败，同请求的其余失败调用清空该标记；有成功记录的请求一律不算最终失败。
2. **`error_type`**：`is_success=False` 且 `error_type=''` 的记录，按 `error_message`
   反推（规则单点维护在 `agent.failure.classify_error_message`）。

幂等：两条规则都是「按当前数据重算」，重复执行结果不变。
"""
from collections import defaultdict

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Max
from loguru import logger

from agent.failure import classify_error_message
from apps.llm.models import TokenUsageLog


class Command(BaseCommand):
    help = '回填历史 TokenUsageLog 的 error_type 与 is_final_failure（幂等、可重复执行）'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='只统计与预览，不写库')
        parser.add_argument('--batch-size', type=int, default=1000,
                            help='批量更新大小（默认 1000）')

    def handle(self, *args, **options):
        self.dry_run = options['dry_run']
        self.batch_size = max(1, int(options['batch_size']))

        total = TokenUsageLog.objects.count()
        failures = TokenUsageLog.objects.filter(is_success=False).count()
        blank_request_id = TokenUsageLog.objects.filter(
            is_success=False, request_id='').count()
        self.stdout.write(f'日志总数: {total} / 失败记录: {failures} / '
                          f'失败且 request_id 为空（无法归并，跳过）: {blank_request_id}')

        final_ids, stale_ids = self._plan_final_failure()
        buckets = self._plan_error_type()

        self.stdout.write(f'待标记「最终失败」: {len(final_ids)} 条')
        self.stdout.write(f'待清除误标的「最终失败」: {len(stale_ids)} 条')
        for error_type, ids in sorted(buckets.items()):
            self.stdout.write(f'  失败原因 {error_type}: {len(ids)} 条')

        if self.dry_run:
            self.stdout.write(self.style.WARNING('[dry-run] 未写入任何数据'))
            return

        with transaction.atomic():
            flag_updated = self._apply_final_failure(final_ids, stale_ids)
            type_updated = self._apply_error_type(buckets)
        logger.info(f'[backfill_failure_meta] 最终失败标记 {flag_updated} 条 / '
                    f'失败原因 {type_updated} 条')
        self.stdout.write(self.style.SUCCESS(
            f'回填完成：最终失败标记 {flag_updated} 条 / 失败原因 {type_updated} 条'))

    # ---------- 计划 ----------

    def _plan_final_failure(self):
        """返回 `(待置 True 的 id 列表, 待置 False 的 id 列表)`

        以「同 `request_id` 是否存在成功记录」判定最终失败，而不是简单取最后一条失败
        记录——重试成功后仍留失败记录是正常现象，那种请求不该计入最终失败。
        """
        last_failed = dict(
            TokenUsageLog.objects.filter(is_success=False).exclude(request_id='')
            .values_list('request_id').annotate(last_id=Max('id'))
            .values_list('request_id', 'last_id')
        )
        succeeded = set(
            TokenUsageLog.objects.filter(is_success=True).exclude(request_id='')
            .values_list('request_id', flat=True).distinct()
        )
        final_ids = [last_id for request_id, last_id in last_failed.items()
                     if request_id not in succeeded]
        stale_ids = list(
            TokenUsageLog.objects.filter(is_final_failure=True)
            .exclude(id__in=final_ids).values_list('id', flat=True)
        )
        return final_ids, stale_ids

    def _plan_error_type(self):
        """`{error_type: [id, ...]}`：只处理「失败且 error_type 为空」的记录"""
        buckets = defaultdict(list)
        rows = (TokenUsageLog.objects.filter(is_success=False, error_type='')
                .values_list('id', 'error_message', 'finish_reason',
                             'output_tokens', 'max_tokens'))
        for row_id, message, finish_reason, output_tokens, max_tokens in rows.iterator():
            error_type = classify_error_message(
                message,
                finish_reason=finish_reason or '',
                output_tokens=int(output_tokens or 0),
                max_tokens=int(max_tokens or 0),
            )
            buckets[error_type].append(row_id)
        return buckets

    # ---------- 写入 ----------

    def _apply_final_failure(self, final_ids, stale_ids) -> int:
        """先清误标、再置正确标记（顺序不可颠倒，否则同请求会短暂出现两条最终失败）"""
        updated = 0
        for chunk in self._chunks(stale_ids):
            updated += TokenUsageLog.objects.filter(id__in=chunk).update(
                is_final_failure=False)
        for chunk in self._chunks(final_ids):
            updated += TokenUsageLog.objects.filter(id__in=chunk).update(
                is_final_failure=True)
        return updated

    def _apply_error_type(self, buckets) -> int:
        updated = 0
        for error_type, ids in buckets.items():
            for chunk in self._chunks(ids):
                updated += TokenUsageLog.objects.filter(id__in=chunk).update(
                    error_type=error_type)
        return updated

    def _chunks(self, ids):
        """分批，避免单条 SQL 的 `IN` 列表过长"""
        for start in range(0, len(ids), self.batch_size):
            yield ids[start:start + self.batch_size]
