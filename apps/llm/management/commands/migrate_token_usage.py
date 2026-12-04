"""把历史 `TokenUsageLog` 数据从旧表搬到新表 `llm_token_usage_log`

为什么用原生 SQL：第 2 步之后旧模型已从 Django state 移除，**ORM 访问不到旧表**；
且 `created_at` 是 `auto_now_add=True`，走 ORM 会被改写成当前时间，历史时间戳全丢。

可重复执行（幂等）：保留原 `id` + `ON CONFLICT (id) DO NOTHING`。
"""
import argparse
from decimal import Decimal

from django.apps import apps
from django.core.management.base import BaseCommand
from django.db import connection
from loguru import logger

from apps.llm.models import TokenUsageLog

DEFAULT_SOURCE_TABLE = 'user_tokenusagelog'

#: 目标表列（显式声明，避免依赖 ORM 字段顺序）
_TARGET_COLUMNS = """
    id, user_id, project_id, llm_config_id, model_name,
    input_tokens, output_tokens, total_tokens,
    input_cache_hit_tokens, input_cache_miss_tokens, cost,
    task_type, is_success, error_message,
    error_type, finish_reason, max_tokens, attempt,
    request_id, trace_id, is_final_failure, created_at
"""

#: 从旧表读取并补齐新字段的 SELECT 列表（%s 为 request_id 前缀）
_SELECT_COLUMNS = """
    t.id, t.user_id, t.project_id, t.llm_config_id, t.model_name,
    COALESCE(t.input_tokens, 0), COALESCE(t.output_tokens, 0), COALESCE(t.total_tokens, 0),
    COALESCE(t.input_cache_hit_tokens, 0), COALESCE(t.input_cache_miss_tokens, 0),
    COALESCE(t.cost, 0),
    COALESCE(t.task_type, ''), t.is_success, COALESCE(t.error_message, ''),
    '', '', 0, 1,
    %s || t.id::text, '', false, t.created_at
"""


