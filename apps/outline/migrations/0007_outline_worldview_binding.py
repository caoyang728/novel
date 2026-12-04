# -*- coding: utf-8 -*-
"""
大纲绑定世界观版本（P1：数据模型与约束）

序列（单次发布内完成，避免中间态）：

1. 新增 `Outline.worldview`（null=True，暂不建约束）
2. `RenameField`：`Outline.is_finalized` → `is_locked`（保留原数据，无回填）
3. 存量回填：把存量大纲归档到项目内**最新锁定的世界观版本**；
   项目没有锁定世界观时保持 NULL，归入「未绑定（历史）」伪分组
4. 建唯一约束：先扫 `(project, worldview, version)` 重复项，重复则中止并打印
   冲突记录，人工处理后重跑

回滚：撤销 RenameField + 置空新字段 + 删除约束即可；回填只写 `worldview` 一列，
不做破坏性改写。
"""
from django.db import migrations, models
from django.db.models import Q
import django.db.models.deletion


def backfill_outline_worldview(apps, schema_editor):
    """存量大纲统一归档到项目内最新的锁定世界观版本；无锁定世界观则保持 NULL"""
    Outline = apps.get_model('outline', 'Outline')
    WorldView = apps.get_model('worldview', 'WorldView')

    # 项目 → 最新锁定世界观版本（Meta.ordering 不参与 values 查询，显式 order_by）
    locked_by_project = {}
    for wv in WorldView.objects.filter(is_locked=True, is_deleted=False).order_by('project_id', '-version'):
        locked_by_project.setdefault(wv.project_id, wv)

    total = 0
    for outline in Outline.objects.all().order_by('project_id', 'version'):
        wv = locked_by_project.get(outline.project_id)
        if wv is None:
            continue  # 无锁定世界观 → 保持 NULL（未绑定伪分组）
        outline.worldview_id = wv.pk
        outline.save(update_fields=['worldview'])
        total += 1

    if total:
        print(f'[outline 0010] 已回填 worldview：{total} 条')
    unbound = Outline.objects.filter(worldview__isnull=True).count()
    print(f'[outline 0010] 落入「未绑定（历史）」伪分组：{unbound} 条')


def check_duplicates(apps, schema_editor):
    """建约束前的重复项扫描：同 (project, worldview, version) 且未删除的行必须唯一

    存在重复时中止迁移并打印冲突记录，避免约束创建失败后留下半成品状态。
    """
    Outline = apps.get_model('outline', 'Outline')
    seen = {}
    conflicts = []
    for outline in Outline.objects.filter(is_deleted=False).order_by('project_id', 'worldview_id', 'version'):
        key = (outline.project_id, outline.worldview_id, outline.version)
        if key in seen:
            conflicts.append((key, seen[key], outline.pk))
        else:
            seen[key] = outline.pk
    if conflicts:
        detail = '\n'.join(
            f'  project={k[0]} worldview={k[1]} version={k[2]}: pk={a}, pk={b}'
            for k, a, b in conflicts
        )
        raise RuntimeError(
            f'[outline 0010] 发现 {len(conflicts)} 组 (project, worldview, version) 重复项，'
            f'迁移中止。请人工处理以下记录后重跑：\n{detail}'
        )


def noop(apps, schema_editor):
    """反向迁移占位：回填只写 worldview 一列，由 RemoveField 统一清除"""
    Outline = apps.get_model('outline', 'Outline')
    Outline.objects.update(worldview=None)


class Migration(migrations.Migration):

    dependencies = [
        ('outline', '0006_remove_outline_is_current_remove_outline_snapshot'),
        ('project', '0003_projectlist_genre'),
        ('worldview', '0010_rename_worldview_is_finalized_is_locked'),
    ]

    operations = [
        # 1. 新增 worldview 外键（先不加约束，回填后再建唯一约束）
        migrations.AddField(
            model_name='outline',
            name='worldview',
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name='outlines',
                to='worldview.worldview',
                verbose_name='关联世界观版本',
            ),
        ),
        # 2. 字段改名：保留原数据
        migrations.RenameField(
            model_name='outline',
            old_name='is_finalized',
            new_name='is_locked',
        ),
        # 3. 存量回填
        migrations.RunPython(backfill_outline_worldview, noop),
        # 4. 重复项扫描 → 建唯一约束
        migrations.RunPython(check_duplicates, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name='outline',
            constraint=models.UniqueConstraint(
                fields=('project', 'worldview', 'version'),
                condition=Q(is_deleted=False),
                nulls_distinct=False,
                name='uq_outline_project_worldview_version',
            ),
        ),
    ]
