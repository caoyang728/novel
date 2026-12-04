"""归并历史上的重复 `task_type` 标签（幂等、可重复执行）

背景：`task_type` 默认取 `scene`（D17），调用方若显式传了更短的别名，同一个操作
就会在统计页出现两行同名数据。例如章节正文生成曾同时写入：

    chapter_content           （显式短标签，旧）
    chapter_content_generate  （scene 名，现行）

本命令把这些别名统一到 scene 名上，**只归并语义完全相同的纯别名**；
`chapter_verify_fix`（校验后修复）、`batch_chapter_check`（批量校验）、
`reader_review`（读者审阅）等虽然与 scene 不同名，但确实是不同操作，必须保留。

用法:
    python manage.py unify_task_labels              # 执行
    python manage.py unify_task_labels --dry-run    # 只看影响面，不写库
"""
from collections import OrderedDict

from django.core.management.base import BaseCommand
from django.db import transaction

from apps.llm.models import TokenUsageLog
from apps.llm.services import _strip_subtask

#: 旧标签 → 现行标签（scene 名）。仅收录「同一操作的两个标签」，不做语义合并
TASK_LABEL_ALIASES = OrderedDict([
    ('chapter_content', 'chapter_content_generate'),
    ('chapter_outline', 'chapter_outline_generate'),
    ('prompt_optimize_gen', 'prompt_optimize_generate'),
])


def _alias_target(task_type: str) -> str:
    """`chapter_content_repair` → `chapter_content_generate_repair`
    （子调用后缀 `_repair` / `_retry` 原样保留，只替换基准名）
    """
    base = _strip_subtask(task_type)
    target = TASK_LABEL_ALIASES.get(base)
    if not target:
        return ''
    return target + task_type[len(base):]


def _plan() -> 'OrderedDict[str, dict]':
    """扫描全表，返回 {旧标签: {'target': 新标签, 'count': 条数}}"""
    present = set(
        TokenUsageLog.objects.exclude(task_type='')
        .values_list('task_type', flat=True).distinct()
    )
    plan: 'OrderedDict[str, dict]' = OrderedDict()
    for task_type in sorted(present):
        target = _alias_target(task_type)
        if not target:
            continue
        plan[task_type] = {
            'target': target,
            'count': TokenUsageLog.objects.filter(task_type=task_type).count(),
        }
    return plan


class Command(BaseCommand):
    help = '归并历史上的重复 task_type 标签（幂等、可重复执行）'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='只打印计划，不写库')

    def handle(self, *args, **options):
        dry_run = options['dry_run']
        plan = _plan()

        self.stdout.write(
            f'[unify_task_labels] 待归并的旧标签: {len(plan)} 种'
            f'（{sum(item["count"] for item in plan.values())} 条）'
        )
        for task_type, item in plan.items():
            self.stdout.write(
                f'  · {task_type} → {item["target"]}  ({item["count"]} 条)'
            )

        if not plan:
            self.stdout.write(self.style.SUCCESS('[unify_task_labels] 无需处理，已完成过归并'))
            return

        if dry_run:
            self.stdout.write(self.style.WARNING('[dry-run] 未写入任何数据'))
            return

        updated = 0
        with transaction.atomic():
            for task_type, item in plan.items():
                updated += TokenUsageLog.objects.filter(
                    task_type=task_type).update(task_type=item['target'])

        self.stdout.write(self.style.SUCCESS(
            f'[unify_task_labels] 归并完成，共更新 {updated} 条'))

        residual = _plan()
        if residual:
            self.stdout.write(self.style.ERROR(
                f'[unify_task_labels] 归并后仍有残留，请检查: {", ".join(residual.keys())}'))
