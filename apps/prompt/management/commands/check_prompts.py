"""提示词注册表巡检

Usage:
    python manage.py check_prompts

校验两件事：
1. 代码注册表自洽：key 格式 / `llm_scene` 合法 / 模板占位符 ⊆ `variables` 声明
   （见 `validation.validate_registry`）；
2. 数据库一致性：已落库的 `PromptRevision.key` 均在注册表内
   —— 捕捉「代码里删掉了提示词，DB 里还留着孤儿版本」。

任一不通过 → 非零码退出，可直接用于 CI / 部署前巡检。
"""
from django.core.management.base import BaseCommand, CommandError

from apps.prompt.models import PromptRevision
from apps.prompt.registry import PROMPT_REGISTRY
from apps.prompt.validation import validate_registry


class Command(BaseCommand):
    help = '巡检提示词注册表与数据库版本的一致性'

    def handle(self, *args, **options):
        errors = list(validate_registry())

        db_keys = set(PromptRevision.objects.values_list('key', flat=True).distinct())
        for key in sorted(db_keys - set(PROMPT_REGISTRY)):
            errors.append(f'数据库存在孤儿版本（key 未在注册表登记）：{key}')

        if errors:
            detail = '\n'.join(f'  - {item}' for item in errors)
            raise CommandError(f'提示词巡检未通过，共 {len(errors)} 项：\n{detail}')

        self.stdout.write(self.style.SUCCESS(
            f'提示词巡检通过：注册表 {len(PROMPT_REGISTRY)} 个 key，数据库 {len(db_keys)} 个 key'
        ))
