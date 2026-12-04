"""一次性数据修复：把 plan.end_state 归一为字符串数组，并覆盖重渲染 Markdown 快照

背景：`end_state` 语义是「逐项可核验的事实清单」（契约要求写 2-4 条），但早期
JSON 契约把它写成了字符串，导致存量数据里 str / list 两种形态并存；渲染时 list
会被原样输出成 Python repr（`['a', 'b']`）。本次统一为字符串数组这一唯一口径，
并顺带覆盖重渲染 `content`，让消费侧彻底去掉双形态兼容分支。

范围与幂等：只处理 `plan` 非空的卷（存量 Markdown 卷 `plan={}` 保持原样，
否则会被当作「整卷清空」）；已是数组的卷重复执行结果不变。
"""
from django.db import migrations
from loguru import logger


def normalize_volume_end_state(apps, schema_editor):
    # 走唯一写入口（D9）保证 plan 与 content 同一次操作内一致；
    # 这里直接引用当前服务而非历史模型：本迁移是数据修复，需要真实渲染逻辑
    from apps.volume.models import Volume
    from apps.volume.services import VolumeService

    stats = {'rewritten': 0, 'str_to_list': 0, 'skipped': 0}
    for volume in Volume.objects.all().iterator():
        plan = volume.plan
        if not isinstance(plan, dict) or not plan:
            stats['skipped'] += 1
            continue
        if not isinstance(plan.get('end_state'), list):
            stats['str_to_list'] += 1
        VolumeService.write_volume(volume, plan=plan)
        stats['rewritten'] += 1
    logger.info(f'[volume] end_state 归一 + 快照重渲染完成：{stats}')


def noop_reverse(apps, schema_editor):
    """回滚不做数据操作（内容为派生快照，无需还原到旧形态）"""
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('volume', '0009_volumeversion_deleted_at_alter_volumeversion_outline'),
    ]

    operations = [
        migrations.RunPython(normalize_volume_end_state, noop_reverse),
    ]