class Command(BaseCommand):
    help = '把历史 TokenUsageLog 从旧表（默认 user_tokenusagelog）搬到新表 llm_token_usage_log'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true',
                            help='只统计与校验，不写入')
        parser.add_argument('--batch-size', type=int, default=2000,
                            help='分批大小（默认 2000）')
        parser.add_argument('--source-table', default=DEFAULT_SOURCE_TABLE,
                            help=f'源表名（默认 {DEFAULT_SOURCE_TABLE}）')
        parser.add_argument('--skip-orphans', action=argparse.BooleanOptionalAction,
                            default=True,
                            help='跳过外键指向已不存在行的脏数据（默认开启）')
        parser.add_argument('--legacy-request-prefix', default='legacy-',
                            help='历史记录 request_id 前缀（默认 legacy-）')

    # ---------- 入口 ----------

    def handle(self, *args, **options):
        self.source_table = options['source_table']
        self.batch_size = max(1, int(options['batch_size']))
        self.dry_run = options['dry_run']
        self.skip_orphans = options['skip_orphans']
        self.request_prefix = options['legacy_request_prefix']

        self.target_table = TokenUsageLog._meta.db_table
        self.user_table = apps.get_model(*self._split_label(self._user_model_label()))._meta.db_table
        self.project_table = apps.get_model('project', 'ProjectList')._meta.db_table
        self.llm_config_table = apps.get_model('user', 'LLMConfig')._meta.db_table

        if not self._table_exists(self.source_table):
            self.stdout.write(self.style.WARNING(
                f'源表 {self.source_table} 不存在，无可搬数据（命令可重复执行，正常退出）'
            ))
            return

        source_stats = self._stats(self.source_table)
        orphans = self._count_orphans()
        self.stdout.write(f'源表 {self.source_table}: {source_stats["rows"]} 行 / '
                          f'{source_stats["tokens"]} tokens / {source_stats["cost"]} 元')
        self.stdout.write(f'孤儿外键行: {orphans}（--skip-orphans={self.skip_orphans}）')

        if self.dry_run:
            self.stdout.write(self.style.WARNING('[dry-run] 未写入任何数据'))
            self._report_verification(source_stats, enforce=False)
            return

        moved = self._migrate_batches()
        self._set_sequence()
        self.stdout.write(self.style.SUCCESS(f'搬迁完成，新写入 {moved} 行'))
        self._report_verification(source_stats)

    # ---------- 工具 ----------

    @staticmethod
    def _split_label(label: str):
        """`'auth.User'` → `('auth', 'User')`"""
        app_label, model_name = label.split('.', 1)
        return app_label, model_name

    @staticmethod
    def _user_model_label() -> str:
        from django.conf import settings
        return settings.AUTH_USER_MODEL

    def _table_exists(self, table: str) -> bool:
        with connection.cursor() as cursor:
            cursor.execute(
                'SELECT 1 FROM information_schema.tables '
                'WHERE table_schema = current_schema() AND table_name = %s',
                [table],
            )
            return cursor.fetchone() is not None

    def _orphan_filter(self) -> str:
        """外键存在性过滤（用于 SELECT 与 INSERT 两侧，条件必须一致）"""
        if not self.skip_orphans:
            return ''
        return (
            f' AND EXISTS (SELECT 1 FROM {self.user_table} u WHERE u.id = t.user_id)'
            f' AND (t.project_id IS NULL OR EXISTS ('
            f'SELECT 1 FROM {self.project_table} p WHERE p.id = t.project_id))'
            f' AND (t.llm_config_id IS NULL OR EXISTS ('
            f'SELECT 1 FROM {self.llm_config_table} c WHERE c.id = t.llm_config_id))'
        )

    def _count_orphans(self) -> int:
        sql = (
            f'SELECT count(*) FROM {self.source_table} t WHERE NOT ('
            f'EXISTS (SELECT 1 FROM {self.user_table} u WHERE u.id = t.user_id)'
            f' AND (t.project_id IS NULL OR EXISTS ('
            f'SELECT 1 FROM {self.project_table} p WHERE p.id = t.project_id))'
            f' AND (t.llm_config_id IS NULL OR EXISTS ('
            f'SELECT 1 FROM {self.llm_config_table} c WHERE c.id = t.llm_config_id)))'
        )
        with connection.cursor() as cursor:
            cursor.execute(sql)
            return cursor.fetchone()[0]

    def _stats(self, table: str) -> dict:
        """行数 / token / 费用（cost 取 Decimal）"""
        sql = (f'SELECT count(*), COALESCE(SUM(total_tokens), 0), COALESCE(SUM(cost), 0) '
               f'FROM {table}')
        with connection.cursor() as cursor:
            cursor.execute(sql)
            rows, tokens, cost = cursor.fetchone()
        return {
            'rows': int(rows),
            'tokens': int(tokens),
            'cost': Decimal(str(cost)),
        }

    # ---------- 搬迁 ----------

    def _migrate_batches(self) -> int:
        filter_sql = self._orphan_filter()
        last_id = 0
        moved = 0

        while True:
            with connection.cursor() as cursor:
                cursor.execute(
                    f'SELECT t.id FROM {self.source_table} t '
                    f'WHERE t.id > %s{filter_sql} ORDER BY t.id LIMIT %s',
                    [last_id, self.batch_size],
                )
                ids = [row[0] for row in cursor.fetchall()]
            if not ids:
                break

            low, high = ids[0], ids[-1]
            with connection.cursor() as cursor:
                cursor.execute(
                    f'INSERT INTO {self.target_table} ({_TARGET_COLUMNS}) '
                    f'SELECT {_SELECT_COLUMNS} FROM {self.source_table} t '
                    f'WHERE t.id BETWEEN %s AND %s{filter_sql} '
                    f'ON CONFLICT (id) DO NOTHING',
                    [self.request_prefix, low, high],
                )
                moved += cursor.rowcount

            last_id = high
            if len(ids) < self.batch_size:
                break

        return moved

    def _set_sequence(self) -> None:
        """`bulk`/原生 INSERT 显式指定 id 不会推进 sequence，必须手工 setval"""
        with connection.cursor() as cursor:
            cursor.execute(f'SELECT MAX(id) FROM {self.target_table}')
            max_id = cursor.fetchone()[0]
            if max_id is None:
                return
            cursor.execute(
                "SELECT setval(pg_get_serial_sequence(%s, 'id'), %s, true)",
                [self.target_table, max_id],
            )

    # ---------- 验收 ----------

    def _report_verification(self, source_stats: dict, enforce: bool = True) -> None:
        """`enforce=False`（dry-run）只报告差异，不因「新表为空」而失败"""
        target_stats = self._stats(self.target_table)
        self.stdout.write(f'新表 {self.target_table}: {target_stats["rows"]} 行 / '
                          f'{target_stats["tokens"]} tokens / {target_stats["cost"]} 元')
        self.stdout.write(f'request_id 为空的记录数: {self._count_blank_request_id()}')

        mismatches = []
        for key, label in (('rows', '行数'), ('tokens', 'SUM(total_tokens)'), ('cost', 'SUM(cost)')):
            if source_stats[key] != target_stats[key]:
                mismatches.append(f'{label}: 源 {source_stats[key]} ≠ 新 {target_stats[key]}')
        if mismatches:
            if not enforce:
                self.stdout.write(self.style.WARNING('（dry-run）校验差异：'))
                for item in mismatches:
                    self.stdout.write(self.style.WARNING(f'  - {item}'))
                return
            self.stderr.write(self.style.ERROR('三项校验不一致，禁止进入「DROP 旧表」步骤：'))
            for item in mismatches:
                self.stderr.write(self.style.ERROR(f'  - {item}'))
            logger.error(f'[migrate_token_usage] 校验不一致: {mismatches}')
            raise SystemExit(1)

        self.stdout.write(self.style.SUCCESS('三项校验一致（行数 / SUM(total_tokens) / SUM(cost)，cost 按 Decimal 比较）'))

    def _count_blank_request_id(self) -> int:
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT count(*) FROM {self.target_table} WHERE request_id = ''")
            return cursor.fetchone()[0]
