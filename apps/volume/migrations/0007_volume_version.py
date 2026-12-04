"""M1 —— 卷版本实体化

按 plan-volume-version-tree.md §6 的严格顺序执行：
    CreateModel VolumeVersion → backfill_volume_versions → AddField Volume.volume_version(null)
    → backfill_volume_fk → AlterField Volume.volume_version(null=False)
    → 移除旧 unique_together → 新增新 unique_together → 移除 version / outline
"""
from django.db import migrations, models
import django.db.models.deletion


def backfill_volume_versions(apps, schema_editor):
    """按 (project, version) 分组创建 VolumeVersion

    `outline_id` 在组内唯一（由 `validate_single_outline` 保证）。历史上可能存在
    `outline_id IS NULL` 的卷（见 0004_fill_null_outlines），此类分组**跳过**并在
    日志中列出数量，避免静默编造大纲关联。
    """
    Volume = apps.get_model('volume', 'Volume')
    VolumeVersion = apps.get_model('volume', 'VolumeVersion')
    from loguru import logger

    groups = {}
    for vol in Volume.objects.all().order_by('created_at'):
        groups.setdefault((vol.project_id, vol.version), []).append(vol)

    created = 0
    skipped = []
    for (project_id, version), rows in sorted(groups.items()):
        outline_id = rows[0].outline_id
        if outline_id is None:
            skipped.append((project_id, version, len(rows)))
            continue
        obj = VolumeVersion.objects.create(
            project_id=project_id,
            version=version,
            outline_id=outline_id,
        )
        # auto_now_add 会覆盖显式传入值，故创建后回写为组内最早的创建时间
        earliest = min(r.created_at for r in rows)
        VolumeVersion.objects.filter(pk=obj.pk).update(created_at=earliest)
        created += 1

    logger.info(f'[M1] 卷版本回填完成：新建 {created} 个 VolumeVersion')
    if skipped:
        logger.warning(
            f'[M1] 以下 (project, version) 分组因 outline_id 为空被跳过，共 {len(skipped)} 组：'
            f'{skipped}'
        )


def backfill_volume_fk(apps, schema_editor):
    """把 Volume.volume_version 指向同 (project, version) 的 VolumeVersion"""
    Volume = apps.get_model('volume', 'Volume')
    VolumeVersion = apps.get_model('volume', 'VolumeVersion')

    mapping = {
        (vv.project_id, vv.version): vv.pk
        for vv in VolumeVersion.objects.all()
    }
    for vol in Volume.objects.all():
        pk = mapping.get((vol.project_id, vol.version))
        if pk is None:
            continue
        Volume.objects.filter(pk=vol.pk).update(volume_version_id=pk)


def noop_reverse(apps, schema_editor):
    """回滚不做数据操作：列删除后数据自然消失（见 plan §9）"""
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('volume', '0006_volume_plan'),
        ('outline', '0008_alter_outline_is_locked'),
    ]

    operations = [
        migrations.CreateModel(
            name='VolumeVersion',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('version', models.PositiveIntegerField(verbose_name='版本号')),
                ('is_deleted', models.BooleanField(db_index=True, default=False, verbose_name='是否删除')),
                ('created_at', models.DateTimeField(auto_now_add=True, verbose_name='创建时间')),
                ('updated_at', models.DateTimeField(auto_now=True, verbose_name='更新时间')),
                ('outline', models.ForeignKey(
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name='volume_versions',
                    to='outline.outline',
                    verbose_name='关联大纲',
                )),
                ('project', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='volume_versions',
                    to='project.projectlist',
                    verbose_name='项目',
                )),
            ],
            options={
                'verbose_name': '卷版本',
                'verbose_name_plural': '卷版本',
                'db_table': 'volume_version',
                'ordering': ['-version'],
                'constraints': [
                    models.UniqueConstraint(
                        condition=models.Q(('is_deleted', False)),
                        fields=('project', 'version'),
                        name='uq_volume_version_project_version',
                    ),
                ],
            },
        ),
        migrations.RunPython(backfill_volume_versions, noop_reverse),
        migrations.AddField(
            model_name='volume',
            name='volume_version',
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name='volumes',
                to='volume.volumeversion',
                verbose_name='所属卷版本',
            ),
        ),
        migrations.RunPython(backfill_volume_fk, noop_reverse),
        migrations.AlterField(
            model_name='volume',
            name='volume_version',
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name='volumes',
                to='volume.volumeversion',
                verbose_name='所属卷版本',
            ),
        ),
        migrations.AlterUniqueTogether(
            name='volume',
            unique_together=set(),
        ),
        migrations.AlterUniqueTogether(
            name='volume',
            unique_together={('volume_version', 'volume_number')},
        ),
        migrations.RemoveField(model_name='volume', name='version'),
        migrations.RemoveField(model_name='volume', name='outline'),
        migrations.AlterModelOptions(
            name='volume',
            options={
                'verbose_name': '卷',
                'verbose_name_plural': '卷',
                'ordering': ['volume_version__version', 'volume_number'],
            },
        ),
    ]