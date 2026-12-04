"""把服务商预设常量（`apps/user/provider_presets.py`）灌入 DB

`ProviderPreset` / `ProviderModel` 是运行时真源，代码常量降级为 seed 源 + 兜底（F18）。
本命令幂等：服务商按 `code`、模型按 `(provider, name)` upsert。

注意：常量里没有 `max_output_tokens`（该字段是 2.9 的 DB 真源），重新灌数据时
**不会把已有的非空上限清空**，否则用户在前端配好的输出上限会被静默抹掉。
"""
from django.core.management.base import BaseCommand
from django.db import transaction
from loguru import logger

from apps.llm.models import ProviderModel, ProviderPreset
from apps.llm.services import _to_decimal, _to_optional_int  # 复用同一套取值规则
from apps.user.provider_presets import PROVIDER_PRESETS


class Command(BaseCommand):
    help = '把 PROVIDER_PRESETS 常量灌入 ProviderPreset / ProviderModel（幂等）'

    def add_arguments(self, parser):
        parser.add_argument('--reset', action='store_true',
                            help='先清空全部预设再灌（本地调试用，会丢失前端编辑结果）')

    def handle(self, *args, **options):
        reset = options['reset']
        with transaction.atomic():
            if reset:
                deleted_presets, _ = ProviderPreset.objects.all().delete()
                self.stdout.write(self.style.WARNING(
                    f'--reset：已清空 {deleted_presets} 条预设（含级联模型）'))

            created_presets = updated_presets = 0
            created_models = updated_models = 0
            for code, preset in PROVIDER_PRESETS.items():
                provider, created = ProviderPreset.objects.update_or_create(
                    code=code,
                    defaults={
                        'name': preset.get('name') or code,
                        'base_url': preset.get('base_url') or '',
                        'requires_proxy': bool(preset.get('requires_proxy')),
                        'proxy_note': preset.get('proxy_note') or '',
                        'is_active': True,
                    },
                )
                if created:
                    created_presets += 1
                else:
                    updated_presets += 1

                for index, model in enumerate(preset.get('models') or []):
                    name = (model.get('name') or '').strip()
                    if not name:
                        continue
                    cap = _to_optional_int(model.get('max_output_tokens'))
                    row, model_created = ProviderModel.objects.get_or_create(
                        provider=provider,
                        name=name,
                        defaults={
                            'label': (model.get('label') or name).strip(),
                            'input_price': _to_decimal(model.get('input_price')),
                            'output_price': _to_decimal(model.get('output_price')),
                            'cache_hit_price': _to_decimal(model.get('cache_hit_price')),
                            'max_output_tokens': cap,
                            'is_active': True,
                            'sort_order': index,
                        },
                    )
                    if model_created:
                        created_models += 1
                        continue
                    row.label = (model.get('label') or name).strip()
                    row.input_price = _to_decimal(model.get('input_price'))
                    row.output_price = _to_decimal(model.get('output_price'))
                    row.cache_hit_price = _to_decimal(model.get('cache_hit_price'))
                    row.sort_order = index
                    row.is_active = True
                    if cap is not None:
                        # 常量未声明上限时保留 DB 已有值（不清空）
                        row.max_output_tokens = cap
                    row.save()
                    updated_models += 1

        self.stdout.write(self.style.SUCCESS(
            f'seed 完成：服务商 新增 {created_presets} / 更新 {updated_presets}，'
            f'模型 新增 {created_models} / 更新 {updated_models}'))
        logger.info(f'seed_provider_presets 完成: presets(+{created_presets}/~{updated_presets}) '
                    f'models(+{created_models}/~{updated_models})')
